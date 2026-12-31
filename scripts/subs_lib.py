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

READ_GAP = 0.08        # an extended end stays at least 80 ms before the next cue

def extend_for_reading(cues, target=CPS_TARGET, gap=READ_GAP, min_dur=1.2, max_dur=7.0):
    """Whisper/TinyASR cues only: if a cue reads faster than ~15 cps (or is shorter than 1.2 s), extend its END into the
    following silence, never closer than 80 ms to the next cue (and never past an overlap). Starts and cue count never
    change; nothing is ever cut from the text."""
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

# Persian clause boundaries: after these marks, or before these conjunctions
_SPLIT_PUNCT = ".!?؟…،,;؛:"
_SPLIT_CONJ = {"و", "ولی", "اما", "که", "چون", "تا", "اگه", "اگر", "بعد", "پس", "یا", "وقتی", "چونکه", "ولے", "مگه"}

def split_point(text, clause_only=False):
    """Word index where a cue's text is best cut in two (clause boundary nearest the middle), or None.
    Returns k: words[:k] / words[k:]. clause_only: only after punctuation or before a conjunction."""
    words = " ".join(text.split()).split(" ")
    if len(words) < 2:
        return None
    total = len(" ".join(words))
    best = None
    for k in range(1, len(words)):
        left = len(" ".join(words[:k]))
        if left < 6 or total - left < 6:
            continue
        bal = abs(left - (total - left)) / total          # 0 = perfect middle
        if words[k - 1][-1:] in _SPLIT_PUNCT:
            score = bal               # sentence/clause end: best
        elif words[k].strip("«»\"'") in _SPLIT_CONJ:
            score = bal + 0.45        # before a conjunction
        elif clause_only:
            continue
        else:
            score = bal + 0.8         # plain space: last resort
        if best is None or score < best[0]:
            best = (score, k)
    return best[1] if best else None

def _word_gap_time(a, b, t_prop, words, window):
    """The middle of the source-word pause nearest t_prop inside (a, b), within +-window; None without words."""
    if not words:
        return None
    ws = [w for w in words if w[0] >= a - 0.05 and w[1] <= b + 0.05]
    best = None
    for w1, w2 in zip(ws, ws[1:]):
        m = (w1[1] + w2[0]) / 2
        if abs(m - t_prop) <= window and a + 0.5 <= m <= b - 0.5:
            d = abs(m - t_prop) - 1.5 * min(0.4, max(0.0, w2[0] - w1[1]))     # a real pause is preferred
            if best is None or d < best[0]:
                best = (d, m)
    return best[1] if best else None

def split_cue(a, b, t, words=None, min_piece=0.8, clause_only=False):
    """One cue -> two at a clause boundary; time split proportional to characters, snapped to a pause between the
    source words when word timestamps are known. Returns [(a, m, t1), (m, b, t2)] or [(a, b, t)] when it cannot split
    (no boundary, or a piece would get less than 0.8 s). Never drops a word."""
    k = split_point(t, clause_only)
    if k is None or b - a < 2 * min_piece:
        return [(a, b, t)]
    words_ = " ".join(t.split()).split(" ")
    t1, t2 = " ".join(words_[:k]), " ".join(words_[k:])
    m = a + (b - a) * chars(t1) / max(1, chars(t1) + chars(t2))
    snap = _word_gap_time(a, b, m, words, window=(b - a) * 0.2)
    if snap is not None:
        m = snap
    if m - a < min_piece or b - m < min_piece:
        return [(a, b, t)]
    return [(a, m, t1), (m, b, t2)]

def lead_in(cues, target=CPS_TIGHT, gap=READ_GAP, max_lead=0.3):
    """A cue still faster than 17 cps after the end extension may start up to 0.3 s earlier, into the silence before
    it (>= 80 ms after the previous cue). Standard subtitle lead-in; the text never changes."""
    out = [list(c) for c in cues]
    for k, (a, b, t) in enumerate(out):
        if b - a <= 0 or chars(t) / (b - a) <= target:
            continue
        need = chars(t) / target - (b - a)
        floor = out[k - 1][1] + gap if k else 0.0
        new_a = max(a - min(need, max_lead), floor)
        if new_a < a:
            out[k][0] = new_a
    return [tuple(c) for c in out]

def fit_reading(cues, words=None, mode="asr", stats=None):
    """Reading-speed policy (never deletes content):
      1) ASR cues: extend the end into the following gap (>= 80 ms before the next cue, no overlap); a cue still over
         17 cps may also start up to 0.3 s earlier into the silence before it;
      2) a cue still over 17 cps with a long text, or too long for two lines, is split in two at a clause boundary
         (time by characters / word timestamps);
      3) whatever is still fast stays fast and is counted (shown in «گزارش»).
    'keep' mode (the user's / embedded subtitles) keeps timecodes and line count exactly: nothing moves, only counted.
    Returns (cues, origin) where origin[j] = index of the input cue that output cue j came from."""
    st = stats if stats is not None else {}
    if mode != "asr":
        st["fast_kept"] = sum(1 for a, b, t in cues if cps_info(a, b, t)["cps"] > CPS_OVER)
        return list(cues), list(range(len(cues)))
    before = [(a, b) for a, b, _ in cues]
    cues = extend_for_reading(cues)
    cues = lead_in(cues)
    st["extended"] = sum(1 for (a, b, _), (a0, b0) in zip(cues, before) if b > b0 + 1e-6 or a < a0 - 1e-6)
    out, origin, nsplit = [], [], 0
    for i, (a, b, t) in enumerate(cues):
        parts = [(a, b, t)]
        for _ in range(2):          # at most 4 pieces
            nxt = []
            for (x, y, u) in parts:
                c = cps_info(x, y, u)
                if c["chars"] > 2 * LINE_MAX:             # cannot fit two lines: split, any boundary
                    nxt += split_cue(x, y, u, words)
                elif c["cps"] > CPS_TIGHT and c["chars"] > LINE_MAX:   # fast and long: split only at a clause
                    nxt += split_cue(x, y, u, words, clause_only=True)
                else:
                    nxt.append((x, y, u))
            if len(nxt) == len(parts):
                break
            parts = nxt
        nsplit += len(parts) - 1
        out += parts; origin += [i] * len(parts)
    st["split"] = nsplit
    st["fast_kept"] = sum(1 for a, b, t in out if cps_info(a, b, t)["cps"] > CPS_OVER)
    return out, origin

