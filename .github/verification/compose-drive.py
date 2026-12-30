"""Drive real Nginx/Gateway HTTP/SSE and verify persistent output ownership."""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:2026"
HOME = Path(sys.argv[1]).resolve()
assert os.geteuid() == 0, "test needs root for private synthetic fixture inspection"
assert HOME.name == "df10090-runtime", HOME
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
def request(path, payload=None, timeout=30):
    csrf = next((c.value for c in jar if c.name=="csrf_token"),None)
    headers = {"Origin":BASE,"Accept":"application/json, text/event-stream, text/html"}
    if csrf:
        headers["X-CSRF-Token"] = csrf
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE+path,data=data,headers=headers)
    try:
        with opener.open(req,timeout=timeout) as response:
            return response.status,response.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{path}: HTTP {e.code}: {e.read().decode()[:1200]}") from e
for _ in range(60):
    try:
        _, page = request("/")
        if "<html" in page.lower():
            print("Next.js frontend via Nginx: 200 HTML",flush=True)
            break
    except (OSError, AssertionError):
        time.sleep(2)
else:
    raise AssertionError("Frontend did not serve HTML via Nginx")
_, health = request("/health/ready")
print("Gateway readiness via Nginx:", health[:1000],flush=True)
status, init = request("/api/v1/auth/initialize",{"email":f"compose-{uuid.uuid4().hex[:8]}@example.com","password":"Synthetic-CI-pass-2026!"})
assert status == 201
assert any(c.name=="csrf_token" for c in jar)
print("Authenticated Gateway first-admin setup: 201",flush=True)
thread_id = str(uuid.uuid4())
status, created = request("/api/langgraph/threads",{"thread_id":thread_id,"metadata":{}})
assert status==200, created
print("Authenticated thread via nginx LangGraph route: 200",thread_id,flush=True)
def run(marker):
    status, stream = request(f"/api/langgraph/threads/{thread_id}/runs/stream",{
        "assistant_id":"lead_agent","input":{"messages":[{"role":"user","content":marker}]},
        "config":{"recursion_limit":100},"context":{"mode":"flash","thinking_enabled":False,"is_plan_mode":False,"subagent_enabled":False,"is_bootstrap":False},
        "stream_mode":["values"]
    },timeout=240)
    expected=marker+"_PASS"
    assert status==200 and "event: end" in stream and expected in stream, (marker,stream[-4000:])
    print("SSE",marker,"completed with",expected,flush=True)
def locate():
    files=[p for p in HOME.rglob("*") if p.is_file() and p.parent.name==".tool-results"]
    assert len(files)==1, files
    return files[0]
def validate(path):
    info=path.stat()
    data=path.read_bytes()
    assert info.st_uid==1000 and stat.S_IMODE(info.st_mode)==0o600,(path,info.st_uid,oct(info.st_mode))
    assert b"DF_PAYLOAD_BEGIN" in data and b"DF_PAYLOAD_END" in data
    for i in range(180):
        assert (f"DF_PAYLOAD_ROW_{i:03d}|"+"z"*70).encode() in data
    assert len(data)>12000
    digest=hashlib.sha256(data).hexdigest()
    print("Private file UID",info.st_uid,"mode",format(stat.S_IMODE(info.st_mode),"04o"),"bytes",len(data),"SHA256",digest,flush=True)
    return digest
run("DF_COMPOSE_CREATE")
path=locate()
digest=validate(path)
path.unlink()
assert not path.exists()
print("Deleted only synthetic externalized result to force real checkpoint/blob restoration",flush=True)
run("DF_COMPOSE_RESTORE")
assert path.exists()
assert validate(path)==digest
print("Verified actual Gateway SSE → AIO read_file → blob restore bytes and 0600 ownership",flush=True)
