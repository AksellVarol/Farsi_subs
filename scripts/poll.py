"""Filmsubs bot listener: reads new messages and starts a hardsub / audio / translate run for each one.
Flow: film / audio / link -> spoken-language buttons -> (film) delivery buttons -> subtitle.yml.
Replies to the bot's Persian SRT message are edit commands (scripts/sub_edit.py), handled right here."""
import json, os, re, sys, time, urllib.request, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subs_lib as L
import botapi
import url_check
import film_menu as FM

TOKEN = os.environ["TG_BOT_TOKEN"]
REPO = os.environ["GITHUB_REPOSITORY"]
GH = os.environ["GH_TOKEN"]
OWNER = os.environ.get("TG_OWNER_ID", "").strip()
if not OWNER and os.path.exists("owner_id.txt"):
    OWNER = open("owner_id.txt").read().strip()

def tg(method, **params):
    return botapi.call(method, TOKEN, **params)

def dispatch(inputs):
    inputs = {k: v for k, v in inputs.items() if v not in (None, "")}
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/subtitle.yml/dispatches",
        data=json.dumps({"ref": "main", "inputs": inputs}).encode(), method="POST",
        headers={"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json"})
    urllib.request.urlopen(req, timeout=30)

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

AUDIO_EXT = (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".wma", ".amr")
SUB_EXT = (".srt", ".vtt")
LANG_BTNS = [("🇹🇷 ترکی", "tr"), ("🇬🇧 انگلیسی", "en"), ("🇮🇷 فارسی", "fa"), ("🇪🇸 اسپانیایی", "es"),
             ("🔍 تشخیص خودکار", "auto"), ("✍️ زبان دیگه (دستی)", "ask")]
HELP_CAP = ("✏️ برای ویرایش، دستور رو در جواب همین فایل بفرست؛ فهرست دستورها: «راهنما».\n"
            "🔁 فایل اصلاح‌شده (.srt) رو هم می‌تونی در جواب همین پیام بفرستی تا روی فیلم بسوزونم.")

def is_sub(o):
    return ((o.get("document") or {}).get("file_name") or "").lower().endswith(SUB_EXT)

def is_audio(o):
    if o.get("audio") or o.get("voice"):
        return True
    d = o.get("document") or {}
    return (d.get("mime_type") or "").startswith("audio/") or (d.get("file_name") or "").lower().endswith(AUDIO_EXT)

def media_of(o):
    return o.get("video") or o.get("video_note") or o.get("audio") or o.get("voice") or (
        o.get("document") if o.get("document") and not is_sub(o) else None)

def lang_label(code):
    return "تشخیص خودکار" if code in ("", "auto", None) else f"{L.lang_name(code)} ({code})"

def job_from(o, chat):
    """Rebuild a job from the original message (works after a poller restart)."""
    text = o.get("caption", "") or o.get("text", "") or ""
    cap = L.parse_caption(text)
    ctx = L.full_context(cap["context"], cap["rules"])
    if media_of(o):
        return {"tg_chat": str(chat), "tg_msg": str(o["message_id"]), "video_url": "", "context": ctx,
                "input_kind": "audio" if is_audio(o) else "", "lang": cap["lang"]}
    u = re.search(r"https?://\S+", text)
    if u:
        return {"tg_chat": str(chat), "tg_msg": str(o["message_id"]), "video_url": u.group(0), "tg_is_link": "1",
                "context": ctx, "lang": cap["lang"]}
    return None

def deliver_kb(mid, lang):
    return FM.deliver_kb(mid, lang or "auto")   # 🎞 film / ⬇️ link / 📝 speech-to-text

def lang_kb(mid):
    rows, row = [], []
    for t, c in LANG_BTNS:
        row.append({"text": t, "callback_data": f"G:{c}:{mid}"})
        if len(row) == 2: rows.append(row); row = []
    if row: rows.append(row)
    return json.dumps({"inline_keyboard": rows})

def start_job(chat, job, lang, edit_msg=None):
    """After the language is known: audio starts right away; a film asks how to deliver it."""
    mid = job["tg_msg"]
    if job.get("input_kind") == "audio":
        dispatch({**job, "lang": "" if lang in ("", "auto") else lang, "deliver": "file"})
        text = f"🎙 زبان: {lang_label(lang)}\n🎧 کار شروع شد؛ زیرنویس فارسی و متن کامل همین‌جا میاد."
        if edit_msg: tg("editMessageText", chat_id=chat, message_id=edit_msg, text=text, reply_markup=json.dumps({"inline_keyboard": []}))
        else: tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=text)
        return
    text = f"🎙 زبان: {lang_label(lang)}\n🎬 آخر کار چی برات بفرستم؟"
    if edit_msg: tg("editMessageText", chat_id=chat, message_id=edit_msg, text=text, reply_markup=deliver_kb(mid, lang))
    else: tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=text, reply_markup=deliver_kb(mid, lang))

