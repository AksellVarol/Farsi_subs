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

def allowed(uid):
    return PUBLIC or not OWNER or str(uid) == OWNER

def fmt_dur(sec):
    sec = int(sec or 0); h, r = divmod(sec, 3600); m, s_ = divmod(r, 60)
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m}:{s_:02d}"

def handle(m):
    chat, uid, mid = m["chat"]["id"], m["from"]["id"], m["message_id"]
    if not allowed(uid):
        tg("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه."); return
    text = (m.get("text") or m.get("caption") or "").strip()
    media = m.get("video") or m.get("document") or m.get("audio") or m.get("animation")
    if text.startswith("/start") and not media:
        tg("sendMessage", chat_id=chat, text=(
            "سلام! 👋\n\n📥 فایل یا فیلم رو بفرست (یا فوروارد کن).\n"
            "🔗 بعد یکی از سرورها رو انتخاب کن تا لینک دانلود مستقیمش رو بگیری.\n"
            "⏳ لینک ۱۲ ساعت اعتبار داره و بعد خودش پاک می‌شه.\n"
            "📦 فایل بزرگ‌تر از ۲ گیگ به چند تیکه تقسیم می‌شه."))
        return
    if not media:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="فایل یا فیلم رو بفرست تا لینکش رو بدم."); return
    name = media.get("file_name") or ("video.mp4" if m.get("video") else "file")
    size = (media.get("file_size") or 0) / 1e6
    lines = [f"🎬 نام: {name}", f"💾 حجم: {size:.0f} مگابایت"]
    if media.get("duration"): lines.append(f"⏱ مدت: {fmt_dur(media['duration'])}")
    if size > 2000: lines.append(f"📦 بیشتر از ۲ گیگه، به چند تیکه تقسیم می‌شه.")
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
    lines.append("\n👇 سرور رو انتخاب کن:")
    kb = {"inline_keyboard": rows}
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="\n".join(lines), reply_markup=json.dumps(kb))

NAMES = {"5": "اولویت آخر اول", "6": "اولویت آخر دوم", "7": "سرور داخلی", "8": "سرور ۵"}

def handle_cb(q):
    data, uid = q.get("data", ""), q["from"]["id"]
    if not allowed(uid):
        tg("answerCallbackQuery", callback_query_id=q["id"], text="⛔️ این ربات خصوصیه."); return
    if data.startswith("X:"):
        cap = {"X:256": "۲۵۶ مگ", "X:2000": "۲ گیگ", "X:100": "۱۰۰ مگ"}.get(data, "۱ گیگ")
        tg("answerCallbackQuery", callback_query_id=q["id"], show_alert="true",
           text=f"🔒 حجم این فایل بیشتر از {cap}ه، این سرور براش فعال نیست. یه سرور دیگه انتخاب کن."); return
    if not data.startswith("L:"):
        tg("answerCallbackQuery", callback_query_id=q["id"]); return
    msg = q["message"]; chat = msg["chat"]["id"]; parts = data.split(":")
    server, src = (parts[1], parts[2]) if len(parts) == 3 else ("3", parts[1])
    gh("actions/workflows/link.yml/dispatches", "POST",
       {"ref": "main", "inputs": {"chat": str(chat), "msg": src, "server": server}})
    tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
    fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    body = (msg.get("text") or "").replace("\n\n👇 سرور رو انتخاب کن:", "")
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
