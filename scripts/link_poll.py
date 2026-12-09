"""Link bot listener: a film sent to the bot starts link.yml, which returns a temporary tmp0.cc link."""
import json, os, sys, time, urllib.request, urllib.parse

TOKEN = os.environ["LINK_BOT_TOKEN"]
REPO = os.environ["GITHUB_REPOSITORY"]
GH = os.environ["GH_TOKEN"]
PUBLIC = os.environ.get("LINK_PUBLIC", "").strip() == "1" or os.path.exists("link_public.txt")
OWNER = open("owner_id.txt").read().strip() if os.path.exists("owner_id.txt") else ""

def tg(method, **params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/{method}", data=data, timeout=70) as r:
        return json.loads(r.read())

def gh(path, method="GET", body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        t = r.read(); return json.loads(t) if t else {}

MY_RUN = os.environ.get("GITHUB_RUN_ID", "")
try:
    runs = gh("actions/workflows/link-poll.yml/runs?status=in_progress")["workflow_runs"]
    if any(str(r["id"]) != MY_RUN for r in runs):
        print("another poller is running"); sys.exit(0)
except Exception as e:
    print("run check failed", e)

def handle(m):
    chat, uid, mid = m["chat"]["id"], str(m["from"]["id"]), m["message_id"]
    if not PUBLIC and OWNER and uid != OWNER:
        tg("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه."); return
    text = (m.get("text") or m.get("caption") or "").strip()
    media = m.get("video") or m.get("document") or m.get("audio") or m.get("animation")
    if text.startswith("/start") and not media:
        tg("sendMessage", chat_id=chat, text=(
            "سلام! 👋\n\n📥 فایل یا فیلم رو بفرست (یا فوروارد کن).\n"
            "🔗 یه لینک دانلود مستقیم برات می‌فرستم که بدون فیلترشکن باز می‌شه.\n"
            "⏳ لینک ۱۲ ساعت اعتبار داره و بعد خودش پاک می‌شه.\n"
            "📦 فایل بزرگ‌تر از ۲ گیگ به چند تیکه تقسیم می‌شه."))
        return
    if not media:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="فایل یا فیلم رو بفرست تا لینکش رو بدم."); return
    gh("actions/workflows/link.yml/dispatches", "POST",
       {"ref": "main", "inputs": {"chat": str(chat), "msg": str(mid)}})
    size = media.get("file_size") or 0
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
       text=f"⏳ دریافت شد ({size/1e6:.0f} مگ). چند دقیقه دیگه لینک دانلود میاد.")

deadline = time.time() + int(os.environ.get("POLL_SECONDS", "3000"))
offset = None
while time.time() < deadline:
    try:
        p = {"timeout": 50, "allowed_updates": '["message"]'}
        if offset: p["offset"] = offset
        updates = tg("getUpdates", **p).get("result", [])
    except Exception as e:
        print("getUpdates error", e); time.sleep(10); continue
    for u in updates:
        offset = u["update_id"] + 1
        m = u.get("message")
        if not m: continue
        print("msg", m.get("message_id"), flush=True)
        try: handle(m)
        except Exception as e:
            print("handle error", repr(e), flush=True)
            try: tg("sendMessage", chat_id=m["chat"]["id"], text="⚠️ خطا، دوباره بفرست.")
            except Exception: pass
if offset:
    try: tg("getUpdates", offset=offset, timeout=0)
    except Exception: pass
gh("actions/workflows/link-poll.yml/dispatches", "POST", {"ref": "main"})
print("relaunched")
