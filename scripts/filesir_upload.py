"""Upload one file to files.ir (Iranian host) and print a 12 h direct download link.
usage: filesir_upload.py <file>   (env FILESIR_KEY; appends "<epoch> <entryId>" to filesir.txt for cleanup)"""
import json, os, sys, time, subprocess, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

B = "https://my.files.ir/api/v1"
KEY = os.environ["FILESIR_KEY"].strip()
H = {"Authorization": f"Bearer {KEY}", "Accept": "application/json", "Content-Type": "application/json"}

def api(method, path, body=None, url=None):
    req = urllib.request.Request(url or f"{B}{path}", method=method, headers=H,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"{}")

f = sys.argv[1]; size = os.path.getsize(f)
init = api("POST", "/uploads-new/init", {"filename": os.path.basename(f), "size": size})
mode, sid, nxt = init.get("uploadMode"), init.get("uploadSessionId"), init.get("next") or {}
print("mode", mode, file=sys.stderr)
if mode == "s3-single":
    hdr = sum([["-H", f"{k}: {v}"] for k, v in (nxt.get("headers") or {}).items()], [])
    code = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--retry", "3",
                           "-X", "PUT", *hdr, "--upload-file", f, nxt["url"]], capture_output=True, text=True).stdout
    if code != "200": sys.exit(f"PUT failed {code}")
    done = api("POST", "", {}, url=nxt["completeUrl"])
elif mode == "single":
    out = subprocess.run(["curl", "-sS", "-H", f"Authorization: Bearer {KEY}", "-H", "Accept: application/json",
                          "-F", f"file=@{f}", f"{B}/uploads-new/{sid}/file"], capture_output=True, text=True).stdout
    done = json.loads(out)
else:
    sys.exit(f"unsupported upload mode {mode}")
e = done["fileEntry"]
# the API reads expiresAt as Tehran local time
exp = (datetime.now(ZoneInfo("Asia/Tehran")) + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
link = api("POST", f"/file-entries/{e['id']}/shareable-link", {"allowDownload": True, "expiresAt": exp})["link"]
with open("filesir.txt", "a") as t: t.write(f"{int(time.time())} {e['id']}\n")
print(f"https://my.files.ir/api/v1/file-entries/{e['hash']}?shareable_link={link['hash']}")
