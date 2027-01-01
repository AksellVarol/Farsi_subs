"""Turkish / English / Spanish -> Persian lexicon for the subtitle pipeline (data in lexicon/, see lexicon/README.md).

Lexicon(lang) opens lexicon/<lang>.db.gz lazily (unpacked once into ~/.cache/farsi-subs-lexicon) and overlays
lexicon/llm/<lang>.tsv (AI-filled Persian), lexicon/reviewed/<lang>.tsv (reviewed AI answers, beat llm) and
lexicon/curated/<lang>.tsv (hand-written, wins over everything).

  known(word)            the word is a valid form (Turkish: Hunspell stem + suffix rule, Wiktionary forms, frequency list)
  unknown_words(text)    tokens that are neither words nor names -> doubtful speech recognition
  name_fa(word)          Persian spelling of a known given name (None when only a rule transliteration exists)
  names_in(texts)        [(source name, Persian)] for names that occur in the lines
  persian(word)          (Persian, source) for a word or one of its forms
  glossary(lines)        matched entries for one translation batch: idioms/greetings/proverbs, slang with severity,
                         names, rarer words
  hotwords(context)      names for whisper's hotwords from the user's «زمینه»
LEXICON=0 turns it off everywhere (available() is False). Standard library only."""
import gzip, os, re, shutil, sqlite3, threading, unicodedata

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lexicon")
LANGS = ("tr", "en", "es")
WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_CACHE = {}
_LOCK = threading.Lock()

def available(lang):
    return (os.environ.get("LEXICON", "1") != "0" and lang in LANGS
            and os.path.exists(os.path.join(ROOT, f"{lang}.db.gz")))

def get(lang):
    """Shared instance per language, or None."""
    if not available(lang):
        return None
    with _LOCK:
        if lang not in _CACHE:
            _CACHE[lang] = Lexicon(lang)
        return _CACHE[lang]

def low(w, lang):
    if lang == "tr":
        w = w.replace("I", "ı").replace("İ", "i")
    return w.lower()

def key_of(t, lang):
    t = low(t or "", lang).replace("’", "'")
    t = re.sub(r"[^\w\s']|_", " ", t)
    return " ".join(t.replace(" '", " ").replace("' ", " ").split()).strip("'")

def _plain(w):
    """hâlâ -> hala, José -> jose (accent-insensitive fallback key)."""
    w = unicodedata.normalize("NFKD", w)
    return "".join(c for c in w if not unicodedata.combining(c))

def _dec(b):
    out, cur, shift, prev = [], 0, 0, 0
    for byte in b:
        cur |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
        else:
            prev += cur; out.append(prev); cur = shift = 0
    return out

def _read_tsv(path):
    rows = []
    try:
        for line in open(path, encoding="utf-8"):
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split("\t")
            if len(p) >= 3 and p[1].strip() and p[2].strip():
                rows.append((p[0].strip(), p[1].strip(), p[2].strip(), p[3].strip() if len(p) > 3 else ""))
    except FileNotFoundError:
        pass
    return rows

def _lines(path):
    try:
        return [l.rstrip("\n").split("\t") for l in open(path, encoding="utf-8") if l.strip()]
    except FileNotFoundError:
        return []

def sources(lang):
    """(source name, path) of the overlay files, later wins: llm (AI fill) < reviewed (other AI answers, e.g. Muse,
    approved by Ali and checked row by row by the reviewer; lexicon/reviewed/<lang>.tsv) < curated (hand-written)."""
    return [("llm", os.path.join(ROOT, "llm", f"{lang}.tsv")), ("reviewed", os.path.join(ROOT, "reviewed", f"{lang}.tsv")),
            ("curated", os.path.join(ROOT, "curated", f"{lang}.tsv"))]

def cat_of(kind):
    return kind if kind in ("word", "name", "slang") else "phrase"

def reviewed_resolved(lang):
    """(cat, key) of the .skip rows settled by lexicon/reviewed/<lang>.tsv: every row's own (cat, key), and for a name
    row also ('word', key): the skipped word form was judged to be that name. The fill never asks these again."""
    out = set()
    for kind, src, fa, extra in _read_tsv(os.path.join(ROOT, "reviewed", f"{lang}.tsv")):
        k = key_of(src, lang)
        out.add((cat_of(kind), k))
        if kind == "name":
            out.add(("word", k))
    return out

