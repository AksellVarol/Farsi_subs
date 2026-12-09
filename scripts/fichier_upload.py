"""Upload files to 1fichier as a guest and print one download link per file, in order.
usage: fichier_upload.py <file>..."""
import json, subprocess, sys
def sh(*a):
    return subprocess.run(list(a), capture_output=True, text=True).stdout
for attempt in range(3):
    try:
        srv = json.loads(sh("curl", "-s", "-m", "30", "-H", "Content-Type: application/json", "-d", "{}",
                            "https://api.1fichier.com/v1/upload/get_upload_server.cgi"))
        host, uid = srv["url"], srv["id"]
        args = ["curl", "-s", "-m", "7200", "-o", "/dev/null"]
        for f in sys.argv[1:]:
            args += ["-F", f"file[]=@{f}"]
        sh(*args, f"https://{host}/upload.cgi?id={uid}")
        res = json.loads(sh("curl", "-s", "-m", "60", "-H", "JSON: 1", f"https://{host}/end.pl?xid={uid}"))
        links = {l["filename"]: l["download"] for l in res["links"]}
        import os
        out = [links[os.path.basename(f)] for f in sys.argv[1:]]
        print("\n".join(out)); sys.exit(0)
    except Exception as e:
        print("1fichier upload failed:", e, file=sys.stderr)
sys.exit(1)