PENDING = {}     # reburn jobs (corrected SRT) by message id
WAIT_LANG = {}   # chat -> (original message, bot message id) while waiting for a typed language
SRT_NAMES = {}

def handle(m):
    chat, uid, mid = m["chat"]["id"], str(m["from"]["id"]), m["message_id"]
    if OWNER and uid != OWNER:
        tg("sendMessage", chat_id=chat, text="⛔️ این ربات خصوصیه."); return
    if not OWNER:
        tg("sendMessage", chat_id=chat, text=f"شناسهٔ شما: {uid}"); return
    text = (m.get("text", "") or m.get("caption", "") or "").strip()
    rep = m.get("reply_to_message") or {}
    if text.startswith("/start"):
        WAIT_LANG.pop(chat, None)
        tg("sendMessage", chat_id=chat, text=(
            "سلام! 👋 به ربات زیرنویس فارسی خوش اومدی.\n\n"
            "🎬 فیلم (تا ۲ گیگ)، لینک مستقیمش، یا فایل صوتی/ویس رو بفرست.\n"
            "🎙 بعد زبان گفتار رو انتخاب کن (یا «تشخیص خودکار»).\n"
            "📝 فایل .srt یا .vtt تنها هم بفرستی، فقط ترجمه‌ش می‌کنم.\n"
            "🧭 توی کپشن می‌تونی بنویسی:\n«زمینه: لحن و اسم‌ها، مثلاً Arthur = آرتور»\n«زبان: ترکی»\n"
            "⏳ فیلم ۱ تا ۴ ساعت طول می‌کشه؛ آخرش فیلم یا لینک، و زیرنویس (.srt و .txt) میاد.\n"
            "✏️ روی فایل زیرنویس با دستور ویرایش کن («راهنما» رو در جوابش بفرست)."))
        return
    # a typed language after "✍️ زبان دیگه"
    if chat in WAIT_LANG and text and not media_of(m) and not is_sub(m) and not rep.get("document"):
        code = L.lang_code(text)
        if not code:
            tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
               text="این زبان رو نشناختم 🤔 دوباره بنویس؛ مثلاً «آلمانی»، «german» یا «de».")
            return
        o, _ = WAIT_LANG.pop(chat)
        job = job_from(o, chat)
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=f"✅ زبان: {lang_label(code)}")
        if job: start_job(chat, job, code)
        return
    # edit commands on the bot's Persian SRT message
    if rep and is_sub(rep) and "pid:" in (rep.get("caption") or "") and not m.get("document") and text:
        edit(chat, mid, rep, text); return
    if is_sub(m):
        reburn(m, chat, mid); return
    if not media_of(m) and is_sub(rep):
        offer_translate(chat, rep["message_id"], rep); return
    job = job_from(m, chat)
    if not job:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid,
           text="فیلم، فایل صوتی یا لینک مستقیم فیلم رو بفرست.")
        return
    note = ""
    if job.get("video_url") and not media_of(m):
        # a direct (e.g. 12-hour signed) cloud link: check it now, before anything starts
        ok, note, res = url_check.check_link(job["video_url"])
        print("link check", json.dumps({k: res.get(k) for k in ("kind", "status", "size", "name", "expires_in")}), flush=True)
        if not ok:
            tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=note); return
    if job.get("lang"):
        if note: tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=note)
        start_job(chat, job, job["lang"]); return
    what = "🎧 فایل صوتی رسید." if job.get("input_kind") == "audio" else "🎬 دریافت شد."
    if note: what = note
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=what + "\n🎙 زبان گفتارش چیه؟", reply_markup=lang_kb(mid))

def reburn(m, chat, mid):
    """A corrected .srt/.vtt sent as a reply: burn it onto the original film, skipping transcription."""
    o = m.get("reply_to_message") or {}
    cap = o.get("caption", "") or o.get("text", "") or ""
    r = re.search(r"ref:(m\d+|u\S+)", cap)
    job = None
    if r:
        v = r.group(1)
        if v[0] == "m": job = {"tg_chat": str(chat), "tg_msg": v[1:], "video_url": ""}
        else: job = {"tg_chat": str(chat), "tg_msg": str(mid), "video_url": v[1:], "tg_is_link": "1"}
    elif media_of(o) and not is_sub(o) and not is_audio(o):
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