def cleanup(cues, mode, words=None, info=None):
    """mode 'asr': overlaps + reading-speed fit (extend, split, never cut) + wrap; 'keep' (translate-only / user SRT):
    overlaps + wrap, no timing moves. info (dict): gets 'origin' (output cue -> input cue) and 'stats'."""
    cues = fix_overlaps(cues)
    st = {}
    cues, origin = fit_reading(cues, words, mode, st)
    if info is not None:
        info["origin"], info["stats"] = origin, st
    return [(a, b, wrap_text(t)) for a, b, t in cues]

def report(cues, locked=(), low=(), asr_stats=None, lex_stats=None, sub_stats=None):
    """Reading-speed and timing report (Persian, short). asr_stats: the two-engine ensemble counts (make_subs);
    lex_stats: what the lexicon (scripts/lexicon.py) gave the translator / the speech check;
    sub_stats: reading-speed fit (extended / split / fast kept) and the completeness check counts."""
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
    if sub_stats:
        lines += fit_lines(sub_stats, f)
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

def fit_lines(st, f=lambda x: str(x)):
    """Persian lines for the reading-speed fit and the completeness check (nothing is ever cut to fit)."""
    g = lambda k: f(int(st.get(k, 0) or 0))
    out = []
    if any(k in st for k in ("extended", "split", "fast_kept")):
        s = f"⏱ سرعت خواندن (هیچ متنی حذف نشد): {g('extended')} بلاک زمان بیشتر گرفت، {g('split')} بلاک دو تکه شد"
        if st.get("fast_kept"):
            s += f"، {g('fast_kept')} بلاک تند ماند (بیش از ۲۱ نویسه در ثانیه)"
        out.append(s)
    if "comp_flagged" in st:
        s = f"🧩 کامل بودن ترجمه: {g('comp_flagged')} خط مشکوک به جاافتادگی بررسی شد، {g('comp_fixed')} خط کامل‌تر ترجمه شد"
        if st.get("names_fixed"):
            s += f"، {g('names_fixed')} نام که با کلمه‌ی معمولی اشتباه شده بود درست شد"
        if st.get("comp_left"):
            s += f"، {g('comp_left')} خط هنوز کوتاه‌تر از اصل (بهتره نگاه کنی)"
        out.append(s)
    return out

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
    "جمله‌ها را روان و خوانا بنویس، ولی هیچ بخشی از معنا را حذف نکن.",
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

_PUNCT_RE = re.compile(r"[\W_]+", re.U)
COMP_CHAR_RATIO, COMP_WORD_RATIO = 0.62, 0.6    # calibrated on the Esref Tek S01E03 audit (Turkish): 1.4% of full
                                                 # translations fall under 0.62, 2/3 of real omissions do

def _clauses(t):
    return [x for x in re.split(r"[.!?؟…,،;؛]+", t or "") if len(x.split()) >= 1 and re.search(r"\w", x)]

def incomplete_lines(texts, fa, src_lang="en", skip=()):
    """Indices whose Persian line is suspiciously short against the source (a clause probably dropped):
    source >= 4 words and (characters ratio < 0.62, or word ratio < 0.6, or a multi-clause source rendered as one
    short clause)."""
    if src_lang == "fa":
        return []
    out = []
    for i, (s, t) in enumerate(zip(texts, fa)):
        if i in skip:
            continue
        s1, t1 = " ".join((s or "").split()), " ".join((t or "").split())
        sw = len(s1.split())
        if sw < 4 or not t1:
            continue
        sc, tc = len(_PUNCT_RE.sub("", s1)), len(_PUNCT_RE.sub("", t1))
        cr, wr = tc / max(1, sc), len(t1.split()) / sw
        multi = len(_clauses(s1)) >= 2 and len(_clauses(t1)) < 2 and cr < 0.8
        if cr < COMP_CHAR_RATIO or wr < COMP_WORD_RATIO or multi:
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

# Keyless models that passed the Persian quality gate (tools/provider_qa.py, 2026-12-31, against Gemini 3.5 Flash):
# model -> (tier, purposes). tier 1 = right after the strong keyed models, 2 = near the end.
# Passed: Kilo intellect-4 (meanings right, natural, several senses; a bit below Gemini). Failed: Kilo Nemotron 3.5
# Super VL / Lightning / Solar Mini (wrong senses for bail/salty/ghosted, broken words). OVH keyless answers one request per
# model per IP and then 429s with a ~12 h Retry-After, so none is listed (unusable for the fill whatever the quality).
KILO_PASSED = {"prime-intellect/intellect-4:free": (2, ("lexicon", "film"))}
# OpenRouter :free models added 2026-12-31 (Ali): extra capacity after the main chain, not primary (~50 free requests per
# day per account, shared by every :free model). A model joins only after the hard-word gate (tools/provider_qa.py):
# move it from OR_FREE_PENDING to OR_FREE_PASSED when its Persian is right; a model with wrong meanings is removed.
OR_FREE_PENDING = ["z-ai/glm-5.3:free", "google/gemma-4-31b-it:free", "google/gemma-4-26b-a4b-it:free"]
OR_FREE_PASSED = []
OVH_PASSED = {}
# LLM7 (api.llm7.io, OpenAI-compatible; keyless, or LLM7_KEY when set). Only its non-usage-based models may ever be used:
# gemma4:31b, mistral-Nemo-Instruct-2407 (turbo tier; gpt-oss:20b stays off with all gpt-oss). minimax-m3 / kimi-k2.7-code
# answer "pro_access_required" (funded account only) and everything else there is paid: never listed. The keyless free
# allowance is a token budget per IP; when it is used up the answer is 429 quota_exceeded with retry_after (hours).
# A model joins after the hard-word gate (tools/provider_qa.py): model -> (tier, purposes), like KILO_PASSED.
LLM7_FREE = ("gemma4:31b", "mistral-Nemo-Instruct-2407")
LLM7_PASSED = {}
# Pollinations (gen.pollinations.ai, OpenAI-compatible; repo secret POLLINATIONS_KEY, missing = off). Billed in "pollen"
# from a free daily grant; an empty balance answers 402 (whole provider dropped for the run). Only non-paid_only models,
# never gpt-oss, gpt-6.x, grok or community/*. Many are reasoning models: reasoning_effort per model (None = omit the
# field; Mistral Large 4 rejects "none", GLM-5.3 still reasons on "none" but not on "low").
# POLLINATIONS_PENDING = candidates for the hard-word gate (tools/provider_qa.py); POLLINATIONS_PASSED = enabled, in
# order cheapest per token first (pollen per M tokens in/out), placed after Gemini / Cloudflare gemma-4-26b.
POLLINATIONS_EFFORT = {"tencent/hy4.1-flash": "none", "z-ai/glm-5.3-flash": "low",
                       "deepseek/deepseek-v4.1-flash-1017": "none", "minimax/minimax-m3": "none",
                       "meta/llama-3.3-70b-instruct": None, "mistralai/mistral-large-4": "low",
                       "moonshotai/kimi-k2.6": "none", "z-ai/glm-5.3": "low"}
