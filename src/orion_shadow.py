"""Read the current project publication from R2. Never write to the source."""
import base64
import hashlib
import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from publish_r2 import PROJECT_FILES

PROJECTS = ["orion","novyy-gorizont","vishnevyy-sad","truda-12-3","teatral","zhk-semya"]
PROJECT = os.environ.get("SHADOW_PROJECT", "orion")
if PROJECT not in PROJECTS:
    raise ValueError("Invalid shadow project")

DATA = f"published/projects/{PROJECT}/"
MEDIA = (f"media/projects/{PROJECT}/", f"uploads/{PROJECT}/", f"projects/{PROJECT}/assets/")
ROOT = f"shadow/v1/{PROJECT}/"
MANIFEST = ROOT + "current.enc"
RETENTION = 24 * 60 * 60
BLOB = ROOT + "blobs/"
CHANNELS = {
    DATA + "yandex-feed.json": (f"yandex-feeds/{PROJECT}/files/", "csv"),
    **{f"{name}-feeds/{PROJECT}/current.json": (f"{name}-feeds/{PROJECT}/files/", "xml")
       for name in ("realty", "cian", "domclick")},
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def index(client, bucket, prefix):
    items = {}
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for row in page.get("Contents", []):
            key = row["Key"]
            if key.startswith(prefix) and not key.endswith("/"):
                items[key] = [row["ETag"], row["Size"]]
    return items


def get(client, bucket, key):
    obj = client.get_object(Bucket=bucket, Key=key)
    try:
        body = obj["Body"].read()
    finally:
        obj["Body"].close()
    if len(body) != obj["ContentLength"]:
        raise ValueError("Incomplete read")
    return body, obj["ETag"], obj.get("ContentType", "application/octet-stream")


def inventory(client, bucket):
    files = index(client, bucket, DATA)
    if any(not files.get(DATA + name, [None, 0])[1] for name in PROJECT_FILES):
        raise ValueError("Incomplete Project publication")
    for prefix in MEDIA:
        files.update(index(client, bucket, prefix))
    if not any(k.startswith(MEDIA[0] + "images/") for k in files):
        raise ValueError("No Project cards")
    mapping = f"platform-maps/{PROJECT}.json"
    optional = [mapping, *CHANNELS]
    for key in optional:
        if key.startswith(DATA):
            continue
        entry = index(client, bucket, key).get(key)
        if entry:
            files[key] = entry
    for pointer, (prefix, ext) in CHANNELS.items():
        if pointer not in files:
            continue
        raw, etag, _ = get(client, bucket, pointer)
        info = json.loads(raw)
        if (info["project"] != PROJECT or etag != files[pointer][0]
                or info["source_etag"].strip('"') != files[DATA + "avito.xml"][0].strip('"')):
            raise ValueError("Channel does not match the Project source")
        if info.get("inventory_etag") and info["inventory_etag"].strip('"') != files[DATA + "inventory.json"][0].strip('"'):
            raise ValueError("Channel inventory changed")
        for field in (ext + "_key", "previous_" + ext + "_key"):
            key = info.get(field)
            if not key and field.startswith("previous_"):
                continue
            if not key or not re.fullmatch(re.escape(prefix) + r"[0-9a-fA-F-]{36}\." + ext, key):
                raise ValueError("Invalid channel path")
            meta = client.head_object(Bucket=bucket, Key=key)
            if not meta["ContentLength"]:
                raise ValueError("Empty feed")
            files[key] = [meta["ETag"], meta["ContentLength"]]
    return files


class Mirror:
    def __init__(self, source, target, bucket, secret):
        self.source = source, "indigo-feed-studio"
        self.target = target, bucket
        self.cipher = AESGCM(secret)

    def decode(self, key, data):
        return self.cipher.decrypt(data[:12], data[12:], key.encode())

    def put(self, key, data, previous=None):
        nonce = os.urandom(12)
        payload = nonce + self.cipher.encrypt(nonce, data, key.encode())
        client, bucket = self.target
        condition = {"IfMatch": previous.strip('"')} if previous else {"IfNoneMatch": "*"}
        client.put_object(Bucket=bucket, Key=key, Body=payload, ContentType="application/octet-stream",
                          CacheControl="no-store", **condition)

    def manifest(self):
        try:
            raw, etag, _ = get(*self.target, MANIFEST)
        except ClientError as error:
            if error.response["Error"]["Code"] != "NoSuchKey":
                raise
            return {"files": {}}, None
        doc = json.loads(self.decode(MANIFEST, raw))
        if doc["project"] != PROJECT or doc["version"] != 1:
            raise ValueError("Unknown manifest")
        return doc, etag

    def current(self):
        doc, etag = self.manifest()
        return doc["files"], etag

    def collect(self, candidates, revision):
        # The Actions concurrency group is the sole writer for this prefix.
        # Fail closed on any change to the committed generation or stale blobs.
        client, bucket = self.target
        def authenticate(sha):
            key = BLOB + sha
            raw, etag, _ = get(client, bucket, key)
            if [etag, len(raw)] != candidates[sha] or digest(self.decode(key, raw)) != sha:
                raise ValueError("Unrecognised shadow object")

        keys = sorted(candidates)
        for pos in range(0, len(keys), 100):
            batch = keys[pos:pos + 100]
            stored = index(client, bucket, BLOB)
            doc, current = self.manifest()
            if not revision or current != revision:
                raise ValueError("Manifest changed before cleanup")
            live = {entry["sha256"] for entry in doc["files"].values()}
            for sha in batch:
                if (not re.fullmatch("[0-9a-f]{64}", sha) or sha in live
                        or sha in doc["protected"] or stored.get(BLOB + sha) != candidates[sha]
                        or doc["retired"][sha]["meta"] != candidates[sha]
                        or time.time() - doc["retired"][sha]["since"] < RETENTION):
                    raise ValueError("Unsafe cleanup candidate")
            if any(stored.get(BLOB + e["sha256"]) != e["target"] for e in doc["files"].values()):
                raise ValueError("Missing live object before cleanup")
            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(authenticate, batch))
            if self.manifest()[1] != revision:
                raise ValueError("Manifest changed during verification")
            response = client.delete_objects(Bucket=bucket, Delete={
                "Objects": [{"Key": BLOB + sha} for sha in batch], "Quiet": True})
            if response.get("Errors"):
                raise ValueError("SpaceWeb declined cleanup")
        remaining = index(client, bucket, BLOB)
        if any(BLOB + sha in remaining for sha in candidates):
            raise ValueError("SpaceWeb cleanup incomplete")
        if self.manifest()[1] != revision:
            raise ValueError("Manifest changed during cleanup")
        return remaining

    def restore(self, entry):
        key = ROOT + "blobs/" + entry["sha256"]
        raw, etag, _ = get(*self.target, key)
        data = self.decode(key, raw)
        if digest(data) != entry["sha256"] or len(data) != entry["source"][1]:
            raise ValueError("Shadow checksum mismatch")
        return data, [etag, len(raw)]

    def sync(self, audit=False, cleanup=False):
        prior, revision = self.manifest()
        old = prior["files"]
        files = inventory(*self.source)
        blobs = index(*self.target, ROOT + "blobs/")
        result, changes = {}, {}

        def read_source(key):
            data, etag, mime = get(*self.source, key)
            if [etag, len(data)] != files[key]:
                raise ValueError("Source changed during copy")
            return key, {"source": files[key], "type": mime, "sha256": digest(data)}, data

        def reusable(key):
            entry = old.get(key)
            return (entry and entry["source"] == files[key]
                    and blobs.get(ROOT + "blobs/" + entry["sha256"]) == entry["target"])

        pending = []
        for key in files:
            if reusable(key):
                result[key] = old[key]
            else:
                pending.append(key)
        uploaded = 0
        with ThreadPoolExecutor(max_workers=5) as pool:
            # Bound memory even on a first run with thousands of cards.
            for pos in range(0, len(pending), 5):
                batch = list(pool.map(read_source, pending[pos:pos + 5]))
                unique = {}
                for _, entry, data in batch:
                    if entry["sha256"] not in changes:
                        unique[entry["sha256"]] = (entry, data)

                def transfer(pair):
                    entry, data = pair
                    path = ROOT + "blobs/" + entry["sha256"]
                    missing = path not in blobs
                    if missing:
                        self.put(path, data)
                    _, meta = self.restore(entry)
                    return entry["sha256"], meta, missing

                for sha, meta, created in pool.map(transfer, unique.values()):
                    changes[sha] = meta
                    uploaded += int(created)
                for key, entry, _ in batch:
                    result[key] = dict(entry, target=changes[entry["sha256"]])
            if audit:
                def check(key):
                    self.restore(result[key])
                list(pool.map(check, result))
        # Verify the complete generation still exists, including reused objects.
        stored = index(*self.target, ROOT)
        if any(stored.get(ROOT + "blobs/" + e["sha256"]) != e["target"] for e in result.values()):
            raise ValueError("Shadow objects changed before commit")
        if inventory(*self.source) != files:
            raise ValueError("Project changed during copy; repeat sync")
        active = {BLOB + e["sha256"] for e in result.values()}
        # Keep uploads and project assets even if a later source listing omits them.
        protected = set(prior.get("protected", []))
        for entries in (old, result):
            protected.update(e["sha256"] for k, e in entries.items()
                             if k.startswith((MEDIA[1], MEDIA[2], MEDIA[0] + "assets/")))
        retired, candidates = {}, {}
        now = int(time.time())
        for key, meta in stored.items():
            if key in active or not key.startswith(BLOB):
                continue
            sha = key[len(BLOB):]
            if sha in protected or not re.fullmatch("[0-9a-f]{64}", sha):
                continue
            mark = prior.get("retired", {}).get(sha)
            if not mark or mark["meta"] != meta:
                mark = {"since": now, "meta": meta}
            elif now - mark["since"] >= RETENTION:
                candidates[sha] = meta
            retired[sha] = mark
        doc = {"version": 1, "project": PROJECT, "files": result,
               "protected": sorted(protected), "retired": retired}
        if doc != prior:
            self.put(MANIFEST, json.dumps(doc, sort_keys=True).encode(), revision)
        verified, committed = self.manifest()
        if verified != doc:
            raise ValueError("Manifest verification failed")
        removed = {}
        if cleanup and candidates:
            if inventory(*self.source) != files:
                raise ValueError("Publication changed before cleanup")
            stored = self.collect(candidates, committed)
            if any(stored.get(BLOB + e["sha256"]) != e["target"] for e in result.values()):
                raise ValueError("Incomplete copy after cleanup")
            removed = candidates
        return dict(project=PROJECT, files=len(result), reused=len(files)-len(pending),
                    stale_count=len(retired)-len(removed), eligible=len(candidates),
                    deleted=len(removed), freed_bytes=sum(meta[1] for meta in removed.values()),
                    active_bytes=sum(stored[key][1] for key in active),
                    inactive_bytes=sum(row[1] for key, row in stored.items()
                                       if key.startswith(ROOT + "blobs/") and key not in active),
                    uploaded=uploaded, channels=1+sum(k in files for k in CHANNELS),
                    changed=result != old, audit=audit)


