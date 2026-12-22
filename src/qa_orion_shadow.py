"""Offline shadow tests. Optionally supply the Orion stage-4 fixture directory."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

from cryptography.exceptions import InvalidTag
from orion_shadow import (PROJECT, RETENTION, BLOB, Mirror, CHANNELS, DATA, MEDIA, MANIFEST, ROOT, PROJECT_FILES,
                          ClientError, main)

FIXTURE = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else None


class Memory:
    def __init__(self):
        self.items = {}
        self.reads = []
        self.before_put = None

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return self

    def paginate(self, Bucket, Prefix):
        keys = sorted(k for k in self.items if k.startswith(Prefix))
        for i in range(0, len(keys), 13):
            yield {"Contents": [{"Key": k, "Size": len(self.items[k]), "ETag": self.tag(k)}
                                for k in keys[i:i+13]]}

    def tag(self, key):
        return '"' + hashlib.sha256(self.items[key]).hexdigest() + '"'

    def head_object(self, Bucket, Key):
        if Key not in self.items:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"ETag": self.tag(Key), "ContentLength": len(self.items[Key])}

    def get_object(self, Bucket, Key):
        self.reads.append(Key)
        return {**self.head_object(Bucket, Key), "Body": io.BytesIO(self.items[Key])}

    def delete_objects(self, Bucket, Delete):
        assert Bucket == "sandbox"
        for row in Delete["Objects"]:
            assert row["Key"].startswith(BLOB)
            del self.items[row["Key"]]
        return {}

    def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None, **kw):
        assert Key.startswith(ROOT)
        if self.before_put:
            self.before_put(Key)
        if IfMatch is not None:
            if IfMatch != self.tag(Key).strip('"'):
                raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        else:
            assert IfNoneMatch == '*' and Key not in self.items
        self.items[Key] = Body


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.src, self.dst = Memory(), Memory()
        self.m = Mirror(self.src, self.dst, "sandbox", os.urandom(32))
        self.files = f = self.src.items
        for name in PROJECT_FILES:
            f[DATA + name] = name.encode()
        f[MEDIA[0]+"images/1.png"] = b"old"
        f[MEDIA[1]+"library/unassigned.jpg"] = b"user-upload"
        f["uploads/other/private.jpg"] = b"other object"
        f["published/projects/orion-other/avito.xml"] = b"other object"
        f[f"platform-maps/{PROJECT}.json"] = b"{}"
        if FIXTURE:
            f[DATA+"avito.xml"] = (FIXTURE/"stage4-output/avito.xml").read_bytes()
            for path in (FIXTURE/"full3/work/orion/output").glob("*/*"):
                f[MEDIA[0]+path.parent.name+"/"+path.name] = path.read_bytes()
            for path in (FIXTURE/"library").glob("*.jpg"):
                f[MEDIA[1]+"library/"+path.name] = path.read_bytes()
        for (ptr, (prefix, ext)), name in zip(CHANNELS.items(), ("direct", "yrl", "cian", "domclick")):
            key = prefix + str(uuid.uuid4()) + "." + ext
            f[ptr] = json.dumps({"project": PROJECT, "source_etag": self.src.tag(DATA+"avito.xml"),
                                 ext+"_key": key}).encode()
            f[key] = (FIXTURE/"stage4-output"/(name+"."+ext)).read_bytes() if FIXTURE else name.encode()

    def test_roundtrip(self):
        before = self.files.copy()
        summary = self.m.sync(audit=True)
        print(summary)
        self.assertEqual(summary["channels"], 5)
        entries, _ = self.m.current()
        self.assertEqual(set(entries), {k for k in before if "other" not in k})
        for key, entry in entries.items():
            self.assertEqual(self.m.restore(entry)[0], before[key])
        self.assertFalse(any("other" in k for k in self.src.reads))
        self.assertEqual(self.files, before)
        self.assertNotIn(b"user-upload", b"".join(self.dst.items.values()))
        self.assertFalse(self.m.sync()["changed"])
        self.files[MEDIA[0]+"images/1.png"] = b"new"
        self.assertEqual(self.m.sync()["uploaded"], 1)
        self.assertEqual(self.m.sync()["uploaded"], 0)

    def test_failed_manifest_and_retry(self):
        self.m.sync()
        last = self.dst.items[MANIFEST]
        self.files[DATA+"settings.json"] = b"new settings"

        def fail(k):
            if k == MANIFEST:
                raise TimeoutError

        self.dst.before_put = fail
        with self.assertRaises(TimeoutError):
            self.m.sync()
        self.assertEqual(last, self.dst.items[MANIFEST])
        self.dst.before_put = None
        self.assertEqual(self.m.sync()["uploaded"], 0)
        self.assertNotEqual(last, self.dst.items[MANIFEST])

    def test_source_race(self):
        self.m.sync()
        last = self.dst.items[MANIFEST]
        self.files[DATA+"settings.json"] = b"change"

        def race(k):
            self.files[DATA+"settings.json"] = b"changed again"

        self.dst.before_put = race
        with self.assertRaises(ValueError):
            self.m.sync()
        self.assertEqual(last, self.dst.items[MANIFEST])

    def test_target_race(self):
        self.m.sync()
        raw = self.dst.items[MANIFEST]
        self.files[DATA+"settings.json"] = b"another change"

        def race(k):
            if k == MANIFEST:
                self.dst.items[k] = b"other writer"

        self.dst.before_put = race
        with self.assertRaises(ClientError):
            self.m.sync()
        self.assertEqual(self.dst.items[MANIFEST], b"other writer")
        self.dst.items[MANIFEST] = raw

    def test_missing_and_corrupt(self):
        self.m.sync()
        entries, _ = self.m.current()
        blob = ROOT+"blobs/"+entries[MEDIA[0]+"images/1.png"]["sha256"]
        del self.dst.items[blob]
        self.assertEqual(self.m.sync()["uploaded"], 1)
        self.dst.items[blob] = b"x"*50
        with self.assertRaises(InvalidTag):
            self.m.sync()

    def test_refuse_foreign_channel_and_stale_feed(self):
        ptr = next(iter(CHANNELS))
        item = json.loads(self.files[ptr])
        item["csv_key"] = item["csv_key"].replace(PROJECT + "/", "other/")
        self.files[ptr] = json.dumps(item).encode()
        with self.assertRaises(ValueError):
            self.m.sync()
        del self.files[ptr]
        self.assertEqual(self.m.sync()["channels"], 4)
        self.files[DATA+"avito.xml"] = b"replacement"
        with self.assertRaises(ValueError):
            self.m.sync()

    def test_retention_and_uploads(self):
        self.m.sync()
        files, _ = self.m.current()
        card = MEDIA[0]+"images/1.png"
        upload = MEDIA[1]+"library/unassigned.jpg"
        obsolete = BLOB + files[card]["sha256"]
        protected = BLOB + files[upload]["sha256"]
        self.files[card] = b"changed"
        del self.files[upload]
        self.dst.items[BLOB+"not-a-blob"] = b"keep"
        self.dst.items["shadow/v1/other/blobs/"+"a"*64] = b"other"
        before = self.files.copy()
        with patch("orion_shadow.time.time", return_value=100):
            assert self.m.sync(cleanup=True)["stale_count"] == 1
        with patch("orion_shadow.time.time", return_value=99+RETENTION):
            assert not self.m.sync(cleanup=True)["deleted"]
        with patch("orion_shadow.time.time", return_value=101+RETENTION):
            assert self.m.sync()["eligible"] == 1
            keep = set(self.dst.items) - {obsolete}
            report = self.m.sync(cleanup=True)
            assert report["deleted"] == 1 and report["inactive_bytes"] > 0
            assert set(self.dst.items) == keep and protected in keep
            assert self.files == before
            assert not self.m.sync(cleanup=True)["deleted"]

    def test_reactivated_and_shared_blob(self):
        self.m.sync()
        card = MEDIA[0]+"images/1.png"
        copy = MEDIA[0]+"images/2.png"
        self.files[copy] = self.files[card]
        self.files[card] = b"changed"
        assert not self.m.sync(cleanup=True)["stale_count"]
        del self.files[copy]
        with patch("orion_shadow.time.time", return_value=10):
            assert self.m.sync(cleanup=True)["stale_count"] == 1
        self.files[card] = b"old"
        assert not self.m.sync(cleanup=True)["deleted"]
        self.files[card] = b"changed"
        assert not self.m.sync(cleanup=True)["deleted"]

    def test_cleanup_rejects_races_and_partial_failure(self):
        self.m.sync()
        self.files[DATA+"settings.json"] = b"new"
        with patch("orion_shadow.time.time", return_value=10):
            self.m.sync(cleanup=True)
        doc, etag = self.m.manifest()
        candidates = {sha: row["meta"] for sha, row in doc["retired"].items()}
        before = self.dst.items.copy()
        with self.assertRaises(ValueError):
            self.m.collect(candidates, "wrong-revision")
        with self.assertRaises(ValueError):
            self.m.collect({"../other": []}, etag)
        with patch.object(self.dst, "delete_objects", return_value={"Errors": [{"Code": "Denied"}]}):
            with self.assertRaises(ValueError):
                self.m.sync(cleanup=True)
        assert before == self.dst.items
        assert self.m.sync(cleanup=True)["deleted"] == 1

    def test_cleanup_refuses_unknown_payload(self):
        blob = BLOB + "a"*64
        self.dst.items[blob] = b"foreign payload"*4
        with patch("orion_shadow.time.time", return_value=10):
            self.m.sync(cleanup=True)
        with self.assertRaises(InvalidTag):
            self.m.sync(cleanup=True)
        self.assertIn(blob, self.dst.items)

    def test_default_off(self):
        with patch.dict(os.environ, {}, clear=True), patch("orion_shadow.boto3.client") as client:
            main()
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
