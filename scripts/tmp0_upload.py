"""Upload files to tmp0.cc (12h expiry) and print a plain GET download link for each.
usage: tmp0_upload.py <file>..."""
import json, subprocess, sys, urllib.request

def signed(fid):
    req = urllib.request.Request("https://tmp0.cc/api/v1/signed/generate", method="POST",
        data=json.dumps({"fileId": fid, "ttl": 43200, "oneTimeUse": False}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())["signedUrl"]

for f in sys.argv[1:]:
    for attempt in range(3):
        r = subprocess.run(["curl", "-s", "--retry", "2", "-F", f"file=@{f}", "-F", "expires=12h",
                            "https://tmp0.cc/api/v1/upload"], capture_output=True, text=True)
        try:
            d = json.loads(r.stdout)
            if d.get("success"):
                try: print(signed(d["fileId"]))
                except Exception as e:
                    print("signed link failed:", e, file=sys.stderr); print(d["fullUrl"])
                break
        except Exception: pass
        print("upload failed:", r.stdout[:300], file=sys.stderr)
    else:
        sys.exit(1)
