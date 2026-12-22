"""Stage immutable Orion objects in SpaceWeb before any R2 publication."""
import hashlib
import hmac
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from publish_r2 import PROJECT_FILES, MEDIA_FOLDERS

BUCKET = "indigo-feed-studio"
PREFIX = "delivery/v1/orion/"
POINTER = "primary/v1/orion/current.json"
TTL = 432000


def sources(folder):
    files = {"/data/projects/orion/"+name: folder/name for name in PROJECT_FILES}
    for group in MEDIA_FOLDERS:
        for path in (folder/group).rglob("*"):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in (".png",".jpg",".jpeg",".webp"):
                files["/media/projects/orion/"+path.relative_to(folder).as_posix()] = path
    for item in json.loads(files["/data/projects/orion/inventory.json"].read_bytes())["items"]:
        if "/media/projects/orion/images/"+str(item["id"])+".png" not in files:
            raise ValueError("Incomplete rendered set")
    return files


def stage(client, folder):
    files = sources(folder)
    old = {}
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET,Prefix=PREFIX):
        old.update({o["Key"]:(o["Size"],o["ETag"].strip('"')) for o in page.get("Contents",[])})
    started = int(time.time())

    def upload(pair):
        path, file = pair
        body = file.read_bytes()
        if not body or len(body)>33554432:
            raise ValueError("Unsupported file size")
        sha = hashlib.sha256(body).hexdigest()
        etag = hashlib.md5(body,usedforsecurity=False).hexdigest()
        key = PREFIX+sha
        if old.get(key) != (len(body),etag):
            client.put_object(Bucket=BUCKET,Key=key,Body=body,ContentType="application/octet-stream",CacheControl="private, no-store")
            with client.get_object(Bucket=BUCKET,Key=key)["Body"] as stream:
                if hashlib.sha256(stream.read()).hexdigest()!=sha:
                    raise ValueError("SpaceWeb readback failed")
        link = client.generate_presigned_url("get_object",Params={"Bucket":BUCKET,"Key":key},ExpiresIn=TTL)
        return path,[sha,link,etag,len(body)]

    with ThreadPoolExecutor(max_workers=5) as pool:
        rows = dict(pool.map(upload,files.items()))
    put = client.generate_presigned_url("put_object",Params={"Bucket":BUCKET,"Key":POINTER},ExpiresIn=600)
    read = client.generate_presigned_url("get_object",Params={"Bucket":BUCKET,"Key":POINTER},ExpiresIn=600)
    return dict(created=started,expires=started+TTL,files=rows,commit=put,verify=read)


def send(doc):
    payload = json.dumps(doc,separators=(',',':')).encode()
    mac = hmac.new(os.environ["ORION_DELIVERY_MAC"].encode(),payload,hashlib.sha256).hexdigest()
    request = urllib.request.Request("https://feed-api.indigo-dm.ru/orion-primary.php",data=payload,
        headers={"Content-Type":"application/json","X-Revision-Mac":mac})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request,timeout=40) as result:
                if result.read(64)!=b"committed":
                    raise ValueError("No confirmation from VPS")
            return
        except OSError:
            if attempt==2:
                raise
            time.sleep(3)


def main():
    import boto3
    from botocore.config import Config
    client=boto3.client("s3",endpoint_url="https://s3.regru.cloud",region_name="us-east-1",
        config=Config(signature_version="s3v4",s3={"addressing_style":"path"},
                      request_checksum_calculation="when_required",connect_timeout=5,read_timeout=18,
                      retries={"total_max_attempts":3}))
    doc=stage(client,Path("site/projects/orion"))
    send(doc)
    print("VPS confirmed primary SpaceWeb write:",len(doc["files"]),"Orion paths")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("::error::SpaceWeb primary failed: "+type(exc).__name__+" "+str(getattr(exc,"code","")))
        raise SystemExit(1)
