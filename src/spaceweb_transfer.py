"""One-time SpaceWeb copy: no deletes; compare both byte streams for every key."""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

OLD = 'indigo-orion-test-261217'
NEW = 'indigo-feed-studio'
config = Config(signature_version="s3v4", s3={"addressing_style": "path"},
                max_pool_connections=20, request_checksum_calculation="when_required",
                response_checksum_validation="when_required", retries={"mode":"standard","max_attempts":5},
                connect_timeout=10, read_timeout=60)

def client(prefix):
    return boto3.client("s3", endpoint_url="https://s3.regru.cloud",region_name="us-east-1",
        aws_access_key_id=os.environ[prefix+"_ID"], aws_secret_access_key=os.environ[prefix+"_SECRET"],config=config)

src = client("OLD")
dst = client("NEW") if os.getenv("NEW_ID") else src

def index(s3, bucket):
    return {item["Key"]:(item["ETag"],item["Size"])
            for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket)
            for item in page.get("Contents",[])}

def read(s3,bucket,key):
    obj = s3.get_object(Bucket=bucket, Key=key)
    with obj["Body"] as stream:
        data=stream.read()
    if len(data)!=obj["ContentLength"]:
        raise ValueError("Incomplete body")
    return data,{k:obj[k] for k in ("ContentType","CacheControl","Metadata","ContentEncoding","ContentDisposition","ContentLanguage","Expires") if k in obj}

def copy_one(key):
    data,meta=read(src,OLD,key)
    sha=hashlib.sha256(data).digest()
    if key not in target or target[key]!=source[key]:
        guard={"IfMatch":target[key][0].strip('"')} if key in target else {"IfNoneMatch":"*"}
        dst.put_object(Bucket=NEW,Key=key,Body=data,**meta,**guard)
    other,attrs=read(dst,NEW,key)
    if hashlib.sha256(other).digest()!=sha or attrs!=meta:
        raise ValueError("Data or metadata mismatch")
    return [key,len(data),sha.hex()]

try:
    source=index(src,OLD)
    print("Source objects:",len(source),flush=True)
    target=index(dst,NEW)
    print("Destination objects:",len(target),flush=True)
    if not source or target.keys()-source.keys():
        raise ValueError("Unexpected inventory")
    with ThreadPoolExecutor(16) as pool:
        rows=list(pool.map(copy_one,sorted(source)))
    final=index(dst,NEW)
    if source!=index(src,OLD) or final.keys()!=source.keys() or any(source[k][1]!=final[k][1] for k in source):
        raise ValueError("Source changed or final inventory mismatch")
    print("VERIFIED",json.dumps(dict(files=len(rows),size=sum(r[1] for r in rows),
          external=sum(not r[0].startswith("shadow/v1/") for r in rows),
          sha256=hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
          listing=hashlib.sha256(json.dumps(source,sort_keys=True).encode()).hexdigest())))
except ClientError as exc:
    print("::error::",exc.operation_name,exc.response["Error"]["Code"])
    raise SystemExit(1)
