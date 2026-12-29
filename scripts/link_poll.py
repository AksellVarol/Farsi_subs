"""Link bot listener: a film sent to the bot starts link.yml, which returns a temporary tmp0.cc link."""
import json, os, re, sys, time, urllib.request, urllib.parse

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

def allowed(uid):
    return PUBLIC or not OWNER or str(uid) == OWNER

def fmt_dur(sec):
    sec = int(sec or 0); h, r = divmod(sec, 3600); m, s_ = divmod(r, 60)
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m}:{s_:02d}"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subs_lib as SL

AUDIO_EXT = (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".wma", ".amr")
VIDEO_EXT = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts", ".flv", ".wmv", ".3gp")
LANG_BTNS = [("🇹🇷 ترکی", "tr"), ("🇬🇧 انگلیسی", "en"), ("🇮🇷 فارسی", "fa"), ("🇪🇸 اسپانیایی", "es"),
             ("🔍 تشخیص خودکار", "auto"), ("✍️ زبان دیگه (دستی)", "ask")]
WAIT_LANG = {}   # chat -> (source message id, bot message id)

def media_of(m):
    return m.get("video") or m.get("document") or m.get("audio") or m.get("animation") or m.get("voice") or m.get("video_note")

def is_av(m):
    """Video or audio (something with sound to extract or transcribe)."""
    if m.get("video") or m.get("audio") or m.get("voice") or m.get("video_note") or m.get("animation"):
        return True
    d = m.get("document") or {}
    mt, fn = d.get("mime_type") or "", (d.get("file_name") or "").lower()
    return mt.startswith(("video/", "audio/")) or fn.endswith(AUDIO_EXT + VIDEO_EXT)

def info_lines(m):
    media = media_of(m)
    name = media.get("file_name") or ("video.mp4" if m.get("video") else "voice.ogg" if m.get("voice") else "file")
    size = (media.get("file_size") or 0) / 1e6
    lines = [f"🎬 نام: {name}", f"💾 حجم: {size:.0f} مگابایت"]
    if media.get("duration"): lines.append(f"⏱ مدت: {fmt_dur(media['duration'])}")
    return lines, size

def menu_kb(mid, av):
    rows = [[{"text": "⬇️ دانلود", "callback_data": f"M:dl:{mid}"}]]
    if av:
        rows.append([{"text": "🎵 فقط صدا", "callback_data": f"M:au:{mid}"}])
        rows.append([{"text": "📝 متن گفتار", "callback_data": f"M:tx:{mid}"}])
    return {"inline_keyboard": rows}

def server_kb(mid, size):
    rows = []
    rows.append([{"text": "🇮🇷 سرور داخلی (تا ۲ گیگ)", "callback_data": f"L:7:{mid}"}] if size <= 2000 else
                [{"text": "🔒 سرور داخلی (تا ۲ گیگ) - غیرفعال", "callback_data": "X:2000"}])
    rows.append([{"text": "⬇️ سرور ۱ (تا ۲۵۶ مگ)", "callback_data": f"L:1:{mid}"}] if size <= 256 else
                [{"text": "🔒 سرور ۱ (تا ۲۵۶ مگ) - غیرفعال", "callback_data": "X:256"}])
    rows.append([{"text": "⬇️ سرور ۲ (تا ۱۰۰ مگ)", "callback_data": f"L:2:{mid}"}] if size <= 95 else
                [{"text": "🔒 سرور ۲ (تا ۱۰۰ مگ) - غیرفعال", "callback_data": "X:100"}])
    rows.append([{"text": "⬇️ سرور ۳ (بدون محدودیت)", "callback_data": f"L:3:{mid}"}])
    rows.append([{"text": "⬇️ سرور ۴ (بدون محدودیت، کندتر)", "callback_data": f"L:4:{mid}"}])
    rows.append([{"text": "⬇️ سرور ۵ (تا ۱۰ گیگ)", "callback_data": f"L:8:{mid}"}])
    rows.append([{"text": "⬇️ اولویت آخر اول", "callback_data": f"L:5:{mid}"}])
    rows.append([{"text": "⬇️ اولویت آخر دوم", "callback_data": f"L:6:{mid}"}])
    rows.append([{"text": "↩️ برگشت", "callback_data": f"M:back:{mid}"}])
    return {"inline_keyboard": rows}