def main():
    env = os.environ
    if env.get("ORION_SHADOW_ENABLED") != "true":
        print("Project shadow disabled")
        return
    secret = base64.b64decode(env["ORION_SHADOW_KEY"], validate=True)
    if len(secret) != 32:
        raise ValueError("Invalid encryption key")
    config = Config(signature_version="s3v4", s3={"addressing_style": "path"},
                    request_checksum_calculation="when_required", response_checksum_validation="when_required",
                    retries={"mode": "standard", "total_max_attempts": 4}, connect_timeout=8, read_timeout=40)

    def client(name, endpoint, region):
        access, private = env[name + "_ACCESS_KEY_ID"], env[name + "_SECRET_ACCESS_KEY"]
        if not access or not private:
            raise ValueError("Missing credentials")
        return boto3.client("s3", endpoint_url=endpoint, region_name=region, config=config,
                            aws_access_key_id=access, aws_secret_access_key=private)

    source = client("R2", "https://a9cba5f7aab40d0c2af7d11c14d59811.r2.cloudflarestorage.com", "auto")
    target = client("SPACEWEB", "https://s3.regru.cloud", "us-east-1")
    mirror = Mirror(source, target, "indigo-feed-studio", secret)
    started = time.monotonic()
    report = mirror.sync(audit=env.get("FULL_AUDIT") == "true",
                         cleanup=env.get("CLEANUP_SHADOW") == "true")
    if PROJECT == "orion" and env.get("ORION_DELIVERY_MAC"):
        from orion_delivery import publish
        publish(mirror)
    report["bucket"] = mirror.target[1]
    report["bucket_bytes"] = sum(row[1] for row in index(*mirror.target, "").values())
    report["seconds"] = round(time.monotonic()-started, 1)
    print(json.dumps(report))
    if "GITHUB_STEP_SUMMARY" in env:
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(f"### {PROJECT} · SpaceWeb · {report['bucket']}\n\n")
            summary.write(f"Каналов — {report['channels']}. Файлов — {report['files']}. "
                          f"Повторно использовано — {report['reused']}. "
                          f"Новых объектов — {report['uploaded']}. Время — {report['seconds']} с.\n\n")
            summary.write(f"Ожидают очистки через 24 ч — {report['stale_count']}. Удалено — {report['deleted']}. "
                          f"Освобождено — {report['freed_bytes']/1048576:.2f} МиБ.\n\n")
            for label, field in (("Актуальные данные", "active_bytes"), ("Старые версии", "inactive_bytes")):
                summary.write(f"- {label} — {report[field] / 1048576:.2f} МиБ\n")
            summary.write(f"- Весь бакет — {report['bucket_bytes']/1048576:.2f} МиБ.\n")
    if report["bucket_bytes"] >= 16_000_000_000:
        print("::warning::SpaceWeb bucket usage has reached 16 GB. Check the 20 GB bucket quota.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        lines = [str(f.lineno) for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        detail = type(exc).__name__
        if isinstance(exc, ClientError):
            detail += " " + exc.operation_name + " " + str(exc.response["ResponseMetadata"]["HTTPStatusCode"])
        print(f"::error::Project shadow sync failed ({detail}, lines {','.join(lines)})", file=sys.stderr)
        sys.exit(1)
