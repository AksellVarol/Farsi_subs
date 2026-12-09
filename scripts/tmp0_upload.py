"""Upload files to tmp0.cc (12h expiry) and print the share links. usage: tmp0_upload.py <file>..."""
import json, subprocess, sys
for f in sys.argv[1:]:
    for attempt in range(3):
        r = subprocess.run(["curl", "-s", "--retry", "2", "-F", f"file=@{f}", "-F", "expires=12h",
                            "https://tmp0.cc/api/v1/upload"], capture_output=True, text=True)
        try:
            d = json.loads(r.stdout)
            if d.get("success"): print(d.get("directDownloadUrl") or d["fullUrl"]); break
        except Exception: pass
        print("upload failed:", r.stdout[:300], file=sys.stderr)
    else:
        sys.exit(1)