def offer_translate(chat, mid, m):
    """An SRT/VTT with no film: offer to just translate it to Persian."""
    SRT_NAMES[str(mid)] = (m.get("document") or {}).get("file_name") or "subtitles.srt"
    tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=(
        "📝 فایل زیرنویس رسید.\n"
        "اگه فقط ترجمه‌ش رو می‌خوای دکمهٔ زیر رو بزن.\n"
        "🧭 زمینه (لحن و اسم‌ها) رو می‌تونی توی کپشن همین فایل بنویسی: «زمینه: ...».\n"
        "اگه می‌خوای روی فیلم بسوزونمش، در جواب پیام فیلم بفرستش."),
       reply_markup=json.dumps({"inline_keyboard": [[{"text": "🌐 فقط ترجمه به فارسی (بدون فیلم)", "callback_data": f"S:{mid}"}]]}))

# ------------------------------------------------------------------ edit commands
def translator_factory(ctx, lang):
    return L.Translator(ctx, lang, lambda *a: print(*a, flush=True))

def send_subs(chat, reply_to, st, pid, ref, note, name="subtitles"):
    import sub_edit as E
    cues = E.fa_cues(st)
    cap = (note + "\n\n" if note else "") + HELP_CAP + f"\n\n{('ref:' + ref + ' ') if ref else ''}pid:{pid}"
    sent = botapi.send_document(chat, f"{name}.fa.srt", L.to_srt(cues), cap, reply_to, TOKEN)
    botapi.send_document(chat, f"{name}.fa.txt", L.to_txt(cues), "📄 متن خالص فارسی", sent["message_id"], TOKEN)
    return sent

def edit(chat, mid, rep, text):
    import sub_edit as E, sub_state as S
    cap = rep.get("caption") or ""
    pid = re.search(r"pid:(\S+)", cap).group(1)
    ref = (re.search(r"ref:(\S+)", cap) or [None, None])[1]
    name = re.sub(r"\.fa\.srt$|\.srt$|\.vtt$", "", (rep.get("document") or {}).get("file_name") or "subtitles") or "subtitles"
    if not E.is_command(text):
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=E.HELP); return
    st = None
    try:
        st = S.load(pid)
    except Exception as e:
        print("state load failed", e, flush=True)
    if st is None:   # older message: rebuild from the file itself (no source text, so no re-translate)
        segs = L.parse_subs(L.read_text(botapi.download(rep["document"]["file_id"], TOKEN)), keep_lines=True)
        st = {"cues": [[a, b, "", t] for a, b, t in segs], "context": "", "rules": [], "lang": ""}
    if text.strip().split()[0] in ("بازترجمه",):
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="⏳ دارم ترجمه می‌کنم…")
    try:
        reply, changed, extra = E.apply(st, text, translator_factory)
    except ValueError as e:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=f"⚠️ {e}"); return
    if changed:
        S.save(pid, st)
        send_subs(chat, mid, st, pid, ref, reply, name)
    elif extra == "vtt":
        botapi.send_document(chat, f"{name}.fa.vtt", L.to_vtt(E.fa_cues(st)), reply, mid, TOKEN)
    elif extra == "burn":
        r = re.match(r"(m\d+|u\S+)", ref or "")
        if not r:
            tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text="⚠️ فیلمی به این زیرنویس وصل نیست."); return
        sent = send_subs(chat, mid, st, pid, ref, "🔥 همین نسخه روی فیلم سوزونده می‌شه.", name)
        v = r.group(1)
        job = ({"tg_chat": str(chat), "tg_msg": v[1:], "video_url": ""} if v[0] == "m" else
               {"tg_chat": str(chat), "tg_msg": str(mid), "video_url": v[1:], "tg_is_link": "1"})
        PENDING[str(sent["message_id"])] = {**job, "srt": str(sent["message_id"])}
        tg("sendMessage", chat_id=chat, reply_to_message_id=sent["message_id"], text="آخر کار چی برات بفرستم؟",
           reply_markup=json.dumps({"inline_keyboard": [[{"text": "🎞 فیلم با زیرنویس چسبیده", "callback_data": f"D:file:{sent['message_id']}"}],
                                                        [{"text": "⬇️ لینک دانلود مستقیم", "callback_data": f"D:link:{sent['message_id']}"}]]}))
    else:
        tg("sendMessage", chat_id=chat, reply_to_message_id=mid, text=reply)