def lang_kb(mid):
    rows, row = [], []
    for t, c in LANG_BTNS:
        row.append({"text": t, "callback_data": f"T:{c}:{mid}"})
        if len(row) == 2: rows.append(row); row = []
    if row: rows.append(row)
    rows.append([{"text": "↩️ برگشت", "callback_data": f"M:back:{mid}"}])
    return {"inline_keyboard": rows}

def tr_kb(mid, lang):
    return {"inline_keyboard": [[{"text": "📝 متن اصلی", "callback_data": f"X:o:{lang}:{mid}"}],
                                [{"text": "🌐 ترجمه فارسی", "callback_data": f"X:f:{lang}:{mid}"}],
                                [{"text": "↩️ برگشت", "callback_data": f"M:back:{mid}"}]]}

def lang_label(code):
    return "تشخیص خودکار" if code in ("", "auto") else f"{SL.lang_name(code)} ({code})"

def handle(m):
    chat, uid, mid = m["chat"]["id"], m["from"]["id"], m["message_id"]
    if not allowed(uid):
        tg("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه."); return
    text = (m.get("text") or m.get("caption") or "").strip()
    media = media_of(m)
    if text.startswith("/start") and not media:
        WAIT_LANG.pop(chat, None)
        tg("sendMessage", chat_id=chat, text=(
            "سلام! 👋\n\n📥 فایل یا فیلم رو بفرست (یا فوروارد کن).\n"
            "⬇️ «دانلود»: یکی از سرورها رو انتخاب کن تا لینک مستقیم بگیری (با لینک پخش آنلاین، هر جا ممکن باشه).\n"
            "🎵 «فقط صدا»: صدای فیلم رو جدا می‌کنم و لینکش رو می‌دم.\n"
            "📝 «متن گفتار»: متن کامل حرف‌ها (.txt و .srt)، اصلی یا ترجمه فارسی.\n"
            "⏳ لینک ۱۲ ساعت اعتبار داره و بعد خودش پاک می‌شه.\n"
            "📦 فایل بزرگ‌تر از ۲ گیگ به چند تیکه تقسیم می‌شه."))
        return
    if chat in WAIT_LANG and text and not media:
        code = SL.lang_code(text)
        if not code:
            tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
               text="این زبان رو نشناختم 🤔 دوباره بنویس؛ مثلاً «آلمانی»، «german» یا «de»."); return
        src, _ = WAIT_LANG.pop(chat)
        tg("sendMessage", chat_id=chat, reply_to_message_id=src, text=f"✅ زبان: {lang_label(code)}\n👇 کدوم رو می‌خوای؟",
           reply_markup=json.dumps(tr_kb(src, code)))
        return
    if not media:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="فایل یا فیلم رو بفرست تا لینکش رو بدم."); return
    lines, size = info_lines(m)
    if size > 2000: lines.append("📦 بیشتر از ۲ گیگه، به چند تیکه تقسیم می‌شه.")
    lines.append("\n👇 چی کار کنم؟")
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="\n".join(lines),
       reply_markup=json.dumps(menu_kb(mid, is_av(m))))

NAMES = {"5": "اولویت آخر اول", "6": "اولویت آخر دوم", "7": "سرور داخلی", "8": "سرور ۵"}

def body_of(msg):
    t = msg.get("text") or ""
    for cut in ("\n\n👇", "\n\n🎙", "\n\n⏳"):
        if cut in t: t = t[:t.index(cut)]
    return t

def dispatch_link(chat, src, server, mode="download", lang="", translate=""):
    inputs = {"chat": str(chat), "msg": src, "server": server}
    if mode != "download":
        inputs.update({"mode": mode, "lang": lang, "translate": translate})
    gh("actions/workflows/link.yml/dispatches", "POST", {"ref": "main", "inputs": inputs})

