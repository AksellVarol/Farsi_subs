"""Bale (bale.ai) helper for the hardsub workflow.
usage:
  bale.py download <file_id> <out_path>
  bale.py upload   <chat_id> <reply_to> <file> <caption>   (exit 3 if Bale refuses the file)
  bale.py send     <chat_id> <reply_to> <text>
"""
import os, sys, json, time, subprocess, urllib.request, urllib.parse

TOKEN = os.environ["BALE_BOT_TOKEN"]
API = f"https://tapi.bale.ai/bot{TOKEN}"

def call(method, **p):
    data = urllib.parse.urlencode(p).encode()
    with urllib.request.urlopen(f"{API}/{method}", data=data, timeout=120) as r:
        return json.loads(r.read())

cmd = sys.argv[1]
if cmd == "download":
    info = call("getFile", file_id=sys.argv[2])
    print("getFile", json.dumps(info)[:300], flush=True)
    path = info["result"]["file_path"]
    url = f"https://tapi.bale.ai/file/bot{TOKEN}/{path}"
    out = os.path.abspath(sys.argv[3])
    # Bale's file server rejects parallel/ranged connections (HTTP 500), so use one connection.
    attempts = [
        ["curl", "-fL", "--retry", "5", "--retry-delay", "5", "--retry-all-errors", "-m", "7200", "-o", out, url],
        ["aria2c", "-x", "1", "-s", "1", "--max-tries=5", "--retry-wait=5", "--summary-interval=60",
         "-d", os.path.dirname(out), "-o", os.path.basename(out), "--allow-overwrite=true", url],
    ]
    for a in attempts:
        if subprocess.run(a).returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            break
        print("download attempt failed:", a[0], flush=True)
        time.sleep(5)
    else:
        sys.exit("Bale download failed")
elif cmd == "send":
    p = {"chat_id": sys.argv[2], "text": sys.argv[4]}
    if sys.argv[3] not in ("", "0"): p["reply_to_message_id"] = sys.argv[3]
    print(call("sendMessage", **p))
elif cmd == "upload":
    chat, reply, f, cap = sys.argv[2:6]
    for kind in ("video", "document"):
        args = ["curl", "-sS", "-m", "3600", "-X", "POST", f"{API}/send{kind.capitalize()}",
                "-F", f"chat_id={chat}", "-F", f"caption={cap}", "-F", f"{kind}=@{f}"]
        if reply not in ("", "0"): args += ["-F", f"reply_to_message_id={reply}"]
        out = subprocess.run(args, capture_output=True, text=True).stdout
        print(kind, out[:300], flush=True)
        try:
            if json.loads(out).get("ok"): sys.exit(0)
        except ValueError: pass
    sys.exit(3)