def revoked(lang):
    """(cat, key) of AI rows taken back (lexicon/llm/<lang>.revoke: 'cat<TAB>key') and not filled again since by the
    three-model recheck (lexicon/llm/<lang>.rechecked: 'word<TAB>key<TAB>word|name|-'). Readers ignore these rows."""
    rv = {(p[0], p[1]) for p in _lines(os.path.join(ROOT, "llm", f"{lang}.revoke")) if len(p) >= 2}
    if rv:
        for p in _lines(os.path.join(ROOT, "llm", f"{lang}.rechecked")):
            if len(p) >= 3 and p[2] in ("word", "name"):
                rv.discard((p[2], p[1]))
    return rv

class Lexicon:
    TRUSTED_NAME_SRC = ("curated", "reviewed", "llm", "wikt")

    def __init__(self, lang):
        self.lang = lang
        self._db = None
        self._sfx = None
        self._stem_cache = {}
        self._known_cache = {}
        self._phr = None
        self.stats = {"tokens": 0, "unknown": 0, "glossary_batches": 0, "phrases": 0, "slang": 0, "names": 0,
                      "words": 0}
        self.overlay = {"phrase": {}, "slang": {}, "name": {}, "word": {}}
        self.senses = []          # curated 'sense' rows: words whose meaning depends on the scene (sıkmak, yakmak)
        rv = revoked(lang)
        for src_name, path in sources(lang):
            for kind, src, fa, extra in _read_tsv(path):
                if kind == "sense":
                    forms = [key_of(f.strip(), lang).split() + (["*"] if f.strip().endswith("*") else [])
                             for f in src.split(",") if f.strip()]
                    self.senses.append({"w": src.split(",")[0].strip().rstrip("*"), "forms": forms, "fa": fa,
                                        "extra": extra})
                    continue
                cat = {"greeting": "phrase", "idiom": "phrase", "proverb": "phrase", "phrase": "phrase"}.get(kind, kind)
                if cat not in self.overlay:
                    continue
                k = key_of(src, lang)
                if src_name == "llm" and (cat, k) in rv:
                    continue      # taken back (filled under the old two-model rule), waiting for a three-model recheck
                self.overlay[cat][k] = {"w": src, "fa": fa, "kind": kind, "extra": extra, "src": src_name}

    # ------------------------------------------------------------ storage
    @property
    def db(self):
        if self._db is None:
            gz = os.path.join(ROOT, f"{self.lang}.db.gz")
            st = os.stat(gz)
            cache = os.environ.get("LEXICON_CACHE") or os.path.expanduser("~/.cache/farsi-subs-lexicon")
            os.makedirs(cache, exist_ok=True)
            path = os.path.join(cache, f"{self.lang}-{st.st_size}-{int(st.st_mtime)}.db")
            if not os.path.exists(path):
                tmp = path + f".{os.getpid()}.part"
                with gzip.open(gz, "rb") as f, open(tmp, "wb") as g:
                    shutil.copyfileobj(f, g, 1 << 20)
                os.replace(tmp, path)
            self._db = sqlite3.connect(path, check_same_thread=False)
            self._db.execute("PRAGMA query_only=1")
        return self._db

    def q1(self, sql, *a):
        with _LOCK:
            return self.db.execute(sql, a).fetchone()

    def qa(self, sql, *a):
        with _LOCK:
            return self.db.execute(sql, a).fetchall()

    # ------------------------------------------------------------ words
    def form(self, w):
        """(rank, freq, lemma) of a valid form, or None."""
        return self.q1("SELECT rank, freq, lemma FROM forms WHERE w=?", w)

    def _tr_stem_split(self, w):
        """Turkish Hunspell check: stem + suffix whose rule flag the stem carries -> stem, else None."""
        if self._sfx is None:
            self._sfx = dict(self.qa("SELECT suffix, flag FROM sfx"))
        for k in range(len(w) - 1, 0, -1):
            flag = self._sfx.get(w[k:])
            if flag is None:
                continue
            st = w[:k]
            if st not in self._stem_cache:
                r = self.q1("SELECT flags FROM stems WHERE stem=?", st)
                self._stem_cache[st] = frozenset(_dec(r[0])) if r else None
            fl = self._stem_cache[st]
            if fl is not None and flag in fl:
                return st
        r = self.q1("SELECT 1 FROM stems WHERE stem=?", w)
        return w if r else None

    def in_dictionary(self, word):
        """True when the word form is in the language's spelling dictionary (Hunspell: forms.src bit 1, or for Turkish a
        stem of 2+ letters plus a suffix its rule allows). Wiktionary-only or frequency-list-only forms (English words in
        Turkish subtitles, fragments like 'nün') are not. Used by the lexicon retry (Ali 2026-12-31: three models must
        agree on a form the dictionary does not know)."""
        w = low(word.replace("’", "'"), self.lang).strip("'").split("'")[0]
        if not w:
            return False
        for cand in dict.fromkeys([w, _plain(w)]):
            r = self.q1("SELECT src FROM forms WHERE w=?", cand)
            if r and (r[0] or 0) & 1:
                return True
            if self.lang == "tr":
                st = self._tr_stem_split(cand)
                if st and len(st) >= 2:
                    return True
        return False

    def _known_one(self, w):
        if self.form(w):
            return True
        if self.lang == "tr" and self._tr_stem_split(w):
            return True
        return False

    def known(self, word):
        """Valid word form or known name (case-insensitive; Turkish apostrophe suffixes like Aliye'nin allowed)."""
        w = low(word.replace("’", "'"), self.lang).strip("'")
        if not w or len(w) <= 2 or not re.search(r"[^\W\d_]", w):
            return True
        if w in self._known_cache:
            return self._known_cache[w]
        base = w.split("'")[0]
        ok = False
        for cand in dict.fromkeys([w, base, _plain(w), _plain(base)]):
            if cand and (self._known_one(cand) or self.is_name(cand) or cand in self.overlay["word"]
                         or cand in self.overlay["slang"] or cand in self.overlay["phrase"]):
                ok = True; break
        self._known_cache[w] = ok
        return ok

    def is_name(self, word):
        k = key_of(word, self.lang).split("'")[0]
        if not k:
            return False
        if k in self.overlay["name"]:
            return True
        return self.q1("SELECT 1 FROM names WHERE key=?", k) is not None

    def name_fa(self, word):
        """Persian spelling of a name from curated / AI / Wiktionary data; None if unknown."""
        k = key_of(word, self.lang).split("'")[0]
        o = self.overlay["name"].get(k)
        if o:
            return o["fa"]
        r = self.q1("SELECT fa, src FROM names WHERE key=?", k)
        if r and r[0] and r[1] in self.TRUSTED_NAME_SRC:
            return r[0]
        return None

    def unknown_words(self, text, skip=()):
        """Tokens that are neither valid words nor known names (skip: extra names, e.g. from «زمینه»)."""
        sk = {key_of(s, self.lang).split("'")[0] for x in skip for s in str(x).split()}
        out = []
        for t in WORD_RE.findall(text or ""):
            self.stats["tokens"] += 1
            k = key_of(t, self.lang).split("'")[0]
            if k in sk or self.known(t):
                continue
            out.append(t)
        self.stats["unknown"] += len(out)
        return out

    def persian(self, word):
        """(Persian, source) for a word or one of its forms; None."""
        if "'" in word.replace("’", "'") and word[:1].isupper():
            return None        # Aliye'nin: a name with a suffix, not a word
        w = low(word.replace("’", "'"), self.lang).split("'")[0]
        o = self.overlay["word"].get(w)
        if o:
            return o["fa"], o["src"]
        cands = [w]
        f = self.form(w)
        if f and f[2]:
            cands.append(f[2])
        if self.lang == "tr":
            st = self._tr_stem_split(w)
            if st and st not in cands:
                cands.append(st)
        for c in cands:
            o = self.overlay["word"].get(c)
            if o:
                return o["fa"], o["src"]
            r = self.q1("SELECT fa, src FROM fa WHERE w=?", c)
            if r and r[0]:
                return r[0], r[1]
        return None

    # ------------------------------------------------------------ phrases / slang / names in text
    def _phrase_index(self):
        """first token -> [(tokens, entry)]; Turkish infinitives (-mak/-mek) match any inflection of the last word."""
        if self._phr is None:
            idx = {}
            rows = [(r[1], {"w": r[0], "fa": r[2], "kind": r[3], "src": r[5]})
                    for r in self.qa("SELECT w, key, fa, kind, gloss, src FROM phrases WHERE fa != ''")]
            rows += list(self.overlay["phrase"].items())
            for k, e in rows:
                toks = k.split()
                if not toks:
                    continue
                stem = None
                if self.lang == "tr" and len(toks) > 1 and re.search(r"m[ae]k$", toks[-1]) and len(toks[-1]) > 4:
                    stem = toks[-1][:-3]
                idx.setdefault(toks[0], {})[k] = (toks, stem, e)    # later rows (overlay) win
            self._phr = idx
        return self._phr

    def phrases_in(self, text):
        toks = key_of(text, self.lang).split()
        idx = self._phrase_index()
        out = {}
        for i, t in enumerate(toks):
            for k, (pt, stem, e) in idx.get(t, {}).items():
                n = len(pt)
                if i + n > len(toks):
                    continue
                seg = toks[i:i + n]
                if seg == pt or (stem and seg[:-1] == pt[:-1] and seg[-1].startswith(stem) and len(seg[-1]) - len(stem) <= 8):
                    if k not in out or out[k]["src"] != "curated":
                        out[k] = e
        # the longest match wins over a phrase inside it ("Allah aşkına" over "Allah")
        keys = sorted(out, key=lambda k: -len(k))
        keep = []
        for k in keys:
            if not any(f" {k} " in f" {kk} " for kk in keep):
                keep.append(k)
        return [out[k] for k in keep]

    def slang_in(self, text):
        """[(source, Persian or '', severity)] for profanity / slang in the line (whole words or short phrases)."""
        toks = key_of(text, self.lang).split()
        res, seen = [], set()
        for n in (3, 2, 1):
            for i in range(len(toks) - n + 1):
                k = " ".join(toks[i:i + n])
                if k in seen:
                    continue
                o = self.overlay["slang"].get(k)
                r = self.q1("SELECT w, fa, severity, src FROM slang WHERE key=?", k)
                if n == 1 and not (o and o["src"] == "curated") and not (r and "ldnoobw" in (r[3] or "")):
                    f = self.form(k)
                    if f and f[0] and f[0] <= 15000:
                        continue    # a common word with a rare slang sense ('baş', 'alet'): not profanity by default
                if o:
                    try: sev = int(o["extra"] or 1)
                    except ValueError: sev = 1
                    res.append((o["w"], o["fa"], sev)); seen.add(k); continue
                if r and (n > 1 or r[2] >= 2 or r[1]):
                    res.append((r[0], r[1] or "", r[2])); seen.add(k)
        # a word inside a longer matched expression ('siktir' in 'siktir git') is not listed again
        keys = [key_of(w, self.lang) for w, _, _ in res]
        return [x for x, k in zip(res, keys) if not any(k != kk and f" {k} " in f" {kk} " for kk in keys)]

    def senses_in(self, text):
        """Curated 'sense' rows matched in the line: a form is a token list; a trailing '*' makes its last token a
        prefix ('yakıp*' matches yakıp, 'sıkt*' matches sıktı / sıktım)."""
        toks = key_of(text, self.lang).split()
        out = []
        for e in self.senses:
            hit = False
            for f in e["forms"]:
                pref = f[-1:] == ["*"]
                ft = f[:-1] if pref else f
                n = len(ft)
                for i in range(len(toks) - n + 1):
                    seg = toks[i:i + n]
                    if seg[:-1] == ft[:-1] and (seg[-1] == ft[-1] or (pref and seg[-1].startswith(ft[-1]))):
                        hit = True; break
                if hit:
                    break
            if hit:
                out.append(e)
        return out

    def name_confusions(self, word):
        """Common Persian words a curated name is often mistranslated as ('Azat' -> عذاب): from the extra column,
        e.g. 'm; not=عذاب,عذابه'."""
        o = self.overlay["name"].get(key_of(word, self.lang).split("'")[0])
        if not o:
            return []
        m = re.search(r"not\s*=\s*([^;]+)", o.get("extra") or "")
        return [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []

    def names_in(self, texts, need_fa=True):
        """[(name as written, Persian)] for capitalized tokens that are known names (sentence starts only when the
        word is not also a common word)."""
        out, seen = [], set()
        for line in texts:
            for m in WORD_RE.finditer(line or ""):
                t = m.group(0)
                if not t[0].isupper():
                    continue
                base = re.split(r"['’]", t)[0]
                k = key_of(base, self.lang)
                if k in seen or len(k) < 2:
                    continue
                start = not line[:m.start()].strip() or re.search(r"[.!?…:\-–—]\s*$", line[:m.start()])
                if start and not self.name_confusions(base):     # a curated name with known confusions is always a name
                    f = self.form(k)
                    if f and f[0] and f[0] <= 3000:
                        continue       # 'Deniz' / 'Can' at a sentence start may just be 'sea' / 'soul'
                fa = self.name_fa(base)
                if fa or (not need_fa and self.is_name(base)):
                    out.append((base, fa or "")); seen.add(k)
        return out

    def glossary(self, lines, names=True, max_words=15):
        """Entries for one translation batch: [(source, Persian, note)]. note: idiom | greeting | proverb | phrase |
        'swear word, severity N' | name | word."""
        text = "\n".join(lines)
        out, seen = [], set()
        def add(a, b, note):
            k = key_of(a, self.lang)
            if b and k not in seen:
                seen.add(k); out.append((a, b, note))
        for w, fa, sev in self.slang_in(text):
            if fa:
                add(w, fa, f"slang/profanity, severity {sev}"); self.stats["slang"] += 1
            else:
                add(w, "(no Persian yet: use a Persian word of the same strength)", f"slang/profanity, severity {sev}")
        for e in self.phrases_in(text):
            if key_of(e["w"], self.lang) not in seen:
                add(e["w"], e["fa"], e["kind"]); self.stats["phrases"] += 1
        for e in self.senses_in(text):
            add(e["w"], e["fa"], "meaning depends on the scene: " + (e["extra"] or "pick the sense the context needs"))
            self.stats["senses"] = self.stats.get("senses", 0) + 1
        if names:
            for a, b in self.names_in(lines):
                add(a, b, "name"); self.stats["names"] += 1
        nw = 0
        phrase_keys = " ".join(key_of(a, self.lang) for a, _, _ in out)
        for t in dict.fromkeys(WORD_RE.findall(text)):
            if nw >= max_words:
                break
            w = low(t, self.lang).split("'")[0]
            if len(w) < 4 or w in phrase_keys.split() or (t[0].isupper() and self.is_name(t)):
                continue
            f = self.form(w)
            if f and f[0] and f[0] <= 2500:
                continue       # common words need no hint
            p = self.persian(w)
            if p:
                add(t, p[0].split("، ")[0] if p[1] == "pivot-en" else p[0], "word"); nw += 1; self.stats["words"] += 1
        self.stats["glossary_batches"] += 1
        return out

    def hotwords(self, context, limit=30):
        """Names for whisper hotwords: the Latin side of «A = B» pairs and capitalized known names in «زمینه»."""
        names = []
        for part in re.split(r"[\n,،;؛]", context or ""):
            if "=" in part:
                a = part.split("=", 1)[0].strip(" :-")
                if a and re.search(r"[A-Za-zÀ-ÿĞğİıŞşÇçÖöÜü]", a) and len(a) < 40:
                    names.append(a)
        for t in WORD_RE.findall(context or ""):
            if t[0].isupper() and re.match(r"[A-Za-zÀ-ÿĞğİıŞşÇçÖöÜü]", t) and self.is_name(re.split(r"['’]", t)[0]):
                names.append(re.split(r"['’]", t)[0])
        return list(dict.fromkeys(names))[:limit]

    def report_stats(self):
        return dict(self.stats)

def hits_line(st, f=lambda x: str(x)):
    """One Persian line for «گزارش»: what the lexicon gave the translator and the speech check."""
    g = lambda k: f(int(st.get(k, 0) or 0))
    s = (f"📚 واژه‌نامه: {g('phrases')} اصطلاح/احوال‌پرسی، {g('slang')} عامیانه/فحش، {g('names')} نام، "
         f"{g('words')} واژه به مترجم داده شد")
    if st.get("doubtful_cues"):
        s += f"؛ {g('doubtful_cues')} خط با واژه‌ی ناشناخته به داوری هوش مصنوعی رفت"
    if st.get("names_enforced"):
        s += f"؛ املای {g('names_enforced')} نام یکدست شد"
    return s