# ------------------------------------------------------------------ buttons
def handle_cb(q):
    data, uid = q.get("data", ""), str(q["from"]["id"])
    if OWNER and uid != OWNER:
        tg("answerCallbackQuery", callback_query_id=q["id"], text="⛔️ این ربات خصوصیه."); return
    msg = q["message"]; chat = msg["chat"]["id"]
    o = msg.get("reply_to_message") or {}
    if data.startswith("S:"):
        src = data[2:]
        name = SRT_NAMES.pop(src, None) or ((o.get("document") or {}).get("file_name")) or "subtitles.srt"
        cap = L.parse_caption(o.get("caption", "") or "")
        dispatch({"tg_chat": str(chat), "tg_msg": src, "video_url": "", "srt": src, "srt_only": "1", "srt_name": name,
                  "context": L.full_context(cap["context"], cap["rules"]), "input_kind": "vtt" if L.is_vtt_name(name) else ""})
        tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
        tg("editMessageText", chat_id=chat, message_id=msg["message_id"],
           text="🌐 ترجمه شروع شد؛ چند دقیقه دیگه زیرنویس فارسی همین‌جا میاد.", reply_markup=json.dumps({"inline_keyboard": []}))
        return
    if data.startswith("G:"):
        _, code, src = data.split(":", 2)
        job = job_from(o, chat) if o else None
        if not job:
            tg("answerCallbackQuery", callback_query_id=q["id"], show_alert="true", text="این پیام قدیمی شده، دوباره بفرست.")
            return
        tg("answerCallbackQuery", callback_query_id=q["id"])
        if code == "ask":
            WAIT_LANG[chat] = (o, msg["message_id"])
            tg("editMessageText", chat_id=chat, message_id=msg["message_id"],
               text="✍️ اسم زبان رو بنویس (فارسی یا انگلیسی، یا کدش)؛ مثلاً «آلمانی»، «german» یا «de».",
               reply_markup=json.dumps({"inline_keyboard": []}))
            return
        start_job(chat, job, code, edit_msg=msg["message_id"])
        return
    r = FM.parse(data)
    if r["kind"] in ("tx_menu", "back", "tx_start"):
        tx_cb(q, r, msg, chat, o); return
    if not data.startswith("D:"):
        tg("answerCallbackQuery", callback_query_id=q["id"]); return
    parts = data.split(":")
    mode, src = parts[1], parts[2]
    lang = parts[3] if len(parts) > 3 else ""
    job = PENDING.pop(src, None)
    if not job and o:
        if is_sub(o):
            job = None
        else:
            job = job_from(o, chat)
    if not job:
        tg("answerCallbackQuery", callback_query_id=q["id"], show_alert="true", text="این پیام قدیمی شده، فیلم رو دوباره بفرست.")
        tg("editMessageReplyMarkup", chat_id=chat, message_id=msg["message_id"], reply_markup=json.dumps({"inline_keyboard": []}))
        return
    if lang and lang != "auto": job["lang"] = lang
    elif lang == "auto": job["lang"] = ""
    dispatch({**job, "deliver": mode})
    tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
    what = "لینک دانلود مستقیم" if mode == "link" else "فیلم با زیرنویس فارسی"
    tg("editMessageText", chat_id=chat, message_id=msg["message_id"],
       text="🎬 کار شروع شد؛ وقتی تموم شد {} همین‌جا میاد.".format(what), reply_markup=json.dumps({"inline_keyboard": []}))

def tx_cb(q, r, msg, chat, o):
    """📝 متن گفتار: speech-to-text only (subtitle.yml deliver=transcript: no burn, no video upload)."""
    lang = r["lang"] or "auto"
    head = f"🎙 زبان: {lang_label(lang)}\n"
    if r["kind"] == "tx_menu":
        tg("answerCallbackQuery", callback_query_id=q["id"])
        tg("editMessageText", chat_id=chat, message_id=msg["message_id"], text=head + "👇 کدوم رو می‌خوای؟",
           reply_markup=FM.tr_kb(r["mid"], lang, back_lang=lang)); return
    if r["kind"] == "back":
        tg("answerCallbackQuery", callback_query_id=q["id"])
        tg("editMessageText", chat_id=chat, message_id=msg["message_id"], text=head + "🎬 آخر کار چی برات بفرستم؟",
           reply_markup=deliver_kb(r["mid"], lang)); return
    job = job_from(o, chat) if o and not is_sub(o) else None
    if not job:
        tg("answerCallbackQuery", callback_query_id=q["id"], show_alert="true", text="این پیام قدیمی شده، فیلم رو دوباره بفرست.")
        tg("editMessageReplyMarkup", chat_id=chat, message_id=msg["message_id"], reply_markup=json.dumps({"inline_keyboard": []}))
        return
    dispatch({**job, **FM.tx_inputs(lang, r["translate"])})
    tg("answerCallbackQuery", callback_query_id=q["id"], text="شروع شد ⏳")
    tg("editMessageText", chat_id=chat, message_id=msg["message_id"], text=head + FM.tx_started_text(r["translate"]),
       reply_markup=json.dumps({"inline_keyboard": []}))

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
            print("msg", m.get("message_id"), (m.get("text") or "")[:40], bool(media_of(m)), flush=True)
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
