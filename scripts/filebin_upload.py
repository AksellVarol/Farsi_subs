"""Upload files to filebin.net and print a direct link ending in the file's name.
usage: filebin_upload.py <file>..."""
import os, secrets, subprocess, sys, urllib.parse
bin_id = "dl" + secrets.token_hex(8)
for f in sys.argv[1:]:
    name = os.path.basename(f).replace(" ", "_")
    url = f"https://filebin.net/{bin_id}/{urllib.parse.quote(name)}"
    for attempt in range(3):
        r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--retry", "2",
                            "-H", "Content-Type: application/octet-stream", "--data-binary", f"@{f}", url],
                           capture_output=True, text=True)
        if r.stdout.strip() in ("200", "201"):
            print(url); break
        print("upload failed:", r.stdout, file=sys.stderr)
    else:
        sys.exit(1)
