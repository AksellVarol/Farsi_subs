"""Build lexicon/<lang>.db.gz (tr, en, es) from the raw sources in a source dir (not in the repo, see lexicon/README.md).
usage: build_lexicon.py <srcdir> <outdir> [curated_dir]
Tables (one SQLite file per language):
  forms(w, rank, freq, lemma, src)   every valid word form (lowercase); rank/freq for the FrequencyWords top 100k
                                     src bits: 1 Hunspell, 2 Wiktionary, 4 frequency top list
  fa(w, fa, pos, gloss, src)         lemma (lowercase) -> Persian; src wikt (direct translation) | wikt-rev
                                     (Persian Wiktionary entry glossed with this English word) | pivot-en (gloss -> English -> Persian)
  phrases(w, key, fa, kind, gloss, src, score)   idioms / greetings / proverbs / phrases
  slang(w, key, severity, fa, gloss, src)       1 slang, 2 derogatory/offensive, 3 vulgar/slur/swear word
  names(w, key, fa, gender, kind, src)          given names (and other proper names from Wiktionary)
  stems(stem, flags) / sfx(suffix, flag)        Turkish only: Hunspell tr_TR stems + suffix rules (exact check)
  meta(k, v)
"""
import gzip, json, os, re, shutil, sqlite3, sys, unicodedata

SRC, OUT = sys.argv[1], sys.argv[2]
CUR = sys.argv[3] if len(sys.argv) > 3 else None
os.makedirs(OUT, exist_ok=True)
WORD = re.compile(r"^[^\W\d_]+(?:['’][^\W\d_]+)?$")
HARAKAT = re.compile("[\u064B-\u065F\u0670\u0640]")

def low(w, lang):
    if lang == "tr":
        w = w.replace("I", "ı").replace("İ", "i")
    return w.lower()

def key_of(t, lang):
    t = low(t, lang).replace("’", "'")
    t = re.sub(r"[^\w\s']|_", " ", t)
    return " ".join(t.split())

def fa_clean(s):
    s = HARAKAT.sub("", s or "").replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه").strip()
    return s if re.search(r"[\u0600-\u06FF]", s) and not re.search(r"[A-Za-z]", s) else ""

def gloss_terms(g):
    """'pregnant (carrying developing offspring), with child; to go' -> ['pregnant', 'with child', 'go']"""
    g = re.sub(r"\([^)]*\)|\[[^\]]*\]|“[^”]*”|\"[^\"]*\"", " ", g or "")
    g = g.split(":")[-1] if ":" in g and len(g.split(":")[-1].strip()) > 1 else g
    out = []
    for part in re.split(r"[,;/]| or ", g):
        p = part.strip().strip(".!?").lower()
        p = re.sub(r"^(to |a |an |the |one's |someone's |something )", "", p).strip()
        if p and len(p.split()) <= 3 and not re.search(r"\d", p):
            out.append(p)
    return out

