"""Wait for a single authenticated, idempotent Orion build on the VPS."""
import hmac
import os
import secrets
import time
import urllib.request

job = secrets.token_hex(16)
key = os.environ["ORION_DELIVERY_MAC"].encode()
action = "start"
for attempt in range(165):
    data = f"orion:{action}:{int(time.time())}:{job}".encode()
    request = urllib.request.Request("https://feed-api.indigo-dm.ru/orion-job.php",data=data,
        headers={"X-Revision-Mac":hmac.digest(key,data,"sha256").hex(),"Content-Type":"text/plain"})
    try:
        with urllib.request.urlopen(request,timeout=12) as result:
            status = result.read(32)
    except OSError:
        if attempt >= 164:
            raise
    else:
        if status == b"done":
            print("Orion build finished on VPS")
            break
        if status != b"waiting":
            raise RuntimeError("Orion VPS build failed or unavailable")
        action = "poll"
    time.sleep(10)
else:
    raise TimeoutError("Orion VPS build timed out")
