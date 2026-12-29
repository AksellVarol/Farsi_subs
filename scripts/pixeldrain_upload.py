"""Upload one file to Pixeldrain with the account key in PIXELDRAIN_KEY and print its direct link.
Also appends "<epoch> <id>" to pd.txt so link-cleanup can delete it after 12 h.
usage: pixeldrain_upload.py <file>"""
import json, os, subprocess, sys, time, urllib.parse
f = sys.argv[1]
key = os.environ["PIXELDRAIN_KEY"].strip()
name = urllib.parse.quote(os.path.basename(f))
for attempt in range(3):
    r = subprocess.run(["curl", "-s", "-m", "7200", "-u", f":{key}", "-T", f,
                        f"https://pixeldrain.com/api/file/{name}"], capture_output=True, text=True)
    try:
        fid = json.loads(r.stdout)["id"]
        print(f"https://pixeldrain.com/api/file/{fid}?download")
        # same file without ?download streams in the browser (online play)
        if os.path.splitext(f)[1].lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".aac"):
            with open("play.txt", "a") as o:
                o.write(f"https://pixeldrain.com/api/file/{fid}\n")
        with open("pd.txt", "a") as o:
            o.write(f"{int(time.time())} {fid}\n")
        sys.exit(0)
    except Exception:
        print("pixeldrain upload failed:", r.stdout[:200], file=sys.stderr)
        time.sleep(5)
sys.exit(1)
