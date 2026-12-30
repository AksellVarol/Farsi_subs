"""Edit commands for a Persian subtitle (sent as a reply to the bot's SRT message). Modelled on isega.ro's studio:
find & replace, re-translate, merge, split, duration, timing, shift, lock, delete, text edit, report, context, rules,
undo (40 steps). Works on the state dict saved by make_subs.py / sub_state.py."""
import copy, re, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subs_lib as L

HIST_MAX = 40
FA = str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫")
def f(x): return str(x).translate(FA)

HELP = (
    "✏️ دستورها (در جواب همین فایل بفرست):\n"
    "• جایگزین: قدیم => جدید\n"
    "• بازترجمه 12  یا  بازترجمه 12-20\n"
    "• متن 12: متن تازه\n"
    "• ادغام 12 13   • تقسیم 12   • حذف 12\n"
    "• مدت 12 3.5   (یا +0.5 / -0.5)\n"
    "• زمان 12 00:01:02,300 --> 00:01:04,000\n"
    "• جابجایی 12-20 1.5   یا  جابجایی همه -0.4\n"
    "• قفل 12  یا  قفل 12-20   • باز 12\n"
    "• گزارش   • زمینه: ...   • قواعد\n"
    "• برگشت (لغو آخرین تغییر)   • vtt\n"
    "• بسوزون (دوباره روی فیلم)")

def norm_state(st):
    cues = []
    for c in st.get("cues", []):
        c = list(c) + [""] * (4 - len(c)) if len(c) < 4 else list(c)
        while len(c) < 6: c.append(False)
        cues.append(c)
    for i in st.get("locked", []) or []:
        if 0 <= i < len(cues): cues[i][4] = True
    for i in st.get("low", []) or []:
        if 0 <= i < len(cues): cues[i][5] = True
    st["cues"], st["locked"], st["low"] = cues, [], []
    st.setdefault("hist", []); st.setdefault("context", ""); st.setdefault("rules", [])
    return st

def fa_cues(st):
    return [(c[0], c[1], c[3]) for c in st["cues"]]

def locked_idx(st):
    return [i for i, c in enumerate(st["cues"]) if c[4]]

def low_idx(st):
    return [i for i, c in enumerate(st["cues"]) if c[5]]

def _push(st):
    st["hist"].append(copy.deepcopy(st["cues"]))
    st["hist"] = st["hist"][-HIST_MAX:]

def _rng(s, n):
    """'12' / '12-20' / '12 تا 20' / 'همه' -> list of 0-based indices within 1..n."""
    s = L.to_ascii_digits(s).strip()
    if s in ("همه", "all", "*"):
        return list(range(n))
    m = re.match(r"^(\d+)\s*(?:-|–|تا|to)\s*(\d+)$", s)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
    elif re.match(r"^\d+$", s):
        a = b = int(s)
    else:
        raise ValueError("شماره‌ی بلاک رو درست بنویس (مثلاً 12 یا 12-20).")
    if a < 1 or b > n:
        raise ValueError(f"شماره باید بین ۱ تا {f(n)} باشه.")
    return list(range(a - 1, b))

def _num(s):
    return float(L.to_ascii_digits(s).replace("٫", ".").replace("،", ".").replace("−", "-"))

CMD = re.compile(r"^\s*(\S+)\s*(.*)$", re.S)

def is_command(text):
    w = (text or "").strip().split(maxsplit=1)
    if not w: return False
    head = w[0].rstrip(":：").lower()
    return head in WORDS

WORDS = {"جایگزین", "جایگزینی", "بازترجمه", "ادغام", "تقسیم", "مدت", "قفل", "باز", "بازکردن", "حذف", "زمان",
         "جابجایی", "جابه‌جایی", "گزارش", "زمینه", "قواعد", "برگشت", "vtt", "متن", "راهنما", "بسوزون", "سوزوندن", "help"}

