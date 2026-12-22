"""Build the private serving set from the verified Orion snapshot."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
import re
import time
import urllib.request
from orion_shadow import DATA, PROJECT, CHANNELS, PROJECT_FILES, digest, get, index, inventory

PREFIX = "delivery/v1/orion/"
TTL = 5 * 86400


def publish(mirror):
    if PROJECT != "orion":
        raise ValueError("Wrong project")
    client, bucket = mirror.target
    files, revision = mirror.current()
    paths = {"/data/projects/orion/" + name: DATA + name for name in PROJECT_FILES}
    for key in files:
        if re.fullmatch(r"(media/projects/orion/(images|previews|thumbnails|assets)|uploads/orion)/[\w./-]+\.(jpg|jpeg|png|webp)",key,re.I):
            paths["/"+key if key.startswith("media/") else "/media/"+key] = key
    for pointer, (prefix, ext) in CHANNELS.items():
        if pointer in files:
            meta = json.loads(mirror.restore(files[pointer])[0])
            name = prefix.split("-")[0]
            paths["/data/projects/orion/"+("yandex-realty" if name=="realty" else name)+"."+ext] = meta[ext+"_key"]
    existing = index(client,bucket,PREFIX)
    # A previous verified copy can be reused only with its original size and ETag.
    state_key = "delivery/v1/state-orion.json"
    previous = {}
    if index(client,bucket,state_key).get(state_key):
        previous = json.loads(get(client,bucket,state_key)[0])
    now = int(time.time())

    def stage(sha):
        entry = distinct[sha]
        key = PREFIX+sha
        reused = key in existing and existing[key] == previous.get("verified",{}).get(sha)
        reused = reused and existing[key][1] == entry["source"][1]
        if key not in existing or existing[key][1] != entry["source"][1] or (not reused and sha in previous.get("verified",{})):
            body = mirror.restore(entry)[0]
            client.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/octet-stream", CacheControl="private, no-store")
        # Verify the serving copy independently of encryption and provider ETags.
        if (not reused or os.environ.get("FULL_AUDIT")=="true") and digest(get(client,bucket,key)[0]) != sha:
            raise ValueError("Invalid serving copy")
        return client.generate_presigned_url("get_object",Params={"Bucket":bucket,"Key":key},ExpiresIn=TTL)

    distinct = {files[k]["sha256"]:files[k] for k in paths.values()}
    with ThreadPoolExecutor(max_workers=6) as pool:
        urls = dict(zip(distinct,pool.map(stage,distinct)))
    rows = {}
    for path, key in paths.items():
        entry = files[key]
        sha = entry["sha256"]
        rows[path] = [sha,urls[sha],entry["source"][0].strip('"'),entry["source"][1]]
    if mirror.current()[1] != revision or inventory(*mirror.source) != {k:v["source"] for k,v in files.items()}:
        raise ValueError("Changed during deployment")
    payload = json.dumps(dict(created=now,expires=now+TTL,files=rows),separators=(',',':')).encode()
    mac = hmac.new(os.environ["ORION_DELIVERY_MAC"].encode(),payload,hashlib.sha256).hexdigest()
    request = urllib.request.Request("https://feed-api.indigo-dm.ru/orion-revision.php",data=payload,
        headers={"Content-Type":"application/json","X-Revision-Mac":mac})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request,timeout=20) as result:
                if result.read(64)!=b"accepted":
                    raise ValueError("Unexpected response")
            break
        except OSError:
            if attempt==2:
                raise
            time.sleep(3)
    stored = index(client,bucket,PREFIX)
    retired = {}
    for key, meta in stored.items():
        sha = key[len(PREFIX):]
        if sha in distinct or not re.fullmatch("[0-9a-f]{64}",sha):
            continue
        mark = previous.get("retired",{}).get(sha)
        if not mark or mark["meta"] != meta:
            mark = {"meta":meta,"since":now}
        # Only disposable serving copies, never user uploads or encrypted backups.
        if now-mark["since"] > TTL+86400 and os.environ.get("CLEANUP_SHADOW")=="true":
            if mirror.current()[1] != revision or digest(get(client,bucket,key)[0]) != sha:
                raise ValueError("Serving generation changed")
            client.delete_object(Bucket=bucket,Key=key)
        else:
            retired[sha] = mark
    state = {"verified":{sha:stored[PREFIX+sha] for sha in distinct},"retired":retired}
    client.put_object(Bucket=bucket,Key=state_key,Body=json.dumps(state).encode())
    print("Orion delivery verified",len(rows),"paths",len(distinct),"objects",len(payload),"index bytes")
