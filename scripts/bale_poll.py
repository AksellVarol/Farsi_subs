"""Always-on listener for the Bale bot: starts a hardsub run for each film sent to it."""
import json, os, re, sys, time, urllib.request, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import film_menu as FM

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

def tg_mirror(text):
    """Copy a Bale result to the owner's Telegram chat (best effort)."""
    tok = os.environ.get("TG_BOT_TOKEN", "")
    chat = os.environ.get("TG_MIRROR_CHAT", "").strip()
    if not chat and os.path.exists("owner_id.txt"): chat = open("owner_id.txt").read().strip()
    if not chat and os.path.exists("../owner_id.txt"): chat = open("../owner_id.txt").read().strip()
    if not tok or not chat: return
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage",
            data=urllib.parse.urlencode({"chat_id": chat, "text": "📨 از بله:\n" + text}).encode(), timeout=30).read()
    except Exception as e:
        print("tg mirror failed", e, flush=True)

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
         "✅ آخرش فیلم با زیرنویس فارسی چسبیده همین‌جا برات میاد.\n"
         "📝 فایل زیرنویس (.srt) هم جدا میاد؛ اگه ویرایشش کنی و در جواب همون پیام بفرستی، دوباره روی فیلم می‌سوزونمش.")

def handle(m):
    chat, uid, mid = m["chat"]["id"], str(m["from"]["id"]), m["message_id"]
    if not OWNER:
        bale("sendMessage", chat_id=chat, text=f"شناسهٔ شما: {uid}"); return
    if uid != OWNER:
        bale("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه."); return
    doc = m.get("document") or {}
    if (doc.get("file_name") or "").lower().endswith(".srt"):
        reburn(m, chat, mid, doc); return
    media = m.get("video") or m.get("document")
    text = m.get("text", "") or m.get("caption", "")
    if text.strip().startswith("/start"):
        bale("sendMessage", chat_id=chat, text=HELLO); return
    url = re.search(r"https?://\S+", text)
    base = {"platform": "bale", "tg_chat": str(chat), "tg_msg": str(mid)}
    if media:
        job = {**base, "video_url": "", "file_id": media["file_id"], "file_name": media.get("file_name") or ""}
    elif url:
        job = {**base, "video_url": url.group(0), "tg_is_link": "1"}
    else:
        bale("sendMessage", chat_id=chat, reply_to_message_id=mid, text="فیلم رو بفرست یا لینک مستقیمش رو."); return
    PENDING[str(mid)] = job
    bale("sendMessage", chat_id=chat, reply_to_message_id=mid, text="🎬 دریافت شد. آخر کار چی برات بفرستم؟", reply_markup=FM.deliver_kb(mid))

PENDING = {}

def is_srt(o):
    return ((o.get("document") or {}).get("file_name") or "").lower().endswith(".srt")

def reburn(m, chat, mid, doc):
    """A corrected .srt sent as a reply: burn it onto the original film, skipping transcription."""
    o = m.get("reply_to_message") or {}
    cap = o.get("caption", "") or o.get("text", "") or ""
    r = re.search(r"ref:(f\S+|u\S+)", cap)
    base = {"platform": "bale", "tg_chat": str(chat), "tg_msg": str(mid), "srt": doc["file_id"]}
    job = None
    if r:
        v = r.group(1)
        if v[0] == "f": job = {**base, "video_url": "", "file_id": v[1:]}
        else: job = {**base, "video_url": v[1:], "tg_is_link": "1"}
    elif (o.get("video") or o.get("document")) and not is_srt(o):
        med = o.get("video") or o.get("document")
        job = {**base, "video_url": "", "file_id": med["file_id"], "file_name": med.get("file_name") or ""}
    else:
        u = re.search(r"https?://\S+", cap)
        if u: job = {**base, "video_url": u.group(0), "tg_is_link": "1"}
    if not job:
        bale("sendMessage", chat_id=chat, reply_to_message_id=mid, text=(
            "📝 فایل زیرنویس رسید، ولی نمی‌دونم مال کدوم فیلمه.\n"
            "در جواب پیام زیرنویسی که ربات فرستاده (یا پیام خود فیلم) بفرستش."))
        return
    PENDING[str(mid)] = job
    bale("sendMessage", chat_id=chat, reply_to_message_id=mid,
         text="📝 زیرنویس اصلاح‌شده رسید؛ همین رو بدون ترجمهٔ دوباره روی فیلم می‌سوزونم. آخر کار چی برات بفرستم؟",
         reply_markup=json.dumps({"inline_keyboard": [[{"text": "🎞 فیلم با زیرنویس چسبیده", "callback_data": f"D:file:{mid}"}], [{"text": "⬇️ لینک دانلود مستقیم", "callback_data": f"D:link:{mid}"}]]}))

