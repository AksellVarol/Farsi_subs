"""Upload one file (<=256 MB) to qu.ax for 1 day and print its link ending in the file name.
usage: quax_upload.py <file>"""
import json, os, subprocess, sys
f = sys.argv[1]
for attempt in range(3):
    r = subprocess.run(["curl", "-s", "-m", "1800", "-F", f"files[]=@{f}", "-F", "expiry=1",
                        "https://qu.ax/upload.php"], capture_output=True, text=True)
    try:
        j = json.loads(r.stdout)
        if j.get("success"):
            url = j["files"][0]["url"]           # https://qu.ax/<id>
            ext = os.path.splitext(f)[1]
            print(url.replace("https://qu.ax/", "https://qu.ax/x/") + ext); sys.exit(0)
    except Exception:
        pass
    print("qu.ax upload failed:", r.stdout[:200], file=sys.stderr)
sys.exit(1)
