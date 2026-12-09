"""Runs every few minutes: reads new messages sent to the bot and starts a hardsub run for each film."""
import json, os, re, urllib.request, urllib.parse

TOKEN = os.environ["TG_BOT_TOKEN"]
REPO = os.environ["GITHUB_REPOSITORY"]
GH = os.environ["GH_TOKEN"]
OWNER = os.environ.get("TG_OWNER_ID", "").strip()
if not OWNER and os.path.exists("owner_id.txt"):
    OWNER = open("owner_id.txt").read().strip()

def tg(method, **params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/{method}", data=data, timeout=70) as r:
        return json.loads(r.read())

def dispatch(inputs):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/subtitle.yml/dispatches",
        data=json.dumps({"ref": "main", "inputs": inputs}).encode(), method="POST",
        headers={"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json"})
    urllib.request.urlopen(req, timeout=30)

import time, sys

def gh(path, method="GET", body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        t = r.read()
        return json.loads(t) if t else {}

MY_RUN = os.environ.get("GITHUB_RUN_ID", "")
# Another poller already live? Then exit (keeps exactly one listener).
try:
    runs = gh("actions/workflows/telegram-poll.yml/runs?status=in_progress")["workflow_runs"]
    if any(str(r["id"]) != MY_RUN for r in runs):
        print("another poller is running"); sys.exit(0)
except Exception as e:
    print("run check failed", e)

def handle(m):
    chat, uid, mid = m["chat"]["id"], str(m["from"]["id"]), m["message_id"]
    if OWNER and uid != OWNER:
        tg("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه.")
        return
    if not OWNER:
        tg("sendMessage", chat_id=chat, text=f"شناسهٔ شما: {uid}")
        return
    media = m.get("video") or m.get("document")
    text = m.get("text", "") or m.get("caption", "")
    if text.strip().startswith("/start"):
        tg("sendMessage", chat_id=chat, text=(
            "سلام! 👋 به ربات زیرنویس فارسی خوش اومدی.\n\n"
            "🎬 فیلم رو بفرست (فایل تا ۲ گیگ) یا لینک مستقیمش رو.\n"
            "⏳ کار شروع که شد خبرت می‌کنم؛ بسته به طول فیلم ۱ تا ۴ ساعت طول می‌کشه.\n"
            "✅ آخرش فیلم با زیرنویس فارسی چسبیده همین‌جا برات میاد."))
        return
    url = re.search(r"https?://\S+", text)
    if media:
        dispatch({"tg_chat": str(chat), "tg_msg": str(mid), "video_url": ""})
    elif url:
        dispatch({"tg_chat": str(chat), "tg_msg": str(mid), "video_url": url.group(0), "tg_is_link": "1"})
    else:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
           text="فیلم رو بفرست (فایل تا ۲ گیگ) یا لینک مستقیمش رو.")
        return
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
       text="🎬 دریافت شد. کار شروع شد؛ وقتی تموم شد فیلم با زیرنویس فارسی همین‌جا میاد.")

deadline = time.time() + int(os.environ.get("POLL_SECONDS", "3000"))
offset = None
while time.time() < deadline:
    try:
        params = {"timeout": 50, "allowed_updates": '["message"]'}
        if offset: params["offset"] = offset
        updates = tg("getUpdates", **params).get("result", [])
    except Exception as e:
        print("getUpdates error", e); time.sleep(10); continue
    for u in updates:
        offset = u["update_id"] + 1
        if u.get("message"):
            m = u["message"]
            print("msg", m.get("message_id"), (m.get("text") or "")[:40], bool(m.get("video") or m.get("document")), flush=True)
            try: handle(m)
            except Exception as e:
                print("handle error", repr(e), flush=True)
                try: tg("sendMessage", chat_id=m["chat"]["id"], text=f"⚠️ خطا: {e}")
                except Exception: pass
if offset:
    try: tg("getUpdates", offset=offset, timeout=0)
    except Exception: pass
# hand over to a fresh run so the bot keeps listening
gh("actions/workflows/telegram-poll.yml/dispatches", "POST", {"ref": "main"})
print("relaunched")
