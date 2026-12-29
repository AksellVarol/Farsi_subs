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
    doc = m.get("document") or {}
    if (doc.get("file_name") or "").lower().endswith(".srt"):
        reburn(m, chat, mid); return
    media = m.get("video") or m.get("document")
    text = m.get("text", "") or m.get("caption", "")
    if text.strip().startswith("/start"):
        tg("sendMessage", chat_id=chat, text=(
            "سلام! 👋 به ربات زیرنویس فارسی خوش اومدی.\n\n"
            "🎬 فیلم رو بفرست (فایل تا ۲ گیگ) یا لینک مستقیمش رو.\n"
            "⏳ کار شروع که شد خبرت می‌کنم؛ بسته به طول فیلم ۱ تا ۴ ساعت طول می‌کشه.\n"
            "✅ آخرش فیلم با زیرنویس فارسی چسبیده همین‌جا برات میاد.\n"
            "📝 فایل زیرنویس (.srt) هم جدا میاد؛ اگه ویرایشش کنی و در جواب همون پیام بفرستی، دوباره روی فیلم می‌سوزونمش."))
        return
    rep = m.get("reply_to_message") or {}
    if not media and is_srt(rep):
        offer_translate(chat, rep["message_id"], rep); return
    url = re.search(r"https?://\S+", text)
    if media:
        job = {"tg_chat": str(chat), "tg_msg": str(mid), "video_url": ""}
    elif url:
        job = {"tg_chat": str(chat), "tg_msg": str(mid), "video_url": url.group(0), "tg_is_link": "1"}
    else:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
           text="فیلم رو بفرست (فایل تا ۲ گیگ) یا لینک مستقیمش رو.")
        return
    PENDING[str(mid)] = job
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="🎬 دریافت شد. آخر کار چی برات بفرستم؟", reply_markup=json.dumps({"inline_keyboard": [[{"text": "🎞 فیلم با زیرنویس چسبیده", "callback_data": f"D:file:{mid}"}], [{"text": "⬇️ لینک دانلود مستقیم", "callback_data": f"D:link:{mid}"}]]}))

PENDING = {}

def is_srt(o):
    return ((o.get("document") or {}).get("file_name") or "").lower().endswith(".srt")

def reburn(m, chat, mid):
    """A corrected .srt sent as a reply: burn it onto the original film, skipping transcription."""
    o = m.get("reply_to_message") or {}
    cap = o.get("caption", "") or o.get("text", "") or ""
    r = re.search(r"ref:(m\d+|u\S+)", cap)
    job = None
    if r:
        v = r.group(1)
        if v[0] == "m": job = {"tg_chat": str(chat), "tg_msg": v[1:], "video_url": ""}
        else: job = {"tg_chat": str(chat), "tg_msg": str(mid), "video_url": v[1:], "tg_is_link": "1"}
    elif (o.get("video") or o.get("document")) and not is_srt(o):
        job = {"tg_chat": str(chat), "tg_msg": str(o["message_id"]), "video_url": ""}
    else:
        u = re.search(r"https?://\S+", cap)
        if u: job = {"tg_chat": str(chat), "tg_msg": str(mid), "video_url": u.group(0), "tg_is_link": "1"}
    if not job:
        offer_translate(chat, mid, m)
        return
    PENDING[str(mid)] = {**job, "srt": str(mid)}
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
       text="📝 زیرنویس اصلاح‌شده رسید؛ همین رو بدون ترجمهٔ دوباره روی فیلم می‌سوزونم. آخر کار چی برات بفرستم؟",
       reply_markup=json.dumps({"inline_keyboard": [[{"text": "🎞 فیلم با زیرنویس چسبیده", "callback_data": f"D:file:{mid}"}], [{"text": "⬇️ لینک دانلود مستقیم", "callback_data": f"D:link:{mid}"}]]}))

SRT_NAMES = {}

def offer_translate(chat, mid, m):
    """An SRT with no film: offer to just translate it to Persian."""
    SRT_NAMES[str(mid)] = (m.get("document") or {}).get("file_name") or "subtitles.srt"
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=(
        "📝 فایل زیرنویس رسید.\n"
        "اگه فقط ترجمه‌ش رو می‌خوای دکمهٔ زیر رو بزن.\n"
        "اگه می‌خوای روی فیلم بسوزونمش، در جواب پیام فیلم بفرستش."),
       reply_markup=json.dumps({"inline_keyboard": [[{"text": "🌐 فقط ترجمه به فارسی (بدون فیلم)", "callback_data": f"S:{mid}"}]]}))

def handle_cb(q):
    data, uid = q.get("data", ""), str(q["from"]["id"])
    if OWNER and uid != OWNER:
        tg("answerCallbackQuery", callback_query_id=q["id"], text="⛔️ این ربات خصوصیه."); return
    if data.startswith("S:"):
        src = data[2:]; msg = q["message"]; chat = msg["chat"]["id"]
        o = msg.get("reply_to_message") or {}
        name = SRT_NAMES.pop(src, None) or ((o.get("document") or {}).get("file_name")) or "subtitles.srt"
        dispatch({"tg_chat": str(chat), "tg_msg": src, "video_url": "", "srt": src, "srt_only": "1", "srt_name": name})
        tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
        tg("editMessageText", chat_id=chat, message_id=msg["message_id"],
           text="🌐 ترجمه شروع شد؛ چند دقیقه دیگه زیرنویس فارسی همین‌جا میاد.", reply_markup=json.dumps({"inline_keyboard": []}))
        return
    if not data.startswith("D:"):
        tg("answerCallbackQuery", callback_query_id=q["id"]); return
    _, mode, src = data.split(":", 2)
    msg = q["message"]; chat = msg["chat"]["id"]
    job = PENDING.pop(src, None)
    if not job:
        o = msg.get("reply_to_message") or {}
        t = o.get("text", "") or o.get("caption", "")
        u = re.search(r"https?://\S+", t)
        if is_srt(o):
            job = None
        elif o.get("video") or o.get("document"):
            job = {"tg_chat": str(chat), "tg_msg": src, "video_url": ""}
        elif u:
            job = {"tg_chat": str(chat), "tg_msg": src, "video_url": u.group(0), "tg_is_link": "1"}
    if not job:
        tg("answerCallbackQuery", callback_query_id=q["id"], show_alert="true", text="این پیام قدیمی شده، فیلم رو دوباره بفرست.")
        tg("editMessageReplyMarkup", chat_id=chat, message_id=msg["message_id"], reply_markup=json.dumps({"inline_keyboard": []}))
        return
    dispatch({**job, "deliver": mode})
    tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
    what = "لینک دانلود مستقیم" if mode == "link" else "فیلم با زیرنویس فارسی"
    tg("editMessageText", chat_id=chat, message_id=msg["message_id"],
       text="🎬 کار شروع شد؛ وقتی تموم شد {} همین‌جا میاد.".format(what), reply_markup=json.dumps({"inline_keyboard": []}))

deadline = time.time() + int(os.environ.get("POLL_SECONDS", "3000"))
offset = None
while time.time() < deadline:
    try:
        params = {"timeout": 50, "allowed_updates": '["message","callback_query"]'}
        if offset: params["offset"] = offset
        updates = tg("getUpdates", **params).get("result", [])
    except Exception as e:
        print("getUpdates error", e); time.sleep(10); continue
    for u in updates:
        offset = u["update_id"] + 1
        if u.get("callback_query"):
            try: handle_cb(u["callback_query"])
            except Exception as e: print("cb error", repr(e), flush=True)
        elif u.get("message"):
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
