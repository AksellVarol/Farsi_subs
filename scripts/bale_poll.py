"""Always-on listener for the Bale bot: starts a hardsub run for each film sent to it."""
import json, os, re, sys, time, urllib.request, urllib.parse

TOKEN = os.environ["BALE_BOT_TOKEN"]
REPO = os.environ["GITHUB_REPOSITORY"]
GH = os.environ["GH_TOKEN"]
OWNER = os.environ.get("BALE_OWNER_ID", "").strip()
if not OWNER and os.path.exists("bale_owner_id.txt"):
    OWNER = open("bale_owner_id.txt").read().strip()

def bale(method, **p):
    with urllib.request.urlopen(f"https://tapi.bale.ai/bot{TOKEN}/{method}",
                                data=urllib.parse.urlencode(p).encode(), timeout=70) as r:
        return json.loads(r.read())

def gh(path, method="GET", body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        t = r.read(); return json.loads(t) if t else {}

def dispatch(inputs):
    gh("actions/workflows/subtitle.yml/dispatches", "POST", {"ref": "main", "inputs": inputs})

MY_RUN = os.environ.get("GITHUB_RUN_ID", "")
try:
    runs = gh("actions/workflows/bale-poll.yml/runs?status=in_progress")["workflow_runs"]
    if any(str(r["id"]) != MY_RUN for r in runs):
        print("another poller is running"); sys.exit(0)
except Exception as e:
    print("run check failed", e)

HELLO = ("سلام! 👋 به ربات زیرنویس فارسی خوش اومدی.\n\n"
         "🎬 فیلم رو بفرست یا لینک مستقیمش رو.\n"
         "⏳ بسته به طول فیلم ۱ تا ۴ ساعت طول می‌کشه.\n"
         "✅ آخرش فیلم با زیرنویس فارسی چسبیده همین‌جا برات میاد.")

def handle(m):
    chat, uid, mid = m["chat"]["id"], str(m["from"]["id"]), m["message_id"]
    if not OWNER:
        bale("sendMessage", chat_id=chat, text=f"شناسهٔ شما: {uid}"); return
    if uid != OWNER:
        bale("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه."); return
    media = m.get("video") or m.get("document")
    text = m.get("text", "") or m.get("caption", "")
    if text.strip().startswith("/start"):
        bale("sendMessage", chat_id=chat, text=HELLO); return
    url = re.search(r"https?://\S+", text)
    base = {"platform": "bale", "tg_chat": str(chat), "tg_msg": str(mid)}
    if media:
        dispatch({**base, "video_url": "", "file_id": media["file_id"]})
    elif url:
        dispatch({**base, "video_url": url.group(0), "tg_is_link": "1"})
    else:
        bale("sendMessage", chat_id=chat, reply_to_message_id=mid, text="فیلم رو بفرست یا لینک مستقیمش رو."); return
    bale("sendMessage", chat_id=chat, reply_to_message_id=mid,
         text="🎬 دریافت شد. کار شروع شد؛ وقتی تموم شد فیلم با زیرنویس فارسی همین‌جا میاد.")

deadline = time.time() + int(os.environ.get("POLL_SECONDS", "3000"))
offset = None
while time.time() < deadline:
    t0 = time.time()
    try:
        p = {"timeout": 50}
        if offset: p["offset"] = offset
        updates = bale("getUpdates", **p).get("result", [])
    except Exception as e:
        print("getUpdates error", e, flush=True); time.sleep(10); continue
    for u in updates:
        offset = u["update_id"] + 1
        m = u.get("message")
        if not m: continue
        print("msg", m.get("message_id"), (m.get("text") or "")[:40], bool(m.get("video") or m.get("document")), flush=True)
        try: handle(m)
        except Exception as e:
            print("handle error", repr(e), flush=True)
            try: bale("sendMessage", chat_id=m["chat"]["id"], text=f"⚠️ خطا: {e}")
            except Exception: pass
    if not updates and time.time() - t0 < 5: time.sleep(3)
if offset:
    try: bale("getUpdates", offset=offset, timeout=0)
    except Exception: pass
gh("actions/workflows/bale-poll.yml/dispatches", "POST", {"ref": "main"})
print("relaunched")