POLLINATIONS_PENDING = list(POLLINATIONS_EFFORT)     # cheapest first: 0.07/0.28, 0.11/0.38, 0.23/0.9, 0.3/1.2, 0.53/0.53, 0.53/1.58, 0.71/3, 1.05/3.3
# Gate 2026-12-31 (17 hard items vs Gemini 3.5 Flash / CF gemma-4-26b, reasoning as in POLLINATIONS_EFFORT): passed GLM-5.3
# (all senses right: باردار, اجرای حکم, شلیک کنیم / فشار بدیم, دمت گرم, شرمنده, زدم بیرون, گاییدن). Failed: Hy4.1 Flash (salty =
# توخالی, vale = ارزونه), GLM-5.3 Flash (tío = آخونده), DeepSeek V4.1 Flash (vale = قبضه, ghosted = کات کرد / نامرئی شد),
# MiniMax M3 (infaz = نفوذ, sıkalım = شل کنیم), Llama 3.3 70B (salty = خسته, vale = گواهینامه), Mistral Large 4 (empty
# answers, ghosted = "ghost کرد"), Kimi K2.6 (salty = ترشیده, ghosted = بلوک کردن / رفت تو کما without reasoning; with reasoning
# high tr/es right but salty = ترشیده again, ghosted = سایلنت کرد, and ~7k reasoning tokens per batch; "low" looped to 8192).
POLLINATIONS_PASSED = ["z-ai/glm-5.3"]
# BazaarLink (api.bazaarlink.ai, OpenAI-compatible; repo secret BAZAARLINK_KEY, missing = off). Free ":free" models only
# (the same ids without ":free" are paid), header X-Free-Fallback: false so a request never falls back to a paid model.
# Free limits are small (10 RPM, 2 concurrent, 60 weighted units/day shared by all free models): extra capacity and second
# opinions late in the order. Nemotron 3.5 Lightning is not a candidate (failed the gate on Kilo, same weights).
BAZAARLINK_PENDING = ["qwen/qwen3.7-flash:free", "deepseek/deepseek-flash-free:free", "reflection/beam-contributor:free",
                      "stealth/glyph-cluster:free"]
# Gate 2026-12-31 (CI runs 52986713985, 52987566427): passed Glyph Cluster (all senses right: شلیک کنیم / فشار بدیم, دمت گرم,
# جیم شد / پیچوند, شاکی, غیبش زد, باشه / کوپن / می‌ارزه) and Beam Contributor (dast marizad, در رفتن / پیچوندن, تلخ / بدخلاق,
# غیب زدن; reasoning model, slower; under its contributor terms Reflection may use prompts/outputs for training).
# Failed: Qwen3.7 Flash (salty = نمک‌پاشی شده, ghosted = گوست شد), DeepSeek Flash Free (vale = قبض, ghosted = کات کردن, ulan = هی / ای بابا).
BAZAARLINK_PASSED = ["stealth/glyph-cluster:free", "reflection/beam-contributor:free"]
# Vaaya (vaaya.ai/api/llm/v1, OpenAI-compatible; repo secret VAAYA_KEY, missing = off). Free: 200k tokens/day + 30 RPM per
# account, reset at midnight IST (22:00 Tehran). Only these two :free models (gpt-oss stays off with all gpt-oss).
# A model joins after the hard-word gate: VAAYA_PASSED model -> place ('high' = right after Gemini, 'gemma' = right after
# Cloudflare gemma-4-26b; the same weights count as one opinion in the lexicon retry).
VAAYA_FREE = ("deepseek/deepseek-v4.1-flash:free", "google/gemma-4-26b-a4b-it:free")
VAAYA_PASSED = {}     # gate not run yet: both free models answered 502 "Free model host unreachable" on 2026-12-31 (2 CI runs)
# dl.new (api.dl.new/v1, OpenAI-compatible; repo secret DLNEW_KEY, missing = off). Free plan: 10M tokens/week per account,
# reset Monday 00:00 UTC (03:30 Tehran); its key serves only DeepSeek V4.1 Flash 1214 for us (the December checkpoint;
# the 1017 checkpoint failed the gate elsewhere). 402 / 429 quota answers drop it for the run. Placed right after
# Pollinations GLM-5.3. In the lexicon retry every DeepSeek V4.1 Flash checkpoint counts as one opinion (family()).
DLNEW_FREE = ("deepseek/deepseek-v4.1-flash-1214",)
DLNEW_EFFORT = {"deepseek/deepseek-v4.1-flash-1214": None}     # None = omit the field: its default reasoning
# Gate 2026-12-31 (17 hard items; reference Gemini 3.5 Flash / CF gemma-4-26b / Pollinations GLM-5.3): passed with its default
# reasoning (باردار, اجرای حکم, فشار بدیم / بزنیم, دمت گرم, ببخشید, زد به چاک / در رفت, دلخورده / شاکی, غیبش زد, باشه / کوپن /
# می‌ارزه, داداش / رفیق, گاییدن). With reasoning_effort "none" it failed like the other DeepSeek Flash builds (vale = قبض,
# ghosted = کات کردن first), so the field is left out. Cost ~0.5-1k reasoning tokens per batch, well inside 10M/week.
DLNEW_PASSED = ["deepseek/deepseek-v4.1-flash-1214"]
# EdgeOne / Tencent Makers Models (ai-gateway.edgeone.link/v1, OpenAI-compatible; repo secret EDGEONE_KEY, missing = off).
# Budget is tiny: 500,000 tokens/month for the account, rolling monthly. So it is ONLY an extra opinion in the lexicon
# retry (--retry-skips, Translator.retry_opinions), never in the normal fill or a film, only for small batches
# (EDGEONE_MAX_ITEMS: in practice the third-opinion sub-batches), at most EDGEONE_RUN_TOKENS per run, and any
# 402 / quota answer drops it for the run. Only DeepSeek V4 Pro with reasoning_effort "low": without it the model
# reasons past 6000 tokens and returns empty content. Its own family (V4 Pro is not V4.1 Flash); an ordinary opinion,
# not strong. Ali's manual test 2026-12-31 (reasoning low): hamile حامله/باردار, infaz اعدام/اجرای حکم, sıkalım بچلانیم/
# فشار بدیم, helal olsun ماشالا/آفرین/حلالت باشه, kusura bakma شرمنده/ببخشید, kardeşim داداش/برادرم, nün = ? (abstained),
# bail جیم شدن/زدن به چاک, salty تلخ/شاکی, ghosted غیب شدن/بی‌خبر گذاشتن, tío داداش/رفیق, vale باشه/خب/قبول, coger
# گرفتن/سکس کردن. minimax-m3 failed (hamile = باره) and hy4 is untested: both left out.
# Gate (tools/provider_qa.py items, 2026-12-31, reasoning low, ~6.8k tokens for all 17): passed - حامله, اعدام, بچلونیم / بزنیم,
# سوزوندن, داداشم, داداش / آقا, آهای / هوی, آفرین, ببخشید, زدن به چاک / جیم شدن, شاکی / دلخور, غیب شدن, باشه / کوپن / می‌ارزه,
# داداش / رفیق, گاییدن. About 1-2k tokens per small batch.
EDGEONE_MODELS = ("@makers/deepseek-v4-pro",)
EDGEONE_EFFORT = {"@makers/deepseek-v4-pro": "low"}
EDGEONE_MAX_ITEMS = 12          # larger retry batches never go to EdgeOne
EDGEONE_RUN_TOKENS = 40000      # per run (all languages together); the month has 500k shared by everything on the key
RUN_TOKENS = {}                 # provider -> tokens used by every Translator in this process (EdgeOne's run budget)