def apply(st, text, translator_factory=None):
    """Returns (reply_text, changed, extra) where extra may be 'vtt' / 'burn'. Raises ValueError with a Persian
    message for a bad command."""
    st = norm_state(st)
    n = len(st["cues"])
    m = CMD.match(text.strip())
    head, rest = m.group(1).rstrip(":：").lower(), m.group(2).strip()
    if head in ("راهنما", "help"):
        return HELP, False, None
    if head in ("بسوزون", "سوزوندن"):
        return "🔥 دوباره روی فیلم می‌سوزونم.", False, "burn"
    if head == "vtt":
        return "📄 نسخه‌ی VTT:", False, "vtt"
    if head == "گزارش":
        return L.report(fa_cues(st), locked_idx(st), low_idx(st), st.get("asr_stats"), st.get("lex_stats"),
                        st.get("sub_stats")), False, None
    if head == "برگشت":
        if not st["hist"]:
            raise ValueError("تغییری برای برگشت نیست.")
        st["cues"] = st["hist"].pop()
        return "↩️ آخرین تغییر برگشت.", True, None
    if head == "قواعد":
        if not rest.lstrip(":："):
            cur = st.get("rules") or []
            return ("📋 قواعد آماده (هر کدوم رو خواستی بفرست «قواعد: 1 3»، برای پاک کردن «قواعد: 0»):\n"
                    + "\n".join(f"{f(i)}. {r}" + (" ✅" if i in cur else "") for i, r in enumerate(L.RULES, 1))), False, None
        nums = [int(x) for x in re.findall(r"\d+", L.to_ascii_digits(rest))]
        st["rules"] = [x for x in nums if 1 <= x <= len(L.RULES)]
        return f"✅ قواعد ثبت شد: {f(' '.join(map(str, st['rules'])) or 'هیچ')}\nبرای اعمال روی متن «بازترجمه همه» بفرست.", True, None
    if head == "زمینه":
        val = rest.lstrip(":：").strip()
        if not val:
            return "🧭 زمینه‌ی فعلی:\n" + (st.get("context") or "(خالی)"), False, None
        st["context"] = val[:L.CONTEXT_MAX]
        cut = " (به ۱۵۰۰ نویسه کوتاه شد)" if len(val) > L.CONTEXT_MAX else ""
        return f"✅ زمینه ثبت شد{cut}. برای اعمالش «بازترجمه همه» یا یه بازه رو بفرست.", True, None

    cues = st["cues"]
    if head in ("جایگزین", "جایگزینی"):
        body = rest.lstrip(":：").strip()
        parts = re.split(r"\s*(?:=>|->|⇐|←|→)\s*", body, maxsplit=1)
        if len(parts) != 2 or not parts[0]:
            raise ValueError("این‌طوری بنویس: جایگزین: قدیم => جدید")
        old, new = parts
        rx = re.compile(re.escape(old), re.I)
        hits = sum(len(rx.findall(c[3])) for c in cues if not c[4])
        if not hits:
            raise ValueError("این عبارت توی ترجمه‌ها پیدا نشد (بلاک‌های قفل حساب نمی‌شن).")
        _push(st)
        for c in cues:
            if not c[4]: c[3] = rx.sub(lambda _: new, c[3])
        return f"✅ {f(hits)} جایگزینی انجام شد.", True, None
    if head == "متن":
        mm = re.match(r"^(\S+?)\s*[:：]\s*(.+)$", rest, re.S)
        if not mm:
            raise ValueError("این‌طوری بنویس: متن 12: متن تازه")
        i = _rng(mm.group(1), n)
        if len(i) != 1: raise ValueError("فقط یه بلاک.")
        i = i[0]
        if cues[i][4]: raise ValueError(f"بلاک {f(i + 1)} قفله؛ اول «باز {f(i + 1)}» رو بفرست.")
        _push(st); cues[i][3] = L.wrap_text(mm.group(2).strip())
        return f"✅ متن بلاک {f(i + 1)} عوض شد.", True, None
    if head in ("قفل", "باز", "بازکردن"):
        r = rest.replace("قفل", "").strip()
        idx = _rng(r, n)
        _push(st)
        for i in idx: cues[i][4] = head == "قفل"
        what = "قفل شد" if head == "قفل" else "از قفل باز شد"
        return f"🔒 {f(len(idx))} بلاک {what}." if head == "قفل" else f"🔓 {f(len(idx))} بلاک {what}.", True, None
    if head == "حذف":
        idx = _rng(rest, n)
        if any(cues[i][4] for i in idx): raise ValueError("بین این بلاک‌ها قفل هست؛ اول بازش کن.")
        _push(st)
        st["cues"] = [c for k, c in enumerate(cues) if k not in set(idx)]
        return f"🗑 {f(len(idx))} بلاک حذف شد.", True, None
    if head == "ادغام":
        nums = [int(x) for x in re.findall(r"\d+", L.to_ascii_digits(rest))]
        if len(nums) == 1: nums.append(nums[0] + 1)
        if len(nums) != 2 or abs(nums[0] - nums[1]) != 1:
            raise ValueError("دو بلاک پشت سر هم بده، مثلاً: ادغام 12 13")
        a, b = sorted(nums)
        if a < 1 or b > n: raise ValueError(f"شماره باید بین ۱ تا {f(n)} باشه.")
        x, y = cues[a - 1], cues[b - 1]
        if x[4] or y[4]: raise ValueError("یکی از این دو بلاک قفله.")
        _push(st)
        merged = [x[0], max(x[1], y[1]), (x[2] + " " + y[2]).strip(), L.wrap_text(x[3] + " " + y[3]), False, x[5] or y[5]]
        st["cues"] = cues[:a - 1] + [merged] + cues[b:]
        return f"🔗 بلاک {f(a)} و {f(b)} یکی شدن.", True, None
    if head == "تقسیم":
        i = _rng(rest, n)
        if len(i) != 1: raise ValueError("فقط یه بلاک.")
        i = i[0]; c = cues[i]
        words = c[3].split()
        if c[4]: raise ValueError(f"بلاک {f(i + 1)} قفله.")
        if len(words) < 2 or c[1] - c[0] < 0.6:
            raise ValueError("این بلاک برای تقسیم کوتاهه (دست‌کم دو کلمه و ۰٫۶ ثانیه).")
        tot = len(" ".join(words)); k = min(range(1, len(words)), key=lambda j: abs(len(" ".join(words[:j])) - tot / 2))
        t1, t2 = " ".join(words[:k]), " ".join(words[k:])
        mid = c[0] + (c[1] - c[0]) * len(t1) / max(1, len(t1) + len(t2))
        sw = c[2].split(); sk = round(len(sw) * k / len(words)) if sw else 0
        _push(st)
        st["cues"] = cues[:i] + [[c[0], round(mid - 0.02, 3), " ".join(sw[:sk]), t1, False, c[5]],
                                 [round(mid + 0.02, 3), c[1], " ".join(sw[sk:]), t2, False, c[5]]] + cues[i + 1:]
        return f"✂️ بلاک {f(i + 1)} دو تا شد ({f(i + 1)} و {f(i + 2)}).", True, None
    if head == "مدت":
        p = rest.split()
        if len(p) != 2: raise ValueError("این‌طوری بنویس: مدت 12 3.5  (یا مدت 12 +0.5)")
        i = _rng(p[0], n)
        if len(i) != 1: raise ValueError("فقط یه بلاک.")
        i = i[0]; c = cues[i]
        if c[4]: raise ValueError(f"بلاک {f(i + 1)} قفله.")
        v = _num(p[1]); rel = p[1].strip()[:1] in "+-−"
        new = (c[1] - c[0]) + v if rel else v
        if new < 0.3 or new > 30: raise ValueError("مدت باید بین ۰٫۳ تا ۳۰ ثانیه باشه.")
        end = c[0] + new; note = ""
        if i + 1 < n and end > cues[i + 1][0] - L.MIN_GAP:
            end = cues[i + 1][0] - L.MIN_GAP; note = " (به بلاک بعدی رسید، همون‌جا متوقف شد)"
        if end <= c[0] + 0.1: raise ValueError("جا نیست؛ بلاک بعدی خیلی نزدیکه.")
        _push(st); c[1] = round(end, 3)
        info = L.cps_info(c[0], c[1], c[3])
        return f"⏱ مدت بلاک {f(i + 1)}: {f(round(c[1] - c[0], 2))} ثانیه، سرعت {f(info['cps'])} ({L.STATUS_FA[info['status']]}){note}.", True, None
    if head == "زمان":
        mm = re.match(r"^(\S+)\s+(.+?)\s*-->\s*(.+)$", rest)
        if not mm: raise ValueError("این‌طوری بنویس: زمان 12 00:01:02,300 --> 00:01:04,000")
        i = _rng(mm.group(1), n)
        if len(i) != 1: raise ValueError("فقط یه بلاک.")
        i = i[0]
        if cues[i][4]: raise ValueError(f"بلاک {f(i + 1)} قفله.")
        try:
            a, b = L.tc_to_sec(L.to_ascii_digits(mm.group(2))), L.tc_to_sec(L.to_ascii_digits(mm.group(3)))
        except ValueError:
            raise ValueError("تایم‌کد رو به شکل 00:00:00,000 بنویس.")
        if b <= a: raise ValueError("زمان پایان باید بعد از شروع باشه.")
        _push(st); cues[i][0], cues[i][1] = round(a, 3), round(b, 3)
        st["cues"].sort(key=lambda c: c[0])
        return f"🕒 زمان بلاک {f(i + 1)} ثبت شد.", True, None
    if head in ("جابجایی", "جابه‌جایی"):
        p = rest.split()
        if len(p) != 2: raise ValueError("این‌طوری بنویس: جابجایی 12-20 1.5  یا  جابجایی همه -0.4")
        idx = _rng(p[0], n); d = _num(p[1])
        if d == 0: raise ValueError("مقدار جابجایی نمی‌تونه صفر باشه.")
        idx = [i for i in idx if not cues[i][4]]
        _push(st)
        for i in idx:
            cues[i][0] = round(max(0.0, cues[i][0] + d), 3); cues[i][1] = round(max(0.1, cues[i][1] + d), 3)
        st["cues"].sort(key=lambda c: c[0])
        return f"↔️ {f(len(idx))} بلاک {f(abs(d))} ثانیه {'جلو' if d > 0 else 'عقب'} رفت.", True, None
    if head == "بازترجمه":
        idx = _rng(rest or "همه", n)
        idx = [i for i in idx if not cues[i][4]]
        if not idx: raise ValueError("همه‌ی این بلاک‌ها قفلن.")
        texts = [c[2] for c in cues]
        if not all(texts[i].strip() for i in idx):
            raise ValueError("متن اصلی این بلاک‌ها رو ندارم (فایل دستی بوده)؛ بازترجمه ممکن نیست.")
        if translator_factory is None:
            raise ValueError("مترجم در دسترس نیست.")
        tr = translator_factory(L.full_context(st.get("context", ""), st.get("rules", [])), st.get("lang") or "en")
        res = tr.translate(texts, idx)
        _push(st)
        k = 0
        for i, t in res.items():
            if t and t.strip() and not cues[i][4]:
                cues[i][3] = L.wrap_text(t); k += 1
        return f"🌐 {f(k)} بلاک دوباره ترجمه شد.", True, None
    raise ValueError("این دستور رو نشناختم.\n\n" + HELP)
