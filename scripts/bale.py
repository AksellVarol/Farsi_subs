"""Bale (bale.ai) helper for the hardsub workflow.
usage:
  bale.py download <file_id> <out_path>
  bale.py upload   <chat_id> <reply_to> <file> <caption>   (exit 3 if Bale refuses the file)
  bale.py send     <chat_id> <reply_to> <text>
"""
import os, sys, json, subprocess, urllib.request, urllib.parse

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
    subprocess.run(["aria2c", "-x", "8", "-s", "8", "--summary-interval=60", "-d",
                    os.path.dirname(os.path.abspath(sys.argv[3])), "-o", os.path.basename(sys.argv[3]), url], check=True)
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
