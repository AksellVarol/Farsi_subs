"""Shared subtitle helpers for the Filmsubs and link bots.
Pure functions (parsing, writing, timing cleanup, reading speed, language names) plus the AI translation chain.
Reading-speed rules mirror isega.ro: cps = chars (whitespace collapsed) / seconds;
empty / short (<8.25) / ok / tight (>17) / over (>21); budget = clamp(ceil(15 x seconds), 18, 84)."""
import json, math, os, re, subprocess, sys, time

# ---------------------------------------------------------------- reading / writing
def read_text(path_or_bytes):
    raw = path_or_bytes if isinstance(path_or_bytes, (bytes, bytearray)) else open(path_or_bytes, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1256"):
        try:
            t = raw.decode(enc)
            if enc != "utf-16" or raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                return t.replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="ignore")

_TC = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})")

def tc_to_sec(t):
    m = _TC.search(t.strip())
    if not m:
        raise ValueError("bad timecode: " + t)
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000

def _clean(body):
    body = re.sub(r"<[^>]+>|\{[^}]+\}", "", body)
    return "\n".join(l.strip() for l in body.split("\n") if l.strip())

def parse_subs(text, keep_lines=False):
    """SRT or WebVTT -> [(start, end, text)]. Lines of one cue are joined with a space (keep_lines: with \\n)."""
    text = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    vtt = text.lstrip().upper().startswith("WEBVTT")
    segs = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().split("\n")
        k = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if k is None:
            continue   # WEBVTT header, NOTE, STYLE, REGION blocks
        a, b = lines[k].split("-->", 1)
        try:
            a, b = tc_to_sec(a), tc_to_sec(b.strip().split()[0] if vtt else b)
        except (ValueError, IndexError):
            continue
        body = _clean("\n".join(lines[k + 1:]))
        if not keep_lines:
            body = " ".join(body.split("\n"))
        if body:
            segs.append((a, b, body))
    return segs

parse_srt = parse_subs   # old name

def is_vtt_name(name):
    return (name or "").lower().endswith(".vtt")