def jl(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                yield json.loads(line)
            except Exception:
                pass

def freq_list(lang, n=100000):
    out = []
    for line in open(os.path.join(SRC, f"{lang}_full.txt"), encoding="utf-8"):
        p = line.split()
        if len(p) != 2 or not WORD.match(p[0]):
            continue
        out.append((low(p[0], lang), int(p[1])))
        if len(out) >= n:
            break
    return out

# ---------------------------------------------------------------- English -> Persian (shared pivot)
def english_persian():
    """english term -> [persian, ...] (direct translation tables first, then reverse from Persian entries)."""
    direct, rev = {}, {}
    for e in jl(os.path.join(SRC, "kc_en.jsonl")):
        if "fa" in e:
            k = e["w"].lower()
            for t in e["fa"]:
                f = fa_clean(t["w"])
                if f and f not in direct.setdefault(k, []):
                    direct[k].append(f)
    for e in jl(os.path.join(SRC, "kc_fa.jsonl")):
        f = fa_clean(e["w"])
        if not f or e["p"] in ("character", "symbol", "suffix", "prefix"):
            continue
        for s in e["s"][:3]:
            if any(t in s["t"] for t in ("form-of", "alt-of", "obsolete", "archaic", "Judeo-Persian", "Classical-Persian", "Dari", "Tajik")):
                continue
            if re.search(r"spelling of|form of|alternative|plural of|abbreviation|Classical Persian|Dari|Tajik", s["g"]):
                continue
            for term in gloss_terms(s["g"])[:4]:
                if f not in rev.setdefault(term, []):
                    rev[term].append(f)
    return direct, rev

def pivot(glosses, direct, rev, maxn=3):
    out, terms = [], []
    for g in glosses[:3]:
        terms += gloss_terms(g)[:3]
    for t in terms:      # the first English term that has Persian decides (later terms are often other senses)
        for f in direct.get(t, [])[:2] + rev.get(t, [])[:1]:
            if f not in out:
                out.append(f)
        if out:
            break
    return out[:maxn], terms[:4]

# ---------------------------------------------------------------- per language
SLANG_SEV = {"vulgar": 3, "slur": 3, "ethnic": 3, "offensive": 2, "derogatory": 2, "slang": 1}
PHRASE_POS = {"phrase", "proverb", "prep_phrase", "intj"}

def build(lang, direct, rev):
    db_path = os.path.join(OUT, f"{lang}.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    db = sqlite3.connect(db_path)
    db.execute("PRAGMA journal_mode=OFF"); db.execute("PRAGMA synchronous=OFF")
    db.executescript("""
    CREATE TABLE forms(w TEXT PRIMARY KEY, rank INT, freq INT, lemma TEXT, src INT) WITHOUT ROWID;
    CREATE TABLE fa(w TEXT PRIMARY KEY, fa TEXT, pos TEXT, gloss TEXT, src TEXT) WITHOUT ROWID;
    CREATE TABLE phrases(w TEXT, key TEXT PRIMARY KEY, fa TEXT, kind TEXT, gloss TEXT, src TEXT, score INT) WITHOUT ROWID;
    CREATE TABLE slang(w TEXT, key TEXT PRIMARY KEY, severity INT, fa TEXT, gloss TEXT, src TEXT) WITHOUT ROWID;
    CREATE TABLE names(w TEXT, key TEXT PRIMARY KEY, fa TEXT, gender TEXT, kind TEXT, src TEXT) WITHOUT ROWID;
    CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
    """)
    forms = {}          # w -> [rank, freq, lemma, src]
    def addf(w, src, lemma=None):
        w = low(w, lang)
        if not WORD.match(w):
            return
        r = forms.get(w)
        if r is None:
            forms[w] = [None, None, lemma, src]
        else:
            r[3] |= src
            if lemma and not r[2]:
                r[2] = lemma
    # frequency
    fl = freq_list(lang)
    for i, (w, c) in enumerate(fl, 1):
        r = forms.setdefault(w, [None, None, None, 0])
        if r[0] is None:            # 'Deniz' and 'deniz' both lowercase to one form: keep the first (most frequent)
            r[0], r[1] = i, c
        else:
            r[1] += c
        r[3] |= 4
    # hunspell
    if lang in ("en", "es"):
        for line in open(os.path.join(SRC, f"hs_{lang}.txt"), encoding="utf-8"):
            addf(line.strip(), 1)
    else:
        stems = {}
        it = open(os.path.join(SRC, "tr_TR.dic"), encoding="utf-8"); next(it)
        for line in it:
            w, _, f = line.strip().partition("/")
            if w:
                stems[low(w, "tr")] = sorted({int(x) for x in f.split(",") if x}) if f else []
        db.execute("CREATE TABLE stems(stem TEXT PRIMARY KEY, flags BLOB) WITHOUT ROWID")
        db.execute("CREATE TABLE sfx(suffix TEXT PRIMARY KEY, flag INT) WITHOUT ROWID")
        def enc(fl):
            b, prev = bytearray(), 0
            for x in fl:
                d = x - prev; prev = x
                while True:
                    byte = d & 0x7F; d >>= 7
                    b.append(byte | (0x80 if d else 0))
                    if not d: break
            return bytes(b)
        db.executemany("INSERT OR REPLACE INTO stems VALUES(?,?)", ((s, enc(f)) for s, f in stems.items()))
        sfx = {}
        for line in open(os.path.join(SRC, "tr_TR.aff"), encoding="utf-8", errors="ignore"):
            p = line.split()
            if len(p) >= 4 and p[0] == "SFX" and not (len(p) == 4 and p[3].isdigit()):
                add = p[3].split("/")[0]
                sfx.setdefault("" if add == "0" else low(add, "tr"), int(p[1]))
        db.executemany("INSERT OR REPLACE INTO sfx VALUES(?,?)", sfx.items())
        for s in stems:
            if len(s) > 1:
                addf(s, 1)
    # wiktionary
    kc = os.path.join(SRC, f"kc_{lang}.jsonl")
    fa_rows, phrases, slang, names = {}, {}, {}, {}
    gender_of = lambda cats: ("m" if any("male given" in c and "female" not in c for c in cats) else
                              "f" if any("female given" in c for c in cats) else
                              "u" if any("unisex" in c for c in cats) else "")
    LN = {"tr": "Turkish", "en": "English", "es": "Spanish"}[lang]
    for e in jl(kc):
        w, pos = e["w"], e["p"]
        if not w or pos in ("character", "symbol"):
            continue
        cats = set(e.get("c", []))
        for s in e["s"]:
            cats |= set(s["c"])
        cats = {c for c in cats if c.startswith(LN + " ")}
        multi = " " in w.strip()
        senses = [s for s in e["s"] if "form-of" not in s["t"] and "alt-of" not in s["t"]]
        if not multi and pos not in ("suffix", "prefix", "name"):
            lem = low(w, lang)
            addf(w, 2, lem)
            for f in e.get("f", []):
                if "'" not in f and "’" not in f:
                    addf(f, 2, lem)
        # names
        given = any("given names" in c for c in cats)
        if (pos == "name" or given) and not multi:
            gen = gender_of(cats)
            kind = "given" if given else "proper"
            k = key_of(w, lang)
            if k and (k not in names or kind == "given"):
                fa_ = [fa_clean(t["w"]) for t in e.get("fa", [])]
                fa_ = next((x for x in fa_ if x), "")
                names[k] = [w, fa_, gen, kind, "wikt" if fa_ else ""]
            if pos == "name":
                continue
        glosses = [s["g"] for s in senses if s["g"]]
        if not glosses:
            continue
        # slang / profanity
        sev, sg = 0, ""
        for s in senses:
            sv = max([SLANG_SEV.get(t, 0) for t in s["t"]] + [3 if any("swear words" in c for c in s["c"]) else 0])
            if sv > sev:
                sev, sg = sv, s["g"]
        if any("swear words" in c for c in cats):
            sev = max(sev, 3); sg = sg or glosses[0]
        # Persian for the lemma
        direct_fa = [fa_clean(t["w"]) for t in e.get("fa", [])]
        direct_fa = [x for i, x in enumerate(direct_fa) if x and x not in direct_fa[:i]][:3]
        if lang == "en":
            piv, terms = [], []
            if not direct_fa:   # English word with no translation table: Persian entries glossed with this word
                piv = rev.get(w.lower(), [])[:3]
        else:
            piv, terms = pivot(glosses, direct, rev)
        fa_ = direct_fa or piv
        src = "wikt" if direct_fa else ("wikt-rev" if lang == "en" and piv else ("pivot-en" if piv else ""))
        g = glosses[0][:120]
        is_phrase = multi and (pos in PHRASE_POS or any(t in ("idiomatic",) for s in senses for t in s["t"])
                               or any(k in c for c in cats for k in ("proverbs", "greetings", "catchphrases", "idioms")))
        if is_phrase:
            kind = ("greeting" if any("greetings" in c for c in cats) else "proverb" if pos == "proverb" or any("proverbs" in c for c in cats)
                    else "idiom" if any("idiomatic" in s["t"] for s in senses) else "phrase")
            k = key_of(w, lang)
            if src == "pivot-en" and len(gloss_terms(glosses[0])) != 1:
                fa_, src = [], ""      # a phrase glossed with a sentence: a pivot word would be wrong
            if k and k not in phrases:
                phrases[k] = [w, "، ".join(fa_[:2]), kind, g, src if fa_ else "", 0]
        elif multi:
            if pos == "intj" and key_of(w, lang) not in phrases:
                k = key_of(w, lang); phrases[k] = [w, "، ".join(fa_[:2]), "phrase", g, src if fa_ else "", 0]
            continue
        if sev and not multi or sev and is_phrase:
            k = key_of(w, lang)
            if k not in slang or slang[k][1] < sev:
                slang[k] = [w, sev, "", sg[:120], "wikt"]
        if not multi and pos not in ("suffix", "prefix"):
            lem = low(w, lang)
            if fa_ and (lem not in fa_rows or (src == "wikt" and fa_rows[lem][3] != "wikt")):
                fa_rows[lem] = ["، ".join(fa_), pos, g, src]
            elif lem not in fa_rows:
                fa_rows[lem] = ["", pos, g, ""]
    # LDNOOBW: every listed word is profanity (severity 3 unless Wiktionary says less and the word is mild)
    for line in open(os.path.join(SRC, f"ldnoobw_{lang}.txt"), encoding="utf-8"):
        w = line.strip()
        if not w or w.startswith("#"):
            continue
        k = key_of(w, lang)
        if k in slang:
            slang[k][4] += "+ldnoobw"; slang[k][1] = max(slang[k][1], 2)
        else:
            slang[k] = [w, 3, "", "", "ldnoobw"]
        if " " not in k:
            addf(k, 2)
    # phrase score: how common its words are (lower rank sum = more common in subtitles)
    rank = {w: r[0] for w, r in forms.items() if r[0]}
    for k, p in phrases.items():
        toks = k.split()
        rs = [rank.get(t, 200000) for t in toks]
        p[5] = int(sum(rs) / len(rs))
    # keep the files small: lemmas without Persian only when common, proper names only given names or common ones
    fa_rows = {w: r for w, r in fa_rows.items() if r[0] or w in rank}
    names = {k: n for k, n in names.items() if n[3] == "given" or n[1] or k in rank}
    # curated rows (hand-written, win over everything) are loaded at runtime from lexicon/curated/*.tsv
    db.executemany("INSERT OR REPLACE INTO forms VALUES(?,?,?,?,?)", ((w, *r) for w, r in forms.items()))
    db.executemany("INSERT OR REPLACE INTO fa VALUES(?,?,?,?,?)", ((w, *r) for w, r in fa_rows.items()))
    db.executemany("INSERT OR REPLACE INTO phrases VALUES(?,?,?,?,?,?,?)", ((p[0], k, *p[1:]) for k, p in phrases.items()))
    db.executemany("INSERT OR REPLACE INTO slang VALUES(?,?,?,?,?,?)", ((s[0], k, *s[1:]) for k, s in slang.items()))
    db.executemany("INSERT OR REPLACE INTO names VALUES(?,?,?,?,?,?)", ((n[0], k, *n[1:]) for k, n in names.items()))
    st = {"forms": len(forms), "top_freq": len(fl), "fa_lemmas": sum(1 for r in fa_rows.values() if r[0]),
          "lemmas": len(fa_rows), "phrases": len(phrases), "phrases_fa": sum(1 for p in phrases.values() if p[1]),
          "slang": len(slang), "names": len(names), "given_names": sum(1 for n in names.values() if n[3] == "given"),
          "names_fa": sum(1 for n in names.values() if n[1])}
    db.executemany("INSERT INTO meta VALUES(?,?)", [("lang", lang), ("stats", json.dumps(st))])
    db.execute("CREATE INDEX fa_src ON fa(src)")
    db.commit(); db.execute("VACUUM"); db.close()
    with open(db_path, "rb") as f, gzip.open(db_path + ".gz", "wb", 9) as g:
        shutil.copyfileobj(f, g)
    st["db_bytes"] = os.path.getsize(db_path); st["gz_bytes"] = os.path.getsize(db_path + ".gz")
    print(lang, json.dumps(st), flush=True)
    return st

if __name__ == "__main__":
    langs = (os.environ.get("LANGS") or "tr,en,es").split(",")
    import pickle
    cache = os.path.join(os.environ.get("TMPDIR", "/tmp"), "en_fa_pivot.pkl")
    if os.path.exists(cache):
        direct, rev = pickle.load(open(cache, "rb"))
    else:
        direct, rev = english_persian(); pickle.dump((direct, rev), open(cache, "wb"))
    print("english->persian:", len(direct), "direct,", len(rev), "reverse", flush=True)
    stats = {l: build(l, direct, rev) for l in langs}
    json.dump(stats, open(os.path.join(OUT, "build_stats.json"), "w"), indent=1)
