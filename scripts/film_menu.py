"""Film bots' (Telegram Filmsubs + Bale) delivery menu and the speech-to-text button (Ali 2027-01-01).
Same label and sub-choices as the link bot's «📝 متن گفتار»: 📝 متن اصلی / 🌐 ترجمه فارسی.
Callback data:
  D:file:<mid>[:<lang>]   burned film            D:link:<mid>[:<lang>]   direct link
  D:tx:<mid>[:<lang>]     open speech-to-text    X:o|f:<lang>:<mid>      start it (o = original text, f = + Persian)
  B:<mid>[:<lang>]        back to the delivery menu
  (Bale, no language step before the menu) T:<lang>:<mid> language picked for speech-to-text
Pure functions only, so tools/test_film_menu.py can import them."""
import json

FILE_BTN = "🎞 فیلم با زیرنویس چسبیده"
LINK_BTN = "⬇️ لینک دانلود مستقیم"
TX_BTN = "📝 متن گفتار"
BACK_BTN = "↩️ برگشت"
LANG_BTNS = [("🇹🇷 ترکی", "tr"), ("🇬🇧 انگلیسی", "en"), ("🇮🇷 فارسی", "fa"), ("🇪🇸 اسپانیایی", "es"),
             ("🔍 تشخیص خودکار", "auto")]

def _sfx(lang):
    return f":{lang}" if lang is not None else ""

def deliver_kb(mid, lang=None):
    """lang None = Bale (old callback format without a language)."""
    s = _sfx(lang)
    return json.dumps({"inline_keyboard": [[{"text": FILE_BTN, "callback_data": f"D:file:{mid}{s}"}],
                                           [{"text": LINK_BTN, "callback_data": f"D:link:{mid}{s}"}],
                                           [{"text": TX_BTN, "callback_data": f"D:tx:{mid}{s}"}]]})

def tr_kb(mid, lang, back_lang=None):
    """The link bot's sub-choices. back_lang: what the back button reopens (None = Bale menu)."""
    lg = lang or "auto"
    return json.dumps({"inline_keyboard": [[{"text": "📝 متن اصلی", "callback_data": f"X:o:{lg}:{mid}"}],
                                           [{"text": "🌐 ترجمه فارسی", "callback_data": f"X:f:{lg}:{mid}"}],
                                           [{"text": BACK_BTN, "callback_data": f"B:{mid}{_sfx(back_lang)}"}]]})

def lang_kb(mid):
    """Bale: spoken language for speech-to-text (Turkish picks Bitig)."""
    rows, row = [], []
    for t, c in LANG_BTNS:
        row.append({"text": t, "callback_data": f"T:{c}:{mid}"})
        if len(row) == 2: rows.append(row); row = []
    if row: rows.append(row)
    rows.append([{"text": BACK_BTN, "callback_data": f"B:{mid}"}])
    return json.dumps({"inline_keyboard": rows})

def parse(data):
    """Callback data -> dict(kind, mid, lang, mode, translate). kind: deliver | tx_menu | tx_start | tx_lang | back | None."""
    p = (data or "").split(":")
    if p[0] == "D" and len(p) >= 3:
        lang = p[3] if len(p) > 3 else None
        if p[1] == "tx":
            return {"kind": "tx_menu", "mid": p[2], "lang": lang}
        return {"kind": "deliver", "mid": p[2], "lang": lang, "mode": p[1]}
    if p[0] == "X" and len(p) == 4 and p[1] in ("o", "f"):
        return {"kind": "tx_start", "mid": p[3], "lang": p[2], "translate": "1" if p[1] == "f" else ""}
    if p[0] == "T" and len(p) == 3:
        return {"kind": "tx_lang", "mid": p[2], "lang": p[1]}
    if p[0] == "B" and len(p) >= 2:
        return {"kind": "back", "mid": p[1], "lang": p[2] if len(p) > 2 else None}
    return {"kind": None}

def tx_inputs(lang, translate):
    """subtitle.yml inputs for the speech-to-text job (no burn, no video upload)."""
    return {"deliver": "transcript", "translate": translate, "lang": "" if lang in ("", "auto", None) else lang}

def tx_started_text(what_translate):
    what = "متن اصلی و ترجمه فارسی" if what_translate else "متن گفتار"
    return f"⏳ دارم {what} رو آماده می‌کنم؛ بسته به طول فایل چند دقیقه تا یکی دو ساعت."
