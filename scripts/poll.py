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
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/{method}", data=data, timeout=30) as r:
        return json.loads(r.read())

def dispatch(inputs):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/subtitle.yml/dispatches",
        data=json.dumps({"ref": "main", "inputs": inputs}).encode(), method="POST",
        headers={"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json"})
    urllib.request.urlopen(req, timeout=30)

updates = tg("getUpdates", timeout=0, allowed_updates='["message"]').get("result", [])
max_id = None
for u in updates:
    max_id = u["update_id"]
    m = u.get("message")
    if not m:
        continue
    chat, uid, mid = m["chat"]["id"], str(m["from"]["id"]), m["message_id"]
    if OWNER and uid != OWNER:
        tg("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه.")
        continue
    if not OWNER:
        tg("sendMessage", chat_id=chat, text=f"شناسهٔ شما: {uid}\nاین رو به‌عنوان TG_OWNER_ID ثبت کن.")
        continue
    media = m.get("video") or m.get("document")
    text = m.get("text", "") or m.get("caption", "")
    url = re.search(r"https?://\S+", text)
    if media:
        dispatch({"tg_chat": str(chat), "tg_msg": str(mid), "video_url": ""})
    elif url:
        dispatch({"tg_chat": str(chat), "tg_msg": str(mid), "video_url": url.group(0), "tg_is_link": "1"})
    else:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
           text="فیلم رو بفرست (فایل تا ۲ گیگ) یا لینک مستقیمش رو.")
        continue
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
       text="🎬 دریافت شد. کار شروع شد؛ وقتی تموم شد فیلم با زیرنویس فارسی همین‌جا میاد.")
if max_id is not None:
    tg("getUpdates", offset=max_id + 1, timeout=0)
print("processed", len(updates))