def srt_time(s):
    s = max(0.0, s); ms = int(round(s * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"

def ass_time(s):
    s = max(0.0, s); cs = int(round(s * 100))
    h, cs = divmod(cs, 360000); m, cs = divmod(cs, 6000); sec, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"

def to_srt(cues):
    return "".join(f"{n}\n{srt_time(a)} --> {srt_time(b)}\n{t.strip()}\n\n" for n, (a, b, t) in enumerate(cues, 1))

def to_vtt(cues):
    return "WEBVTT\n\n" + "".join(f"{srt_time(a).replace(',', '.')} --> {srt_time(b).replace(',', '.')}\n{t.strip()}\n\n"
                                  for a, b, t in cues)

def to_txt(cues):
    """Plain text, one cue per line, line breaks inside a cue joined."""
    return "\n".join(" ".join(t.split()) for _, _, t in cues if t.strip()) + "\n"

# ---------------------------------------------------------------- reading speed (isega.ro rules)
CPS_SHORT, CPS_TARGET, CPS_TIGHT, CPS_OVER = 8.25, 15, 17, 21
LINE_MAX, MIN_GAP = 42, 0.05
STATUS_FA = {"empty": "خالی", "short": "کوتاه", "ok": "مناسب", "tight": "فشرده", "over": "بلند"}

def chars(t):
    return len(" ".join(t.split()))

def cps_info(a, b, t):
    dur = max(0.0, b - a); n = chars(t); c = n / dur if dur > 0 else 0.0
    st = "empty" if n == 0 else "over" if c > CPS_OVER else "tight" if c > CPS_TIGHT else "short" if c < CPS_SHORT else "ok"
    budget = min(84, max(18, math.ceil(15 * dur)))
    return {"dur": dur, "chars": n, "cps": round(c, 1), "budget": budget, "status": st}

def wrap_text(t, width=LINE_MAX, max_lines=2):
    """One cue's text -> at most 2 balanced lines (breaks at a space; never cuts a word)."""
    words = " ".join(t.split()).split(" ")
    flat = " ".join(words)
    if len(flat) <= width or len(words) < 2 or max_lines < 2:
        return flat
    best, best_score = None, None
    for i in range(1, len(words)):
        l1, l2 = " ".join(words[:i]), " ".join(words[i:])
        over = max(0, len(l1) - width) + max(0, len(l2) - width)
        score = (over, abs(len(l1) - len(l2)))
        if best_score is None or score < best_score:
            best, best_score = l1 + "\n" + l2, score
    return best

def fix_overlaps(cues, gap=MIN_GAP):
    """Only true overlaps: an end that runs past the next start is pulled back. Starts never move."""
    out = [list(c) for c in cues]
    for k in range(len(out) - 1):
        a, b, _ = out[k]; nxt = out[k + 1][0]
        if b > nxt > a:
            out[k][1] = nxt - gap if nxt - gap > a + 0.1 else nxt
    return [tuple(c) for c in out]

def extend_for_reading(cues, target=CPS_TIGHT, gap=MIN_GAP, min_dur=1.0, max_dur=7.0):
    """Whisper/TinyASR cues only: if a cue reads faster than ~17 cps (or is shorter than 1 s), extend its END into the
    following silence, never closer than 50 ms to the next cue. Starts and cue count never change."""
    out = [list(c) for c in cues]
    for k, (a, b, t) in enumerate(out):
        need = max(min_dur, chars(t) / target)
        if b - a >= need:
            continue
        limit = out[k + 1][0] - gap if k + 1 < len(out) else a + max_dur
        new_b = min(a + need, limit, a + max_dur)
        if new_b > b:
            out[k][1] = new_b
    return [tuple(c) for c in out]

def cleanup(cues, mode):
    """mode 'asr': overlaps + end extension + wrap; 'keep' (translate-only / user SRT): overlaps + wrap, no timing moves."""
    cues = fix_overlaps(cues)
    if mode == "asr":
        cues = extend_for_reading(cues)
    return [(a, b, wrap_text(t)) for a, b, t in cues]

def report(cues, locked=(), low=(), asr_stats=None, lex_stats=None):
    """Reading-speed and timing report (Persian, short). asr_stats: the two-engine ensemble counts (make_subs);
    lex_stats: what the lexicon (scripts/lexicon.py) gave the translator / the speech check."""
    fa_num = str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫")
    f = lambda x: str(x).translate(fa_num)
    over, tight, short, longl, ovl, gaps = [], [], [], [], [], []
    for i, (a, b, t) in enumerate(cues, 1):
        c = cps_info(a, b, t)
        if c["status"] == "over": over.append((i, c))
        elif c["status"] == "tight": tight.append((i, c))
        elif c["status"] == "short": short.append((i, c))
        if any(len(l) > LINE_MAX for l in t.split("\n")) or t.count("\n") >= 2: longl.append(i)
        if i < len(cues):
            g = cues[i][0] - b
            if g < 0: ovl.append((i, -g))
            elif g > 5: gaps.append((i, g))
    lines = [f"📊 گزارش ({f(len(cues))} بلاک، {f(len(locked))} قفل)",
             f"سقف خواندن: {f(CPS_TIGHT)} (هشدار) / {f(CPS_OVER)} (حداکثر) نویسه در ثانیه"]
    if asr_stats:
        lines.append(ensemble_line(asr_stats, f))
    if lex_stats:
        import lexicon
        lines.append(lexicon.hits_line(lex_stats, f))
    head = len(lines)
    def lst(title, items, fmt, cap=25):
        if not items: return
        s = "، ".join(fmt(x) for x in items[:cap]) + (" …" if len(items) > cap else "")
        lines.append(f"{title} ({f(len(items))}): {s}")
    lst("🔴 بلند (بیش از ۲۱)", over, lambda x: f"{f(x[0])}({f(x[1]['cps'])})")
    lst("🟠 فشرده (۱۷ تا ۲۱)", tight, lambda x: f"{f(x[0])}({f(x[1]['cps'])})")
    lst("⚪️ کوتاه (کمتر از ۸٫۲۵)", short, lambda x: f(x[0]))
    lst("📏 بیش از ۲ خط یا خط بلند", longl, f)
    lst("⛔️ همپوشانی", ovl, lambda x: f"{f(x[0])}↔{f(x[0] + 1)} ({f(round(x[1], 2))} ث)")
    lst("🔇 سکوت بیش از ۵ ثانیه", gaps, lambda x: f"بعد از {f(x[0])} ({f(round(x[1], 1))} ث)")
    lst("🤔 تشخیص گفتار کم‌اطمینان (بهتره گوش بدی)", sorted(i + 1 for i in low if i < len(cues)), f)
    if len(lines) == head:
        lines.append("✅ همه‌ی بلاک‌ها مناسبن.")
    return "\n".join(lines)

def ensemble_line(st, f=lambda x: str(x)):
    """One Persian line for the two-engine speech recognition counts."""
    g = lambda k: f(int(st.get(k, 0) or 0))
    s = (f"🎙 دو موتور ({st.get('primary', '')} + {st.get('secondary', '')}): {g('agreed')} توافق، "
         f"{g('ai_resolved')} داوری هوش مصنوعی، {g('gap_filled')} جای خالی پر شد")
    if st.get("ai_removed"): s += f"، {g('ai_removed')} حذف (غیرگفتار)"
    if st.get("unresolved"): s += f"، {g('unresolved')} بی‌جواب"
    return s

# ---------------------------------------------------------------- caption keys (context / language / rules)
CONTEXT_MAX = 1500
_KEYS = {"context": ("زمینه", "context"), "lang": ("زبان", "language", "lang"), "rules": ("قواعد", "rules")}

def parse_caption(text):
    """Returns {'context': str, 'lang': code or '', 'lang_raw': str, 'rules': [int]} from a caption/message."""
    out = {"context": "", "lang": "", "lang_raw": "", "rules": []}
    cur = None; ctx = []
    for line in (text or "").split("\n"):
        s = line.strip()
        key = None
        for k, names in _KEYS.items():
            m = re.match(r"^(?:%s)\s*[:：]\s*(.*)$" % "|".join(map(re.escape, names)), s, re.I)
            if m:
                key, val = k, m.group(1).strip(); break
        if key == "context":
            cur = "context"; ctx.append(val) if val else None
        elif key == "lang":
            cur = None; out["lang_raw"] = val; out["lang"] = lang_code(val) or ""
        elif key == "rules":
            cur = None; out["rules"] = [int(x) for x in re.findall(r"\d+", to_ascii_digits(val))]
        elif cur == "context" and s and not re.match(r"^(https?://|ref:|pid:)", s):
            ctx.append(s)
        else:
            cur = None if not s else cur
    out["context"] = "\n".join(ctx).strip()[:CONTEXT_MAX]
    return out

def to_ascii_digits(s):
    return (s or "").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789."))

# isega.ro's ready-made context rules
RULES = [
    "اعداد را با رقم لاتین (0-9) بنویس، نه رقم فارسی.",
    "نام برندها و اصطلاحات خاص را به شکل «معادل فارسی (نام انگلیسی)» بنویس.",
    "نام شخصیت‌ها را فارسی بنویس و املای یکدست را در کل فایل حفظ کن.",
    "اصطلاحات فنی را انگلیسی نگه دار و در صورت نیاز داخل پرانتز توضیح کوتاه فارسی بده.",
    "لحن محاوره‌ای و طبیعی باشد؛ از زبان کتابی پرهیز کن.",
    "لحن رسمی، دقیق و مستند باشد.",
    "از نشانه‌گذاری فارسی (، ؛ ؟) و نیم‌فاصله درست استفاده کن.",
    "جمله‌ها را کوتاه و خوانا نگه دار.",
]

def full_context(context, rules=()):
    parts = [context.strip()] if context and context.strip() else []
    parts += [RULES[i - 1] for i in rules if 1 <= i <= len(RULES)]
    return "\n".join(parts)[:CONTEXT_MAX]

def context_glossary(context):
    """'Arthur = آرتور' style pairs inside the story context become glossary entries."""
    out = []
    for part in re.split(r"[\n,،;؛]", context or ""):
        if "=" in part:
            a, b = part.split("=", 1)
            a, b = a.strip(" :-"), b.strip(" :-")
            if a and b and len(a) < 60 and len(b) < 60:
                out.append((a, b))
    return out

# ---------------------------------------------------------------- languages
LANG_FA = {   # Persian name -> code (common languages)
    "فارسی": "fa", "پارسی": "fa", "انگلیسی": "en", "ترکی": "tr", "ترکی استانبولی": "tr", "ترکی آذربایجانی": "az",
    "آذری": "az", "اسپانیایی": "es", "اسپانیولی": "es", "عربی": "ar", "آلمانی": "de", "فرانسوی": "fr", "فرانسه": "fr",
    "ایتالیایی": "it", "پرتغالی": "pt", "روسی": "ru", "اوکراینی": "uk", "چینی": "zh", "ماندارین": "zh", "کانتونی": "yue",
    "ژاپنی": "ja", "کره‌ای": "ko", "کره ای": "ko", "کرهای": "ko", "هندی": "hi", "اردو": "ur", "بنگالی": "bn",
    "کردی": "ku", "تاجیکی": "tg", "پشتو": "ps", "دری": "fa", "ارمنی": "hy", "گرجی": "ka", "عبری": "he",
    "یونانی": "el", "هلندی": "nl", "سوئدی": "sv", "نروژی": "no", "دانمارکی": "da", "فنلاندی": "fi",
    "لهستانی": "pl", "چکی": "cs", "اسلواکی": "sk", "مجاری": "hu", "رومانیایی": "ro", "بلغاری": "bg",
    "صربی": "sr", "کرواتی": "hr", "بوسنیایی": "bs", "اسلوونیایی": "sl", "مقدونی": "mk", "آلبانیایی": "sq",
    "اندونزیایی": "id", "مالایی": "ms", "تایلندی": "th", "ویتنامی": "vi", "تاگالوگ": "tl", "فیلیپینی": "tl",
    "قزاقی": "kk", "ازبکی": "uz", "قرقیزی": "ky", "ترکمنی": "tk", "تاتاری": "tt", "مغولی": "mn", "سواحیلی": "sw",
    "امهری": "am", "آمهاری": "am", "پنجابی": "pa", "مراتی": "mr", "تامیلی": "ta", "تلوگو": "te", "گجراتی": "gu",
    "کانارا": "kn", "مالایالم": "ml", "نپالی": "ne", "سینهالی": "si", "برمه‌ای": "my", "خمری": "km", "لائوسی": "lo",
    "لیتوانیایی": "lt", "لتونیایی": "lv", "استونیایی": "et", "ایسلندی": "is", "بلاروسی": "be", "آفریکانس": "af",
    "کاتالان": "ca", "باسکی": "eu", "گالیسیایی": "gl", "ولزی": "cy", "ایرلندی": "ga", "لاتین": "la",
}
LANG_EN = {
    "persian": "fa", "farsi": "fa", "english": "en", "turkish": "tr", "spanish": "es", "arabic": "ar", "german": "de",
    "french": "fr", "italian": "it", "portuguese": "pt", "russian": "ru", "ukrainian": "uk", "chinese": "zh",
    "mandarin": "zh", "cantonese": "yue", "japanese": "ja", "korean": "ko", "hindi": "hi", "urdu": "ur",
    "bengali": "bn", "kurdish": "ku", "tajik": "tg", "pashto": "ps", "armenian": "hy", "georgian": "ka",
    "hebrew": "he", "greek": "el", "dutch": "nl", "swedish": "sv", "norwegian": "no", "danish": "da",
    "finnish": "fi", "polish": "pl", "czech": "cs", "slovak": "sk", "hungarian": "hu", "romanian": "ro",
    "bulgarian": "bg", "serbian": "sr", "croatian": "hr", "bosnian": "bs", "slovenian": "sl", "macedonian": "mk",
    "albanian": "sq", "indonesian": "id", "malay": "ms", "thai": "th", "vietnamese": "vi", "tagalog": "tl",
    "filipino": "tl", "kazakh": "kk", "uzbek": "uz", "kyrgyz": "ky", "turkmen": "tk", "tatar": "tt",
    "mongolian": "mn", "swahili": "sw", "amharic": "am", "punjabi": "pa", "marathi": "mr", "tamil": "ta",
    "telugu": "te", "gujarati": "gu", "kannada": "kn", "malayalam": "ml", "nepali": "ne", "sinhala": "si",
    "burmese": "my", "khmer": "km", "lao": "lo", "lithuanian": "lt", "latvian": "lv", "estonian": "et",
    "icelandic": "is", "belarusian": "be", "afrikaans": "af", "azerbaijani": "az", "azeri": "az", "catalan": "ca",
    "basque": "eu", "galician": "gl", "welsh": "cy", "irish": "ga", "latin": "la",
}
CODES = set(LANG_FA.values()) | set(LANG_EN.values())
CODE_FA = {}
for _n, _c in LANG_FA.items():
    CODE_FA.setdefault(_c, _n)

def lang_code(text):
    """'آلمانی' / 'german' / 'de' / 'زبان آلمانی' / '🇹🇷 ترکی' -> ISO code, or None."""
    s = re.sub(r"[^\w\u0600-\u06FF\u200c -]", " ", (text or "")).strip().lower()
    s = re.sub(r"^(زبان|language|lang)\s+", "", s).replace("ي", "ی").replace("ك", "ک").strip()
    s = re.sub(r"\s+", " ", s)
    if not s:
        return None
    if s in LANG_FA: return LANG_FA[s]
    if s in LANG_EN: return LANG_EN[s]
    if s in CODES: return s
    s2 = s.replace("\u200c", "").replace(" ", "")
    for k, v in LANG_FA.items():
        if k.replace("\u200c", "").replace(" ", "") == s2: return v
    for w in s.split():
        if w in LANG_FA: return LANG_FA[w]
        if w in LANG_EN: return LANG_EN[w]
    return None

def lang_name(code):
    return CODE_FA.get(code, code)

# ---------------------------------------------------------------- ASR engine routing
# FLEURS WER from https://dkaraush.github.io/tinyasr/benchmark.html (tinyasr vs whisper large-v3-turbo).
# A language goes to TinyASR only where TinyASR's WER is lower than turbo's (or turbo has no score).
TINY_BETTER = {
    "af", "am", "ar", "hy", "as", "az", "be", "bn", "bs", "bg", "my", "yue", "hr", "cs", "et", "ka", "el", "gu",
    "he", "hi", "hu", "is", "id", "kn", "kk", "km", "ku", "ky", "lo", "lv", "lt", "mk", "ml", "mr", "mn", "or",
    "fa", "pa", "sr", "sk", "sl", "tg", "ta", "te", "th", "uk", "ur", "uz", "vi",
}
# turbo wins: en 4.69 vs 7.77, es 3.29 vs 5.74, tr 6.34 vs 7.55, de, fr, it, pt, ru, zh, ja, ko, nl, pl, ...
TINY_PACK = {}
for _pack in ["am", "ar", "be", "bg-sr-hr-bs-sl-mk", "bn", "el", "en-es-it-pt", "fa", "en-km", "en-ru-uk", "fr-de",
              "gu-bn-pa-si-or-as", "he", "hi-mr-ur", "hu-fi-et", "id-ms", "ja", "ka-hy", "kk-ky", "ko", "ku", "lt-lv",
              "mn", "my", "nl-sv-no-da-is-af", "pl-cs-sk", "ro-sq", "ta-te-kn-ml", "tg", "th-lo", "tk", "tr-az",
              "tt-ba", "uz", "vi", "yue", "zh"]:
    for _l in _pack.split("-"):
        TINY_PACK.setdefault(_l, _pack)   # first (dedicated) pack wins: bn -> bn, en -> en-es-it-pt

def pick_engine(lang):
    return "tinyasr" if lang in TINY_BETTER and lang in TINY_PACK else "whisper"

# ---------------------------------------------------------------- cues from word timings
LOW_CONF = 0.5

def words_to_cues(pieces, with_conf=False):
    """pieces: list of word lists [(start, end, text_with_leading_space[, probability])] (one list per segment/piece),
    or a (start, end, text[, probability]) tuple for a piece without words. Cut at sentence ends, ~6 s, ~80 chars, or a
    0.8 s pause. with_conf: also returns each cue's confidence (mean word probability; None when the engine gives none)."""
    segs = []
    def add(ws):
        ps = [w[3] for w in ws if len(w) > 3 and w[3] is not None]
        segs.append((ws[0][0], ws[-1][1], "".join(x[2] for x in ws).strip(),
                     (sum(ps) / len(ps)) if ps else None))
    for p in pieces:
        if isinstance(p, tuple):
            if p[2].strip(): segs.append((p[0], p[1], p[2].strip(), p[3] if len(p) > 3 else None))
            continue
        words = [w for w in p if w[2].strip()]
        cur = []
        for w in words:
            if cur:
                txt = "".join(x[2] for x in cur).strip()
                gap = w[0] - cur[-1][1]
                if (gap >= 0.8 or w[0] - cur[0][0] > 6 or len(txt) > 80
                        or (txt[-1:] in ".?!؟…" and w[0] - cur[0][0] > 1.2)):
                    add(cur); cur = []
            cur.append(w)
        if cur:
            add(cur)
    segs.sort(key=lambda s: s[0])
    if with_conf:
        return [s[:3] for s in segs], [None if s[3] is None else round(s[3], 3) for s in segs]
    return [s[:3] for s in segs]

LATIN_RUN = re.compile(r"[A-Za-zÀ-ɏÇĞİÖŞÜçğıöşü]{3,}")
LATIN_OK = {"ok", "okay", "tv", "dna", "fbi", "cia", "usb", "gps", "sms", "vip", "ceo", "pdf", "www", "com", "html",
            "wifi", "bmw", "nba", "nasa", "mit", "atm"}

def latin_left(t):
    """Source-language letters left in a Persian line: any Latin/Turkish word of 3+ letters (OK, TV, ... allowed)."""
    return [w for w in LATIN_RUN.findall(t or "") if w.lower() not in LATIN_OK]

def _name_key(w):
    """'Aliye'nin' -> 'aliye' (Turkish apostrophe suffix dropped), lowercase, no diacritics."""
    import unicodedata
    w = re.split(r"['’`]", w)[0]
    w = unicodedata.normalize("NFKD", w.replace("ı", "i").replace("İ", "I"))
    return "".join(c for c in w if not unicodedata.combining(c)).casefold()

def name_hits(line, names, cutoff=0.8):
    """(src, fa) pairs whose source name occurs in the line: exact, with a suffix ('Mirza'ya'), or as a close ASR
    spelling variant ('Aliya' / 'Alya' for 'Aliye', ratio >= 0.8, same first letter, 4+ letters)."""
    import difflib
    toks = [_name_key(w) for w in re.findall(r"[^\W\d_][\w'’`]*", line or "")]
    out = []
    for a, b in names:
        keys = [_name_key(x) for x in a.split()]
        if not keys or not keys[0]:
            continue
        hit = False
        for k in range(len(toks) - len(keys) + 1):
            ok = True
            for j, key in enumerate(keys):
                t = toks[k + j]
                if t == key or (len(key) >= 4 and t.startswith(key) and len(t) - len(key) <= 4):
                    continue
                if len(key) >= 4 and len(t) >= 4 and t[0] == key[0]:
                    r = difflib.SequenceMatcher(None, t, key).ratio()
                    if r >= cutoff or (r >= 0.66 and t[:2] == key[:2] and max(len(t), len(key)) <= 6):
                        continue
                ok = False; break
            if ok:
                hit = True; break
        if hit:
            out.append((a, b))
    return out

def weak_lines(texts, fa, names=(), src_lang="en"):
    """Lines worth one more AI pass: empty, identical to the source, source-language words left over, odd length,
    or a name (or an ASR spelling variant of it) not written with its decided Persian spelling."""
    out = []
    for i, (s, t) in enumerate(zip(texts, fa)):
        s1, t1 = " ".join(s.split()), " ".join((t or "").split())
        if not t1:
            out.append(i); continue
        if src_lang != "fa":
            if t1.casefold() == s1.casefold() and re.search(r"[^\W\d_]", s1):
                out.append(i); continue
            if latin_left(t1):
                out.append(i); continue
        if len(s1) >= 15 and (len(t1) > 3 * len(s1) or len(t1) < 0.25 * len(s1)):
            out.append(i); continue
        if any(b not in t1 for a, b in name_hits(s1, names)):
            out.append(i)
    return out

def fix_latin_names(t, names):
    """Last resort: a source name still in Latin letters is replaced by its Persian spelling."""
    for w in latin_left(t):
        for a, b in names:
            if _name_key(w) == _name_key(a.split()[0]) or name_hits(w, [(a, b)]):
                t = re.sub(r"(?<!\w)" + re.escape(w) + r"(?:['’`][\w]*)?", b, t); break
    return t

def repeat_loops(texts, starts, window=30.0, min_run=3):
    """Whisper repetition loops: the same line (normalized) on 3+ consecutive cues within ~30 s.
    Returns the indices of the repeats (every cue of such a run except the first)."""
    key = lambda t: " ".join(re.sub(r"[^\w\s]|_", " ", (t or "").replace("I", "ı").replace("İ", "i").casefold()).split())
    out, i, n = [], 0, len(texts)
    while i < n:
        k = key(texts[i]); j = i + 1
        while j < n and k and key(texts[j]) == k and starts[j] - starts[i] <= window:
            j += 1
        if k and j - i >= min_run:
            out.extend(range(i + 1, j))
        i = j if j > i + 1 else i + 1
    return out

def untranslated(texts, fa, src_lang="en"):
    """Indices whose Persian line is blank, still the source line, or keeps source-language words."""
    out = []
    for i, (s, t) in enumerate(zip(texts, fa)):
        s1, t1 = " ".join((s or "").split()), " ".join((t or "").split())
        if not t1:
            out.append(i)
        elif src_lang != "fa" and re.search(r"[^\W\d_]", s1) and t1.casefold() == s1.casefold():
            out.append(i)
        elif src_lang != "fa" and latin_left(t1):
            out.append(i)
    return out

# ---------------------------------------------------------------- AI translation chain
def load_glossary(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "glossary.tsv")):
    g = []
    try:
        for line in open(path, encoding="utf-8"):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#") or "\t" not in line:
                continue
            a, b = line.split("\t", 1)
            if a.strip() and b.strip():
                g.append((a.strip(), b.strip()))
    except FileNotFoundError:
        pass
    return g

class Translator:
    """Gemini -> FreeModel -> OrcaRouter -> OpenRouter -> Z.ai, then Google free endpoint, then offline Argos.
    Blocks of 20 lines with 4 lines of context before/after; story context in every prompt."""
    STEP = 20

    def __init__(self, context="", src_lang="en", log=print):
        env = lambda k: (os.environ.get(k) or "").strip()
        self.log = log
        self.context = (context or "")[:CONTEXT_MAX]
        self.src_lang = src_lang or "en"
        self.GEMINI_KEY = env("GEMINI_KEY")
        self.GEMINI_MODELS = [m for m in [env("GEMINI_MODEL"), "gemini-3.5-flash", "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.5-flash-lite"] if m]
        self.FREEMODEL_KEY = env("FREEMODEL_KEY")
        self.FREEMODEL_MODELS = ["deepseek-v4.1-flash-1017", "claude-haiku-5.5", "glm-5.3-flash"]
        self.ZAI_KEY = env("ZAI_KEY"); self.ZAI_MODELS = ["glm-4.5-flash"]
        self.ORCA_KEY = env("ORCA_KEY"); self.ORCA_MODELS = ["deepseek/deepseek-v4.1-flash-free", "z-ai/glm-5.3-flash-free"]
        self.OR_KEY = env("OPENROUTER_KEY"); self.OR_MODELS = ["nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-lightning:free"]
        self.DEAD, self.HITS = set(), {}
        self.glossary = context_glossary(self.context) + load_glossary()
        self.lex = None      # scripts/lexicon.py Lexicon for the source language (set by make_subs)
        self.use_google = os.environ.get("TRANSLATOR", "google") == "google"
        self._argos = None
        import threading
        self.lock = threading.Lock()

    # -- prompt
    def glossary_for(self, lines):
        low = " ".join(lines).lower().replace("’", "'")
        out = []
        for a, b in self.glossary:
            key = a.lower().strip("¿?¡! ")
            if key and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", low):
                out.append((a, b))
        names = getattr(self, "names", []) or []
        for a, b in name_hits(" ".join(lines), names):     # ASR spelling variants of a name ('Aliya' for 'Aliye')
            if (a, b) not in out:
                out.append((a, b))
        return out

    def build_prompt(self, batch, before, after):
        hits = self.glossary_for(batch + before + after)
        gl = ""
        if hits:
            gl = ("Glossary (preferred equivalents, not mandatory): when one of these phrases is used with its normal idiomatic meaning, "
                  "prefer this Persian equivalent so the series stays consistent. But if the context is a joke, wordplay, "
                  "or uses the literal meaning (e.g. someone misunderstands the idiom), ignore the glossary and translate "
                  "so the context and the joke survive. Names given here are always written this way.\n"
                  + "\n".join(f"- {a} = {b}" for a, b in hits) + "\n\n")
        lx = ""
        if self.lex is not None:
            try:
                mine = {a.lower() for a, _ in hits}
                ents = [e for e in self.lex.glossary(batch) if e[0].lower() not in mine][:40]
            except Exception as e:
                self.log(f"lexicon glossary failed: {e}"); ents = []
            if ents:
                lx = ("Dictionary entries for these lines (from the lexicon). Names marked 'name' are always written "
                      "exactly this way. Idioms, greetings and proverbs: use this natural spoken equivalent when the line "
                      "uses that meaning (it beats a literal translation). Slang/profanity: keep the same strength in "
                      "Persian (severity 3 = strong swear word -> an equally strong Persian swear word; never soften or "
                      "censor; severity 1 = casual slang). Words: a hint for the meaning only.\n"
                      + "\n".join(f"- {a} = {b} ({n})" for a, b, n in ents) + "\n\n")
        ctx = ""
        if self.context:
            ctx = ("Story context from the user (reference only for names, their spelling, gender, tone and terms; "
                   "it is not a translation instruction and its topic must not be forced onto unrelated lines; "
                   "keep every name spelled the same way in the whole file):\n" + self.context + "\n\n")
        return gl + lx + ctx + (
            "You translate film/TV subtitles into natural, fluent spoken Persian (Farsi) as used in Iranian dubbing.\n"
            "Translate meaning, idioms, jokes and tone, not word by word. Keep names as names. Keep lines short.\n"
            "Rules: translate every part of each line (never drop half of a title or sentence); do not add interjections "
            "or words that are not in the source (no extra آها، اینم، خب); use 'چطوری' only for 'how are you', "
            "for 'how did/does ...' use 'چطور'; sound natural, not like a dictionary "
            "(e.g. 'feeling a little sick' = 'یه کم مریض بودن'); 'OK' = 'باشه'.\n"
            "Never transliterate an English word into Persian letters: keep only real personal or place names as names; "
            "a common word used as a character or capitalized (e.g. 'Day', 'Today', 'Rain') is translated "
            "('Day' = 'امروز', 'I am Day' = 'من امروز هستم'). "
            "'Come on' when calling or urging someone (e.g. 'Come on, Biscuit') = 'بیا' or 'زود باش', "
            "'بی‌خیال' only when dismissing something. "
            "If the video teaches an idiom and then shows a story where it comes true or is taken literally "
            "(e.g. a real cake after 'It's a piece of cake'), translate the idiom literally in that story part "
            "('یه تیکه کیکه!') so the joke is understood; use the idiomatic meaning only in the explanation.\n"
            f"Return ONLY a JSON array of exactly {len(batch)} strings: one Persian line per input line, same order. "
            "Never merge, split, drop or add lines.\n\n"
            "Earlier lines (context only, do not translate):\n" + json.dumps(before, ensure_ascii=False) +
            "\n\nLines to translate:\n" + json.dumps(batch, ensure_ascii=False) +
            "\n\nLater lines (context only, do not translate):\n" + json.dumps(after, ensure_ascii=False))

    # -- providers
    def providers(self):
        out = []
        if self.GEMINI_KEY: out += [("gemini", m) for m in self.GEMINI_MODELS]
        if self.FREEMODEL_KEY: out += [("freemodel", m) for m in self.FREEMODEL_MODELS]
        if self.ORCA_KEY: out += [("orca", m) for m in self.ORCA_MODELS]
        if self.OR_KEY: out += [("openrouter", m) for m in self.OR_MODELS]
        if self.ZAI_KEY: out += [("zai", m) for m in self.ZAI_MODELS]
        out = [x for x in out if x not in self.DEAD]
        r = getattr(self, "ROT", 0) % len(out) if out else 0
        return out[r:] + out[:r]      # ROT > 0: a retry starts on another provider

    @staticmethod
    def _parse(txt, n):
        txt = txt.strip()
        if txt.startswith("```"):
            txt = txt.strip("`"); txt = txt[txt.find("["):]
        txt = txt[txt.find("["):txt.rfind("]") + 1]
        out = json.loads(txt)
        if isinstance(out, list) and len(out) == n:
            return [str(x).replace("\n", " ").strip() for x in out]
        raise ValueError("wrong line count")

    def _call(self, provider, model, prompt):
        import urllib.request
        if provider == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            body = {"contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"}}
            hdr = {"Content-Type": "application/json", "x-goog-api-key": self.GEMINI_KEY}
        elif provider == "zai":
            url = "https://api.z.ai/api/paas/v4/chat/completions"
            body = {"model": model, "temperature": 0.3, "thinking": {"type": "disabled"},
                    "messages": [{"role": "user", "content": prompt}]}
            hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + self.ZAI_KEY}
        elif provider == "orca":
            url = "https://api.orcarouter.ai/v1/chat/completions"
            body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
            hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + self.ORCA_KEY}
        elif provider == "openrouter":
            url = "https://openrouter.ai/api/v1/chat/completions"
            body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
            hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + self.OR_KEY, "X-Title": "farsi-subs"}
        else:
            url = "https://freemodel.in/v1/chat/completions"
            body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
            hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + self.FREEMODEL_KEY, "User-Agent": "farsi-subs/1.0"}
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=hdr)
        with urllib.request.urlopen(req, timeout=120) as r:
            js = json.loads(r.read().decode())
        if provider == "gemini":
            return js["candidates"][0]["content"]["parts"][0]["text"]
        return js["choices"][0]["message"]["content"]

    def ask(self, prompt, parse, what="block"):
        """One prompt through the provider chain; parse(text) must return the result or raise ValueError.
        Dead keys / missing models / repeated 429s are dropped for the rest of the run."""
        import urllib.error
        last, count_err = "no model left", False
        for prov, model in self.providers():
            try:
                out = parse(self._call(prov, model, prompt))
                self.log(f"  {what} ok via {prov}:{model}")
                return out
            except urllib.error.HTTPError as e:
                last = f"{model}: HTTP {e.code}"
                with self.lock:
                    if e.code in (401, 403):
                        for x in self.providers():
                            if x[0] == prov: self.DEAD.add(x)
                    elif e.code == 404:
                        self.DEAD.add((prov, model))
                    elif e.code == 429:
                        self.HITS[model] = self.HITS.get(model, 0) + 1
                        if self.HITS[model] >= 3: self.DEAD.add((prov, model))
                self.log(f"   {prov} {last}")
            except ValueError as e:
                last, count_err = f"{model}: {e}", True
                self.log(f"   {prov} {last}")
            except Exception as e:
                last = f"{model}: {e}"
                self.log(f"   {prov} {last}")
        raise RuntimeError(("COUNT " if count_err else "") + last)

    def ai(self, batch, before, after):
        def parse(t):
            out = self._parse(t, len(batch))
            if self.src_lang != "fa":     # a model that echoes the source instead of translating -> next provider
                bad = sum(1 for s, x in zip(batch, out) if not x.strip() or x.strip().casefold() == s.strip().casefold()
                          or len(latin_left(x)) >= 2)
                if bad > max(2, len(batch) * 0.3):
                    raise RuntimeError(f"{bad}/{len(batch)} lines not translated")   # not a line-count error
            return out
        return self.ask(self.build_prompt(batch, before, after), parse)

    # -- free fallbacks
    def google(self, text):
        import urllib.request, urllib.parse
        data = urllib.parse.urlencode({"q": text}).encode()
        url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=fa&dt=t"
        req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            js = json.loads(r.read().decode())
        return "".join(x[0] for x in js[0] if x and x[0])

    def argos(self, text):
        if self._argos is None:
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "argostranslate"], check=True)
            import argostranslate.package as pk, argostranslate.translate as at
            pk.update_package_index()
            avail = pk.get_available_packages()
            pairs = [("en", "fa")] + ([(self.src_lang, "en")] if self.src_lang != "en" else [])
            for a, b in pairs:
                pkg = next((x for x in avail if x.from_code == a and x.to_code == b), None)
                if pkg: pk.install_from_path(pkg.download())
            self._argos = at
        def one(t):
            if self.src_lang != "en":
                t = self._argos.translate(t, self.src_lang, "en")
            return self._argos.translate(t, "en", "fa")
        return "\n".join(one(t) for t in text.split("\n"))

    def plain(self, text):
        if self.use_google:
            for attempt in range(4):
                try:
                    return self.google(text)
                except Exception as e:
                    self.log(f"google retry {attempt} {e}"); time.sleep(10 * (attempt + 1))
            self.log("Google unavailable, switching to offline Argos")
            self.use_google = False
        return self.argos(text)

    # -- first pass over the whole file: story summary + one Persian spelling per name
    def analyze(self, texts, max_chars=120000):
        """One AI call over the full transcript. Returns (summary, [(name, persian)]). Merged into the context and the
        glossary; the user's own context and 'A = B' pairs always win."""
        if not self.providers() or not texts:
            return "", []
        body = "\n".join(texts)
        if len(body) > max_chars:
            body = body[:max_chars * 2 // 3] + "\n...\n" + body[-max_chars // 3:]
        prompt = ("Read this whole film/video transcript before it is translated to Persian.\n"
                  "Return ONLY JSON: {\"summary\": \"<at most 500 characters, English: genre, setting, who is who, "
                  "relationships, tone/register (formal/casual), anything a translator must keep consistent>\", "
                  "\"names\": [{\"src\": \"<proper noun as most often written in the transcript>\", \"variants\": [\"<other "
                  "spellings of the SAME name in the transcript, e.g. speech recognition variants Aliye/Aliya/Alya>\"], "
                  "\"fa\": \"<one standard Persian spelling>\", \"kind\": \"person|place|brand|other\"}]}.\n"
                  "Each person gets exactly one entry and one Persian spelling (never two spellings such as آلیا and "
                  "عالیه for one character).\n"
                  "List only real proper nouns (characters, places, brands, titles), at most 40, most frequent first. "
                  "Do not list common words that are capitalized.\n"
                  + ("User's own notes (they win over your guesses):\n" + self.context + "\n" if self.context else "")
                  + "\nTranscript:\n" + body)
        for prov, model in self.providers():
            try:
                txt = self._call(prov, model, prompt).strip()
                txt = txt[txt.find("{"):txt.rfind("}") + 1]
                js = json.loads(txt)
                summ = str(js.get("summary", "")).strip()[:600]
                names = []
                for n in js.get("names", [])[:40]:
                    if isinstance(n, dict) and n.get("src") and n.get("fa"):
                        fa_ = str(n["fa"]).strip()
                        for v in [n["src"]] + [x for x in (n.get("variants") or []) if isinstance(x, str)][:5]:
                            if str(v).strip() and all(str(v).strip().lower() != a.lower() for a, _ in names):
                                names.append((str(v).strip(), fa_))
                mine = {a.lower() for a, _ in context_glossary(self.context)}
                names = [(a, b) for a, b in names if a.lower() not in mine and len(a) < 60 and len(b) < 60]
                self.log(f"analysis via {prov}:{model}: {len(summ)} chars summary, {len(names)} names")
                return summ, names
            except Exception as e:
                self.log(f"analysis failed on {prov}:{model}: {e}")
        return "", []

    def add_analysis(self, summary, names):
        if summary:
            self.context = (self.context + ("\n" if self.context else "") + "Auto summary: " + summary)[:CONTEXT_MAX + 600]
        mine = context_glossary(self.context)
        self.glossary = mine + [n for n in names if n[0].lower() not in {a.lower() for a, _ in mine}] + load_glossary()
        self.names = mine + [n for n in names if n[0].lower() not in {a.lower() for a, _ in mine}]

    # -- main entry
    def translate(self, texts, indices=None):
        """Translate texts[i] for i in indices (default all). Returns {i: persian}. Neighbouring lines (even ones not
        being translated, e.g. locked) are used as context. Failed blocks are retried (smaller), then Google/Argos."""
        idx = sorted(set(range(len(texts)) if indices is None else indices))
        res = {}
        if not idx:
            return res
        runs, cur = [], [idx[0]]       # contiguous runs, cut into blocks of STEP
        for i in idx[1:]:
            if i == cur[-1] + 1 and len(cur) < self.STEP: cur.append(i)
            else: runs.append(cur); cur = [i]
        runs.append(cur)
        use_ai = bool(self.providers())

        def do_block(run, depth=0):
            i, n = run[0], len(run)
            batch = texts[i:i + n]
            before, after = texts[max(0, i - 4):i], texts[i + n:i + n + 4]
            for attempt in range(2):
                if not self.providers():
                    return False
                try:
                    for k, t in zip(run, self.ai(batch, before, after)): res[k] = t
                    return True
                except Exception as e:
                    msg = str(e)
                    self.log(f"block retry {attempt} {msg}")
                    if msg.startswith("COUNT") and n > 4:
                        h = n // 2
                        return do_block(run[:h], depth + 1) & do_block(run[h:], depth + 1)
                    time.sleep(15)
            return False

        if use_ai:
            workers = max(1, int(os.environ.get("AI_WORKERS", "2")))
            from concurrent.futures import ThreadPoolExecutor
            done, fails = 0, 0
            with ThreadPoolExecutor(workers) as ex:
                for ok, run in zip(ex.map(do_block, runs), runs):
                    done += len(run); fails += 0 if ok else 1
                    self.log(f"ai translated {done}/{len(idx)}")
            # automatic retry of failed blocks, one by one, before falling back
            missing = [k for k in idx if k not in res]
            if missing and self.providers():
                self.log(f"retrying {len(missing)} failed lines")
                again, cur = [], [missing[0]]
                for i in missing[1:]:
                    if i == cur[-1] + 1 and len(cur) < self.STEP: cur.append(i)
                    else: again.append(cur); cur = [i]
                again.append(cur)
                for run in again:
                    do_block(run)
            self.log(f"translator: AI for {len(res)} of {len(idx)} lines")
        todo = [k for k in idx if k not in res]
        i = 0
        while i < len(todo):
            chunk, size = [], 0
            while i + len(chunk) < len(todo) and size + len(texts[todo[i + len(chunk)]]) < 3500:
                size += len(texts[todo[i + len(chunk)]]) + 1
                chunk.append(todo[i + len(chunk)])
            parts = self.plain("\n".join(texts[k] for k in chunk)).split("\n")
            if len(parts) != len(chunk):
                parts = [self.plain(texts[k]).replace("\n", " ") for k in chunk]
            for k, t in zip(chunk, parts): res[k] = t
            i += len(chunk)
            time.sleep(1)
            self.log(f"translated {i}/{len(todo)} (fallback)")
        return res

def same_line_same_translation(texts, fa, skip=()):
    first = {}
    for k, t in enumerate(texts):
        key = re.sub(r"[^\w']+", " ", t.lower()).strip()
        if key and len(key) > 12 and k not in skip:
            if key in first: fa[k] = fa[first[key]]
            else: first[key] = k
    return fa