class Translator:
    """AI chain in quality order (see candidates()), then Google free endpoint, then offline Argos.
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
        # free providers added 2026-12-31 (each on only when its secret exists; Kilo/OVH are keyless)
        self.GROQ_KEY = env("GROQ_KEY")                                   # 100 req/day + 200k tok/day per model
        self.CF_ACCOUNT = env("CF_ACCOUNT_ID")
        self.CF_KEY = env("CF_AI_TOKEN") if self.CF_ACCOUNT else ""       # 10k neurons/day
        self.SAMBANOVA_KEY = env("SAMBANOVA_KEY")                         # 20 req/day per model
        self.COHERE_KEY = env("COHERE_KEY")                               # 1000 req/month: always last
        self.GROQ_MODELS = ["qwen/qwen3.8-27b"]
        # Cloudflare free plan: DeepSeek V4.1 Flash and GLM-5.3 need a paid plan, so not listed. Neuron cost per M
        # output tokens: gemma-4-26b 27k, llama-3.3-70b 205k, qwen3.8-27b 291k (10k neurons/day for the account)
        # Quality gate 2026-12-31: gemma-4-26b passed (close to Gemini, and cheapest), qwen3.8-27b passed (slow, often 504),
        # llama-3.3-70b failed (wrong slang senses, stray Chinese), gpt-oss-120b/20b failed. DeepSeek V4.1 Flash and GLM-5.3
        # answer 403 "not available on the Workers Free plan" (set CF_PAID=1 to try them on a paid plan; not quality-tested).
        self.CF_MODELS = ["@cf/google/gemma-4-26b-a4b-it", "@cf/qwen/qwen3.8-27b"]
        if env("CF_PAID") == "1":
            self.CF_MODELS = ["@cf/deepseek-ai/deepseek-v4.1-flash-1214", "@cf/zai-org/glm-5.3"] + self.CF_MODELS
        self.SAMBANOVA_MODELS = ["gemma-4-31B-it"]
        self.COHERE_MODELS = ["command-a-translate-08-2025"]
        # gpt-oss (Groq/Cloudflare/SambaNova/OVH): Ali has not approved them; off unless GPT_OSS=1 after the
        # hard-word quality test (tools/provider_qa.py) shows clearly good Persian.
        self.GPT_OSS = env("GPT_OSS") == "1"
        self.GPT_OSS_MODELS = {"groq": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"],
                               "cf": ["@cf/openai/gpt-oss-120b", "@cf/openai/gpt-oss-20b"],
                               "sambanova": ["gpt-oss-120b"], "ovh": ["gpt-oss-120b", "gpt-oss-20b"]}
        # keyless providers: only models that passed the Persian quality gate (tools/provider_qa.py, Ali's rule),
        # per purpose ('lexicon' = lexicon fill, 'film' = subtitles). KEYLESS_AI=0 turns them all off.
        self.KEYLESS = env("KEYLESS_AI") != "0"
        self.KILO_MODELS = dict(KILO_PASSED)
        self.OVH_MODELS = dict(OVH_PASSED)
        self.LLM7_KEY = env("LLM7_KEY")
        self.LLM7_MODELS = {m: v for m, v in LLM7_PASSED.items() if m in LLM7_FREE}   # never a paid model
        self.BL_KEY = env("BAZAARLINK_KEY")
        self.BL_MODELS = [m for m in BAZAARLINK_PASSED if m.endswith(":free")]    # never a paid model
        self.VAAYA_KEY = env("VAAYA_KEY")
        self.VAAYA_MODELS = {m: v for m, v in VAAYA_PASSED.items() if m in VAAYA_FREE}
        self.DLNEW_KEY = env("DLNEW_KEY")
        self.DLNEW_MODELS = [m for m in DLNEW_PASSED if m in DLNEW_FREE]
        self.EDGEONE_KEY = env("EDGEONE_KEY")
        self.EDGEONE_MODELS = list(EDGEONE_MODELS)
        self.retry_opinions = False     # tools/lexicon_fill.py --retry-skips sets it: only then EdgeOne is a candidate
        self.TOKENS = {}                # provider -> total tokens used by this Translator (from the answers' usage)
        self.POLL_KEY = env("POLLINATIONS_KEY")
        self.POLL_MODELS = [m for m in POLLINATIONS_PASSED if m in POLLINATIONS_EFFORT]
        self.purpose = "film"           # tools/lexicon_fill.py sets 'lexicon'
        self.GONE, self.COOL = set(), set()          # GONE: dropped for the run (no credit / bad key / daily quota / 404)
        self.HITS, self.ERRS, self.COOLED = {}, {}, {}   # COOL: rate-limited, back only when every model is exhausted
        self.LAST_CALL, self._models_cache = {}, {}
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

    def hints(self, batch, before=(), after=()):
        """Glossary + lexicon + story context block that opens every translation / verification prompt."""
        batch, before, after = list(batch), list(before), list(after)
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
        return gl + lx + ctx

    RULES_COMPLETE = (
        "Completeness comes first: translate EVERY clause and EVERY sentence of each line completely. Never summarize, "
        "never shorten, never drop a clause, an address word, a reason, a condition, a name, a negation or a repeated "
        "phrase to make the line shorter (e.g. 'Gizlen burada o zaman. Ben patronla konuşurum.' = "
        "'پس همین‌جا قایم شو. من با رئیس حرف می‌زنم.' - both sentences; 'Öldürdük ama ölmemiş' = 'کشتیمش ولی نمرده'). "
        "Reading speed is handled later by the timing, not by you. Colloquial and natural, but complete.\n"
        "Keep the grammatical person exactly as in the source: first person stays first person (I/we = من/ما), second "
        "person stays second person (you = تو/شما), third stays third ('aşık oldum' = 'عاشق شدم', not 'عاشق شدی'); "
        "never swap who does what.\n"
        "A word given as a name (in the glossary/dictionary or the story context) is always that name, even when the "
        "same spelling is also a common word (Azat = آزات, not عذاب; Kamil = کامیل, not کامل). Words with several "
        "meanings take the meaning the scene needs (with guns: 'sıkmak' = شلیک کردن/زدن, not فشار دادن; "
        "'yakmak' = سوزوندن, 'yakıp göndermek' = سوزوند و فرستاد).\n")

    def build_prompt(self, batch, before, after):
        return self.hints(batch, before, after) + (
            "You translate film/TV subtitles into natural, fluent spoken Persian (Farsi) as used in Iranian dubbing.\n"
            "Translate meaning, idioms, jokes and tone, not word by word. Keep names as names.\n"
            + self.RULES_COMPLETE +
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
    MIN_GAP = {"ovh": 31.0, "kilo": 18.0, "llm7": 20.0, "bazaarlink": 7.0, "vaaya": 2.0, "dlnew": 1.0, "edgeone": 3.0}   # OVH keyless: 2 req/min per model; Kilo keyless: 200 req/hour; LLM7: no published limit (3/min)

    @property
    def DEAD(self):               # old name, still read by tests/tools
        return self.GONE | self.COOL

    def _keyless(self, tier):
        if not self.KEYLESS:
            return []
        out = []
        for prov, table in (("ovh", self.OVH_MODELS), ("kilo", self.KILO_MODELS), ("llm7", self.LLM7_MODELS)):
            for m, (t, purposes) in table.items():
                if t == tier and self.purpose in purposes:
                    out.append((prov, m))
        return out

    def candidates(self):
        """Every model in quality order: Gemini, then the strongest other models, then the rest, Cohere last."""
        g = lambda prov, key, models: [(prov, m) for m in self._resolve(prov, models)] if key else []
        out = g("gemini", self.GEMINI_KEY, self.GEMINI_MODELS)
        out += g("vaaya", self.VAAYA_KEY, [m for m, v in self.VAAYA_MODELS.items() if v == "high"])
        if self.GPT_OSS:          # gpt-oss-120b class (only after Ali approves it from the quality test)
            out += g("groq", self.GROQ_KEY, self.GPT_OSS_MODELS["groq"][:1])
            out += g("cf", self.CF_KEY, self.GPT_OSS_MODELS["cf"][:1])
            out += g("sambanova", self.SAMBANOVA_KEY, self.GPT_OSS_MODELS["sambanova"])
            if self.KEYLESS: out += [("ovh", m) for m in self.GPT_OSS_MODELS["ovh"][:1]]
        out += g("freemodel", self.FREEMODEL_KEY, self.FREEMODEL_MODELS)
        out += g("orca", self.ORCA_KEY, self.ORCA_MODELS)
        cfm = self.CF_MODELS
        k = next((i + 1 for i, m in enumerate(cfm) if "gemma-4-26b" in m), 0)
        out += g("cf", self.CF_KEY, cfm[:k])                  # ... Cloudflare gemma-4-26b
        out += g("vaaya", self.VAAYA_KEY, [m for m, v in self.VAAYA_MODELS.items() if v == "gemma"])
        out += g("pollinations", self.POLL_KEY, self.POLL_MODELS)   # then Pollinations (passed models, cheapest first)
        out += g("dlnew", self.DLNEW_KEY, self.DLNEW_MODELS)        # then dl.new DeepSeek V4.1 Flash 1214
        out += g("cf", self.CF_KEY, cfm[k:])
        out += self._keyless(1)
        out += g("openrouter", self.OR_KEY, self.OR_MODELS[:1])
        out += g("groq", self.GROQ_KEY, self.GROQ_MODELS)
        out += g("sambanova", self.SAMBANOVA_KEY, self.SAMBANOVA_MODELS)
        out += g("zai", self.ZAI_KEY, self.ZAI_MODELS)
        out += g("openrouter", self.OR_KEY, self.OR_MODELS[1:])
        out += g("openrouter", self.OR_KEY, [m for m in OR_FREE_PASSED if m not in self.OR_MODELS])
        if self.GPT_OSS:
            out += g("groq", self.GROQ_KEY, self.GPT_OSS_MODELS["groq"][1:])
            out += g("cf", self.CF_KEY, self.GPT_OSS_MODELS["cf"][1:])
            if self.KEYLESS: out += [("ovh", m) for m in self.GPT_OSS_MODELS["ovh"][1:]]
        if self.retry_opinions and RUN_TOKENS.get("edgeone", 0) < EDGEONE_RUN_TOKENS:   # tiny monthly budget: an extra opinion in the lexicon retry only, late in the order
            out += g("edgeone", self.EDGEONE_KEY, self.EDGEONE_MODELS)
        out += g("bazaarlink", self.BL_KEY, self.BL_MODELS)   # small free daily allowance: late, before the last resorts
        out += self._keyless(2)
        out += g("cohere", self.COHERE_KEY, self.COHERE_MODELS)
        seen, uniq = set(), []
        for x in out:
            if x not in seen: seen.add(x); uniq.append(x)
        return uniq

    def providers(self):
        out = [x for x in self.candidates() if x not in self.GONE and x not in self.COOL
               and (x[0], "*") not in self.GONE]
        r = getattr(self, "ROT", 0) % len(out) if out else 0
        return out[r:] + out[:r]      # ROT > 0: a retry starts on another provider

    def restore_cooled(self):
        """Every usable model is rate-limited: bring the rate-limited ones back (never the dropped ones)."""
        with self.lock:
            self.COOL.clear(); self.HITS.clear(); self.ERRS.clear()

    def all_gone(self):
        """True when no model can ever answer again in this run (all dropped, none just rate-limited)."""
        return not [x for x in self.candidates() if x not in self.GONE and (x[0], "*") not in self.GONE]

    def _resolve(self, prov, models):
        """Check model ids once per run against the provider's GET /models (Groq, SambaNova); ids that
        are not served are left out (logged). If the list cannot be read, the ids are kept (a 404 drops them)."""
        if prov not in ("groq", "sambanova"):      # Cloudflare has no GET /ai/v1/models (ids from its catalog)
            return models
        if prov not in self._models_cache:
            have = None
            try:
                import urllib.request
                base, hdr = self._endpoint(prov)
                req = urllib.request.Request(base.rsplit("/chat/completions", 1)[0] + "/models",
                                             headers={k: v for k, v in hdr.items() if k != "Content-Type"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    js = json.loads(r.read().decode())
                data = js.get("data") or js.get("result") or []
                have = {str(d.get("id") or d.get("name")) for d in data if isinstance(d, dict)} or None
            except Exception as e:
                self.log(f"   {prov}: model list not read ({str(e)[:80]}); using the configured ids")
            self._models_cache[prov] = have
            if have:
                miss = [m for m in models if m not in have]
                if miss: self.log(f"   {prov}: not served, left out: {miss}")
        have = self._models_cache[prov]
        return [m for m in models if not have or m in have]

    def _endpoint(self, prov):
        """(chat url, headers) of an OpenAI-compatible provider."""
        J = {"Content-Type": "application/json", "User-Agent": "farsi-subs/1.0"}   # Groq (Cloudflare) blocks urllib's UA: 403/1010
        if prov == "zai": return "https://api.z.ai/api/paas/v4/chat/completions", {**J, "Authorization": "Bearer " + self.ZAI_KEY}
        if prov == "orca": return "https://api.orcarouter.ai/v1/chat/completions", {**J, "Authorization": "Bearer " + self.ORCA_KEY}
        if prov == "openrouter": return "https://openrouter.ai/api/v1/chat/completions", {**J, "Authorization": "Bearer " + self.OR_KEY, "X-Title": "farsi-subs"}
        if prov == "groq": return "https://api.groq.com/openai/v1/chat/completions", {**J, "Authorization": "Bearer " + self.GROQ_KEY}
        if prov == "cf": return (f"https://api.cloudflare.com/client/v4/accounts/{self.CF_ACCOUNT}/ai/v1/chat/completions",
                                 {**J, "Authorization": "Bearer " + self.CF_KEY})
        if prov == "sambanova": return "https://api.sambanova.ai/v1/chat/completions", {**J, "Authorization": "Bearer " + self.SAMBANOVA_KEY}
        if prov == "edgeone": return "https://ai-gateway.edgeone.link/v1/chat/completions", {**J, "Authorization": "Bearer " + self.EDGEONE_KEY}
        if prov == "dlnew": return "https://api.dl.new/v1/chat/completions", {**J, "Authorization": "Bearer " + self.DLNEW_KEY}
        if prov == "vaaya": return "https://vaaya.ai/api/llm/v1/chat/completions", {**J, "Authorization": "Bearer " + self.VAAYA_KEY}
        if prov == "bazaarlink": return "https://api.bazaarlink.ai/v1/chat/completions", {**J, "Authorization": "Bearer " + self.BL_KEY, "X-Free-Fallback": "false"}
        if prov == "pollinations": return "https://gen.pollinations.ai/v1/chat/completions", {**J, "Authorization": "Bearer " + self.POLL_KEY}
        if prov == "kilo": return "https://ai-gateway.kilo.ai/api/v1/chat/completions", {**J, "User-Agent": "farsi-subs/1.0"}
        if prov == "llm7": return "https://api.llm7.io/v1/chat/completions", (
            {**J, "Authorization": "Bearer " + self.LLM7_KEY} if self.LLM7_KEY else J)
        if prov == "ovh": return "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions", {**J, "User-Agent": "farsi-subs/1.0"}
        return "https://freemodel.in/v1/chat/completions", {**J, "Authorization": "Bearer " + self.FREEMODEL_KEY, "User-Agent": "farsi-subs/1.0"}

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
        elif provider == "cohere":
            url = "https://api.cohere.com/v2/chat"
            body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
            hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + self.COHERE_KEY, "User-Agent": "farsi-subs/1.0"}
        else:
            url, hdr = self._endpoint(provider)
            body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
            if provider == "zai": body["thinking"] = {"type": "disabled"}
            if provider == "cf": body["max_tokens"] = 8192       # Workers AI defaults to a short answer
            if "gpt-oss" in model:
                body["reasoning_effort"] = "low"   # otherwise its reasoning can use the whole answer budget (empty reply)
                body["max_tokens"] = 8192
            if provider == "vaaya":
                body["max_tokens"] = 8192
            if provider == "dlnew":
                body["max_tokens"] = 8192          # reasoning model: a small budget can end with empty content
                eff = DLNEW_EFFORT.get(model)
                if eff: body["reasoning_effort"] = eff
            if provider == "edgeone":
                body["max_tokens"] = 14000         # DeepSeek V4 Pro: reasoning "low" keeps the thinking short
                body["reasoning_effort"] = EDGEONE_EFFORT.get(model, "low")
            if provider == "bazaarlink":
                body["max_tokens"] = 8192          # reasoning models (Beam asks for >= 1024)
            if provider == "pollinations":
                body["max_tokens"] = 8192          # reasoning models: a small budget can end with empty content
                eff = POLLINATIONS_EFFORT.get(model, "none")
                if eff: body["reasoning_effort"] = eff
            if provider == "groq" and model.startswith("qwen/"):
                body["max_tokens"] = 1000          # Groq free tier: 1000 output tokens/min for Qwen (bigger asks are refused)
                body["reasoning_effort"] = "none"  # its thinking would eat that budget
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=hdr)
        with urllib.request.urlopen(req, timeout=240 if provider == "edgeone" else 120) as r:
            js = json.loads(r.read().decode())
        try:
            used = int((js.get("usage") or {}).get("total_tokens") or 0)
        except Exception:
            used = 0
        if used:
            with self.lock:
                self.TOKENS[provider] = self.TOKENS.get(provider, 0) + used
                RUN_TOKENS[provider] = RUN_TOKENS.get(provider, 0) + used
        if provider == "edgeone" and RUN_TOKENS.get("edgeone", 0) >= EDGEONE_RUN_TOKENS:
            with self.lock:       # this answer still counts; no further EdgeOne call in this run
                self._drop("edgeone", model, "provider", f"run budget {EDGEONE_RUN_TOKENS} tokens used")
        if provider == "gemini":
            return js["candidates"][0]["content"]["parts"][0]["text"]
        if provider == "cohere":
            return "".join(c.get("text", "") for c in js["message"]["content"] if isinstance(c, dict))
        return js["choices"][0]["message"]["content"]

    # error answers that mean "this will not work again in this run"
    _KEY_WORDS = ("insufficient_quota", "insufficient credit", "insufficient balance", "out of credit", "no credit",
                  "not enough credit", "payment_method_required",
                  "\"balance_units\":0", "payment required", "invalid api key", "invalid_api_key",
                  "api key not valid", "unauthorized", "account is suspended", "account has been suspended")
    _QUOTA_WORDS = ("per day", "perday", "per_day", "daily", "requests per day", "(rpd)", "tokens per day", "(tpd)",
                    "per month", "permonth", "monthly", "per year", "peryear", "limit: 0", "neurons",
                    "quota exhausted", "quota has been exhausted")

    def _failure(self, prov, model, code, body, retry_after):
        """Classify a failed call. Returns 'provider' (key/credit: drop the whole provider for the run), 'model'
        (drop this model for the run), 'rate' (rate limit: cool it down) or 'error' (anything else)."""
        b = (body or "").lower()
        if prov == "llm7":           # its quota answers say insufficient_quota, which would drop the whole provider
            if "pro_access_required" in b or code in (402, 403, 404):
                return "model"
            if code == 429 or "quota_exceeded" in b:
                m = re.search(r'"retry_after"\s*:\s*(\d+)', b)
                wait = max(retry_after or 0, float(m.group(1)) if m else 0)
                return "provider" if wait > 3600 else "rate"   # the free allowance is per IP, shared by its models
        if prov == "dlnew":          # 10M free tokens/week per account: quota answers end it for the run
            if code in (401, 402, 403):
                return "provider"
            if code == 404 or (code == 400 and ("model_not_allowed" in b or ("model" in b and ("not found" in b or "invalid" in b)))):
                return "model"
            if code == 429 and (any(w in b for w in self._QUOTA_WORDS + ("quota", "token", "week")) or (retry_after or 0) > 3600):
                return "provider"
        if prov == "edgeone":        # 500k tokens/month for the account: any quota answer ends it for the run
            if code in (401, 402, 403):
                return "provider"
            if code == 404 or (code == 400 and "model" in b and ("not found" in b or "invalid" in b or "not support" in b)):
                return "model"
            if any(w in b for w in self._QUOTA_WORDS + self._KEY_WORDS + ("quota", "token", "month", "balance", "exceed")):
                return "provider"
            if code == 429 and (retry_after or 0) > 3600:
                return "provider"
        if prov == "vaaya":          # 200k free tokens/day per account, shared by both models
            if code in (401, 402, 403):
                return "provider"
            if code == 404 or (code == 400 and "model" in b and ("not found" in b or "invalid" in b)):
                return "model"
            if code == 429 and (any(w in b for w in self._QUOTA_WORDS + ("token",)) or (retry_after or 0) > 3600):
                return "provider"
        if prov == "bazaarlink":     # one free daily allowance for every free model; never pay
            if code in (401, 402, 403):
                return "provider"
            if code == 404 or (code == 400 and "model" in b and ("not found" in b or "invalid" in b)):
                return "model"
            if code == 429 and any(w in b for w in self._QUOTA_WORDS + ("unit", "weighted")):
                return "provider"
        if prov == "pollinations":   # 402 = pollen (daily grant) or key budget spent: the whole account is done
            if code == 400 and ("invalid model" in b or "not supported" in b):
                return "model"
            if code == 402 and ("paid balance" in b or "paid_only" in b or "paid-only" in b):
                return "model"       # a paid-only model (never listed); the free ones still work
            if code in (401, 402):
                return "provider"
        if code == 403 and ("not available on the" in b or "free plan" in b):
            return "model"           # Cloudflare: this model needs Workers Paid; the others still work
        if code in (401, 403):
            return "provider"
        if code == 402:              # no credit: the whole account when the answer says so, else this model
            return "provider" if any(w in b for w in self._KEY_WORDS) else "model"
        if "neuron" in b:            # Cloudflare's 10k free neurons/day are per account: every CF model is done
            return "provider"
        if "request too large" in b:  # Groq: the answer would pass the per-minute output cap; not a rate limit
            return "error"
        if code == 404:
            return "model"
        if any(w in b for w in self._KEY_WORDS) and code in (400, 429):
            return "provider"
        if code == 429 or any(w in b for w in self._QUOTA_WORDS):
            if any(w in b for w in self._QUOTA_WORDS) or (retry_after or 0) > 3600:
                return "model"
            return "rate"
        if code == 503:
            return "rate"
        return "error"

    def _drop(self, prov, model, kind, why):
        if kind == "provider":
            self.GONE.add((prov, "*"))
            self.log(f"   dropped provider {prov} for this run ({why})")
        else:
            self.GONE.add((prov, model))
            self.log(f"   dropped {prov}:{model} for this run ({why})")

    def _note(self, prov, model, kind, why):
        """Book-keeping after a failure (under self.lock)."""
        k = (prov, model)
        if kind in ("provider", "model"):
            self._drop(prov, model, kind, why); return
        if kind == "rate":
            self.HITS[k] = self.HITS.get(k, 0) + 1
            if self.HITS[k] >= 3:
                self.COOL.add(k); self.HITS[k] = 0
                self.COOLED[k] = self.COOLED.get(k, 0) + 1
                if self.COOLED[k] >= 3:       # rate-capped again and again with no success in between
                    self.COOL.discard(k); self._drop(prov, model, "model", "rate cap hit repeatedly")
        else:                                 # timeouts, 5xx, bad JSON from the server: 3 in a row -> cool down
            self.ERRS[k] = self.ERRS.get(k, 0) + 1
            if self.ERRS[k] >= 3:
                self.COOL.add(k); self.ERRS[k] = 0

    def ask(self, prompt, parse, what="block", exclude=(), with_model=False):
        """One prompt through the provider chain; parse(text) must return the result or raise ValueError.
        No credit / bad key (401/402/403, quota-exhausted answers) drops the model or the whole provider for the
        rest of the run; 404 drops the model; rate limits cool a model down (3 x 429 in a row), and a model that is
        rate-capped three times without a success in between is dropped too.
        exclude: (provider, model) pairs to leave out for this call only (lexicon retry asks a second, different model);
        with_model: return (result, (provider, model)) instead of the result. Both unused by the film path."""
        import urllib.error
        last, count_err = "no model left", False
        for rnd in range(2):
            tried, wait_for = 0, None
            for prov, model in self.providers():
                if (prov, "*") in self.GONE or (prov, model) in self.GONE or (prov, model) in self.COOL:
                    continue          # dropped by another failure in this same pass (e.g. 402 on a sibling model)
                if (prov, model) in exclude or (prov, "*") in exclude:
                    continue
                gap = self.MIN_GAP.get(prov)
                if gap:
                    with self.lock:
                        since = time.time() - self.LAST_CALL.get((prov, model), 0)
                        if since < gap:
                            w = gap - since; wait_for = w if wait_for is None else min(wait_for, w); continue
                        self.LAST_CALL[(prov, model)] = time.time()
                tried += 1
                try:
                    out = parse(self._call(prov, model, prompt))
                    with self.lock:
                        for d in (self.HITS, self.ERRS, self.COOLED): d.pop((prov, model), None)
                    self.log(f"  {what} ok via {prov}:{model}")
                    return (out, (prov, model)) if with_model else out
                except urllib.error.HTTPError as e:
                    try: body = e.read().decode("utf-8", "replace")[:600]
                    except Exception: body = ""
                    try: ra = float(e.headers.get("retry-after") or 0)
                    except Exception: ra = 0
                    last = f"{model}: HTTP {e.code}"
                    kind = self._failure(prov, model, e.code, body, ra)
                    with self.lock:
                        self._note(prov, model, kind, f"HTTP {e.code} {' '.join(body.split())[:120]}")
                    self.log(f"   {prov} {last} {' '.join(body.split())[:100]}")
                except ValueError as e:
                    last, count_err = f"{model}: {e}", True
                    self.log(f"   {prov} {last}")
                except Exception as e:
                    last = f"{model}: {e}"
                    with self.lock:
                        self._note(prov, model, "error", str(e)[:80])
                    self.log(f"   {prov} {last}")
            if tried or wait_for is None or rnd:
                break
            time.sleep(min(wait_for, 35) + 0.5)   # only per-model-interval providers left: wait for the first one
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

    def verify_complete(self, texts, fa, idx, step=25):
        """AI check of suspicious lines (much shorter than the source): returns {i: fuller Persian} for lines the model
        says are incomplete, wrong in meaning, or in the wrong grammatical person. Batches of 25, one call each."""
        out = {}
        idx = sorted(idx)
        for j in range(0, len(idx), step):
            part = idx[j:j + step]
            items = [{"i": k, "before": texts[k - 1] if k else "", "src": texts[k], "fa": fa[k],
                      "after": texts[k + 1] if k + 1 < len(texts) else ""} for k in part]
            prompt = (self.hints([texts[k] for k in part]) +
                      "Check Persian subtitle translations for completeness. For each item compare 'src' (the original "
                      "line) with 'fa' (its Persian translation); 'before'/'after' are neighbouring original lines for "
                      "context only. An item is incomplete if any clause, sentence, name, negation, reason, condition, "
                      "address word or repeated phrase of 'src' is missing in 'fa', if the meaning is wrong, or if the "
                      "grammatical person changed (I/you/he swapped). Translate only 'src' (never content of "
                      "before/after).\n" + self.RULES_COMPLETE +
                      "Return ONLY a JSON array with one object per item: {\"i\": <i>, \"complete\": true|false, "
                      "\"fa\": \"<when incomplete: the full, natural spoken Persian translation of src; else empty>\"}.\n\n"
                      + json.dumps(items, ensure_ascii=False))
            def parse(t, part=part):
                t = t.strip(); t = t[t.find("["):t.rfind("]") + 1]
                js = json.loads(t)
                if not isinstance(js, list):
                    raise ValueError("not a list")
                res = {}
                for o in js:
                    if isinstance(o, dict) and o.get("i") in part and o.get("complete") is False and str(o.get("fa") or "").strip():
                        res[o["i"]] = " ".join(str(o["fa"]).split())
                return res
            try:
                out.update(self.ask(prompt, parse, what="completeness"))
            except Exception as e:
                self.log(f"completeness check failed for {len(part)} lines: {str(e)[:200]}")
        return out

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
        def parse(txt):
            txt = txt.strip()
            js = json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
            if not isinstance(js, dict):
                raise ValueError("not an object")
            return js
        try:
            js = self.ask(prompt, parse, what="analysis")
        except Exception as e:
            self.log(f"analysis failed: {str(e)[:200]}")
            return "", []
        summ = str(js.get("summary", "")).strip()[:600]
        names = []
        for n in (js.get("names") or [])[:40]:
            if isinstance(n, dict) and n.get("src") and n.get("fa"):
                fa_ = str(n["fa"]).strip()
                for v in [n["src"]] + [x for x in (n.get("variants") or []) if isinstance(x, str)][:5]:
                    if str(v).strip() and all(str(v).strip().lower() != a.lower() for a, _ in names):
                        names.append((str(v).strip(), fa_))
        mine = {a.lower() for a, _ in context_glossary(self.context)}
        names = [(a, b) for a, b in names if a.lower() not in mine and len(a) < 60 and len(b) < 60]
        self.log(f"analysis: {len(summ)} chars summary, {len(names)} names")
        return summ, names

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

def fix_name_confusions(texts, fa, lx, names=(), stats=None, log=print):
    """A source line with a curated name (Azat, Kamil) whose Persian has the common word that name is often confused
    with (عذاب, کامل) instead of the name's spelling: that word is replaced by the name. lx: scripts/lexicon.py."""
    if lx is None:
        return list(fa)
    out = list(fa)
    try:
        for i, (s, t) in enumerate(zip(texts, fa)):
            if not t:
                continue
            for a, _ in lx.names_in([s]):
                bad, good = lx.name_confusions(a), lx.name_fa(a)
                good = next((b for x, b in names if _name_key(x) == _name_key(a)), good)   # «A = B» / analysis win
                if not bad or not good or good in out[i]:
                    continue
                for w in bad:
                    new = re.sub(r"(?<![\w\u200c])" + re.escape(w) + r"(?![\w\u200c])", good, out[i], count=1)
                    if new != out[i]:
                        log(f"name fix line {i + 1}: {w} -> {good}"); out[i] = new
                        if stats is not None: stats["names_fixed"] = stats.get("names_fixed", 0) + 1
                        break
    except Exception as e:
        log(f"name confusion fix failed: {e}")
    return out

def same_line_same_translation(texts, fa, skip=()):
    first = {}
    for k, t in enumerate(texts):
        key = re.sub(r"[^\w']+", " ", t.lower()).strip()
        if key and len(key) > 12 and k not in skip:
            if key in first: fa[k] = fa[first[key]]
            else: first[key] = k
    return fa