def handle_cb(q):
    data, uid = q.get("data", ""), str(q["from"]["id"])
    if uid != OWNER:
        bale("answerCallbackQuery", callback_query_id=q["id"], text="⛔️ این ربات خصوصیه."); return
    r = FM.parse(data)
    msg = q["message"]; chat = msg["chat"]["id"]
    if r["kind"] in ("tx_menu", "tx_lang", "back", "tx_start"):
        tx_cb(q, r, msg, chat); return
    if not data.startswith("D:"): return
    _, mode, src = data.split(":", 2)
    job = PENDING.pop(src, None) or job_from_reply(msg, chat, src)
    if not job:
        try: bale("answerCallbackQuery", callback_query_id=q["id"], text="این پیام قدیمی شده، فیلم رو دوباره بفرست.")
        except Exception: pass
        return
    dispatch({**job, "deliver": mode})
    try: bale("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
    except Exception: pass
    what = "لینک دانلود مستقیم" if mode == "link" else "فیلم با زیرنویس فارسی"
    try:
        bale("editMessageText", chat_id=chat, message_id=msg["message_id"],
             text="🎬 کار شروع شد؛ وقتی تموم شد {} همین‌جا میاد.".format(what), reply_markup=json.dumps({"inline_keyboard": []}))
    except Exception:
        bale("sendMessage", chat_id=chat, reply_to_message_id=int(src), text="🎬 کار شروع شد؛ وقتی تموم شد {} همین‌جا میاد.".format(what))
    tg_mirror("🎬 یه فایل از بله رسید و کار شروع شد؛ نتیجه اینجا هم میاد.")

def job_from_reply(msg, chat, src):
    """Rebuild a job from the film message the bot's menu replies to (works after a poller restart)."""
    o = msg.get("reply_to_message") or {}
    med = o.get("video") or o.get("document")
    u = re.search(r"https?://\S+", o.get("text", "") or o.get("caption", "") or "")
    base = {"platform": "bale", "tg_chat": str(chat), "tg_msg": src}
    if is_srt(o): return None
    if med: return {**base, "video_url": "", "file_id": med["file_id"], "file_name": med.get("file_name") or ""}
    if u: return {**base, "video_url": u.group(0), "tg_is_link": "1"}
    return None

def tx_cb(q, r, msg, chat):
    """📝 متن گفتار: language -> original text / Persian translation -> subtitle.yml deliver=transcript."""
    def edit(text, kb):
        try: bale("editMessageText", chat_id=chat, message_id=msg["message_id"], text=text, reply_markup=kb)
        except Exception: bale("sendMessage", chat_id=chat, reply_to_message_id=int(r["mid"]), text=text, reply_markup=kb)
    def ack(text=""):
        try: bale("answerCallbackQuery", callback_query_id=q["id"], **({"text": text} if text else {}))
        except Exception: pass
    src = r["mid"]
    if r["kind"] == "back":
        ack(); edit("🎬 دریافت شد. آخر کار چی برات بفرستم؟", FM.deliver_kb(src)); return
    if r["kind"] == "tx_menu":
        ack(); edit("🎙 زبان گفتارش چیه؟", FM.lang_kb(src)); return
    head = f"🎙 زبان: {lang_label(r['lang'])}\n"
    if r["kind"] == "tx_lang":
        ack(); edit(head + "👇 کدوم رو می‌خوای؟", FM.tr_kb(src, r["lang"])); return
    job = PENDING.pop(src, None) or job_from_reply(msg, chat, src)
    if not job:
        ack("این پیام قدیمی شده، فیلم رو دوباره بفرست."); return
    dispatch({**job, **FM.tx_inputs(r["lang"], r["translate"])})
    ack("شروع شد ⏳")
    edit(head + FM.tx_started_text(r["translate"]), json.dumps({"inline_keyboard": []}))
    tg_mirror("🎬 یه فایل از بله رسید و کار شروع شد؛ نتیجه اینجا هم میاد.")

def lang_label(code):
    names = {c: t.split(" ", 1)[1] for t, c in FM.LANG_BTNS}
    return "تشخیص خودکار" if code in ("", "auto", None) else f"{names.get(code, code)} ({code})"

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
        if u.get("callback_query"):
            try: handle_cb(u["callback_query"])
            except Exception as e: print("cb error", repr(e), flush=True)
            continue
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