def handle_cb(q):
    data, uid = q.get("data", ""), q["from"]["id"]
    if not allowed(uid):
        tg("answerCallbackQuery", callback_query_id=q["id"], text="⛔️ این ربات خصوصیه."); return
    if data.startswith("X:") and data.count(":") == 1:
        cap = {"X:256": "۲۵۶ مگ", "X:2000": "۲ گیگ", "X:100": "۱۰۰ مگ"}.get(data, "۱ گیگ")
        tg("answerCallbackQuery", callback_query_id=q["id"], show_alert="true",
           text=f"🔒 حجم این فایل بیشتر از {cap}ه، این سرور براش فعال نیست. یه سرور دیگه انتخاب کن."); return
    msg = q["message"]; chat = msg["chat"]["id"]; o = msg.get("reply_to_message") or {}
    body = body_of(msg)
    def edit(text, kb):
        tg("editMessageText", chat_id=chat, message_id=msg["message_id"], text=text, reply_markup=json.dumps(kb))
    if data.startswith("M:"):
        _, what, src = data.split(":", 2)
        tg("answerCallbackQuery", callback_query_id=q["id"])
        WAIT_LANG.pop(chat, None)
        if what == "back":
            edit(body + "\n\n👇 چی کار کنم؟", menu_kb(src, is_av(o) if o else True))
        elif what == "dl":
            size = ((media_of(o) or {}).get("file_size") or 0) / 1e6 if o else 0
            if not o:
                mm = re.search(r"حجم: (\d+)", body); size = float(mm.group(1)) if mm else 0
            edit(body + "\n\n👇 سرور رو انتخاب کن:", server_kb(src, size))
        elif what == "au":
            dispatch_link(chat, src, "auto", "audio")
            edit(body + "\n\n⏳ دارم صدا رو جدا می‌کنم و لینکش رو می‌سازم... چند دقیقه صبر کن.", {"inline_keyboard": []})
        elif what == "tx":
            edit(body + "\n\n🎙 زبان گفتارش چیه؟", lang_kb(src))
        return
    if data.startswith("T:"):
        _, code, src = data.split(":", 2)
        tg("answerCallbackQuery", callback_query_id=q["id"])
        if code == "ask":
            WAIT_LANG[chat] = (int(src), msg["message_id"])
            edit(body + "\n\n✍️ اسم زبان رو بنویس (فارسی یا انگلیسی، یا کدش)؛ مثلاً «آلمانی»، «german» یا «de».",
                 {"inline_keyboard": [[{"text": "↩️ برگشت", "callback_data": f"M:back:{src}"}]]})
            return
        edit(body + f"\n\n🎙 زبان: {lang_label(code)}\n👇 کدوم رو می‌خوای؟", tr_kb(src, code))
        return
    if data.startswith("X:"):
        _, kind, code, src = data.split(":", 3)
        dispatch_link(chat, src, "auto", "transcript", "" if code == "auto" else code, "1" if kind == "f" else "")
        tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
        what = "متن اصلی و ترجمه فارسی" if kind == "f" else "متن گفتار"
        edit(body + f"\n\n🎙 زبان: {lang_label(code)}\n⏳ دارم {what} رو آماده می‌کنم؛ بسته به طول فایل چند دقیقه تا یکی دو ساعت.",
             {"inline_keyboard": []})
        return
    if not data.startswith("L:"):
        tg("answerCallbackQuery", callback_query_id=q["id"]); return
    parts = data.split(":")
    server, src = (parts[1], parts[2]) if len(parts) == 3 else ("3", parts[1])
    dispatch_link(chat, src, server)
    tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
    fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    tg("editMessageText", chat_id=chat, message_id=msg["message_id"],
       text=body + f"\n\n⏳ در حال ساخت لینک روی {NAMES.get(server, 'سرور ' + server.translate(fa))}... چند دقیقه صبر کن.",
       reply_markup=json.dumps({"inline_keyboard": []}))

deadline = time.time() + int(os.environ.get("POLL_SECONDS", "3000"))
offset = None
while time.time() < deadline:
    try:
        p = {"timeout": 50, "allowed_updates": '["message","callback_query"]'}
        if offset: p["offset"] = offset
        updates = tg("getUpdates", **p).get("result", [])
    except Exception as e:
        print("getUpdates error", e); time.sleep(10); continue
    for u in updates:
        offset = u["update_id"] + 1
        m, q = u.get("message"), u.get("callback_query")
        try:
            if q: handle_cb(q)
            elif m: handle(m)
        except Exception as e:
            print("handle error", repr(e), flush=True)
            try:
                c = (m or (q or {}).get("message") or {}).get("chat", {}).get("id")
                if c: tg("sendMessage", chat_id=c, text="⚠️ خطا، دوباره امتحان کن.")
            except Exception: pass
if offset:
    try: tg("getUpdates", offset=offset, timeout=0)
    except Exception: pass
gh("actions/workflows/link-poll.yml/dispatches", "POST", {"ref": "main"})
print("relaunched")
