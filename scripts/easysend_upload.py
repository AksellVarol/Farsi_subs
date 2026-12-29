"""Upload one file (<=~95 MB: EasySend sits behind Cloudflare, which rejects bigger single uploads with 413) to EasySend (3-day expiry) and print its direct download link.
usage: easysend_upload.py <file>"""
import json, subprocess, sys
f = sys.argv[1]
for attempt in range(3):
    r = subprocess.run(["curl", "-s", "-m", "3600", "-F", f"files[]=@{f}",
                        "https://easysend.co/api/v1/upload"], capture_output=True, text=True)
    try:
        j = json.loads(r.stdout)
        if j.get("success"):
            print("https://easysend.co" + j["files"][0]["download_url"]); sys.exit(0)
    except Exception:
        pass
    print("easysend upload failed:", r.stdout[:200], file=sys.stderr)
sys.exit(1)
