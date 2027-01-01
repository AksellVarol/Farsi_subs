"""Fill missing Persian in the lexicon with the bot's AI chain (subs_lib.Translator providers, repo secrets).
Targets per language: the top N word forms of the frequency list without a direct Wiktionary/curated Persian
(rough English-pivot ones are redone too), idioms/greetings/proverbs, slang/profanity and given names without Persian.
Results are appended to lexicon/llm/<lang>.tsv (kind<TAB>source<TAB>Persian<TAB>extra, source = llm) and committed
every few minutes when LEXICON_COMMIT=1 (lexicon-fill.yml). Re-running continues where it stopped.
--retry-skips: ask again for the rows in lexicon/llm/<lang>.skip (the AI gave up on them). A row is filled only when the
answer is confident (see decide()): two different models agree, or a strong model answers and no other model contradicts.
Filled rows move to <lang>.tsv (and leave .skip); the rest stay in .skip and are listed in <lang>.retried (tagged with the
pass number) so the next chained run of the same pass does not ask again. Models may answer '?' (not sure): that is never filled.
Passes (lexicon/llm/retry-passes.retried, append-only, union-merged like every .retried): when every .skip row was asked in
the current pass and that pass filled at least one row, the next --retry-skips run starts a new pass and asks them all again;
a full pass with no new fill (or MAX_PASSES passes) means the uncertain rows are done (tools/lexicon_chain.py stops the chain).
usage: lexicon_fill.py [--langs tr,en,es] [--words 40000] [--seconds 19000] [--workers 3] [--dry] [--retry-skips]"""
import argparse, json, os, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import lexicon as X, subs_lib as L

WORDS = 40000     # top N word forms per language to give Persian (Ali 2027-01-01: 25k -> 40k; chain, workflow, export use it)

LN = {"tr": "Turkish", "en": "English", "es": "Spanish"}
ROOT = X.ROOT
LOCK = threading.Lock()
WAIT = threading.Lock()     # one worker waits out a rate limit; writing results never waits for it
log = lambda *a: print(*a, flush=True)

def done_keys(lang):
    out = set()
    for path in (os.path.join(ROOT, "llm", f"{lang}.tsv"), os.path.join(ROOT, "curated", f"{lang}.tsv")):
        for kind, src, fa, extra in X._read_tsv(path):
            cat = "word" if kind == "word" else "name" if kind == "name" else "slang" if kind == "slang" else "phrase"
            out.add((cat, X.key_of(src, lang)))
    # rows the AI could not answer are kept as kind 'skip-<cat>' so a re-run does not ask again
    try:
        for line in open(os.path.join(ROOT, "llm", f"{lang}.skip"), encoding="utf-8"):
            p = line.rstrip("\n").split("\t")
            if len(p) == 2: out.add((p[0], p[1]))
    except FileNotFoundError:
        pass
    return out

def targets(lang, n_words):
    lx = X.Lexicon(lang)
    done = done_keys(lang)
    T = {"word": [], "phrase": [], "slang": [], "name": []}
    names = {r[0] for r in lx.qa("SELECT key FROM names")}
    for w, rank, lemma in lx.qa("SELECT w, rank, lemma FROM forms WHERE rank IS NOT NULL AND rank <= ? ORDER BY rank", n_words):
        if ("word", w) in done or len(w) < 2:
            continue
        p = lx.persian(w)
        if p and p[1] in ("wikt", "curated", "llm"):
            continue
        if w in names and not (p or lemma):
            continue           # a name that is not also a word: handled as a name
        g = lx.q1("SELECT gloss FROM fa WHERE w=?", lemma or w)
        T["word"].append({"src": w, "hint": (g[0] if g else "")[:80]})
    for w, k, fa, kind, gloss, src, score in lx.qa("SELECT w, key, fa, kind, gloss, src, score FROM phrases ORDER BY score"):
        if ("phrase", k) in done or (fa and src != "pivot-en"):
            continue
        T["phrase"].append({"src": w, "kind": kind, "hint": (gloss or "")[:100], "score": score})
    cap = {"tr": 600, "en": 1500, "es": 1500}[lang]      # total for the whole lexicon (best-scored phrases first),
    have = sum(1 for c, _ in done if c == "phrase")      # not per run: nonstop runs must still end
    T["phrase"] = T["phrase"][:max(0, cap - have)]
    rank = lambda k: (lx.form(k) or (None,))[0]
    for w, k, sev, fa, gloss in lx.qa("SELECT w, key, severity, fa, gloss FROM slang ORDER BY severity DESC"):
        if ("slang", k) in done or fa:
            continue
        r = rank(k.split()[0]) if k else None
        if lang == "en" and not (sev >= 2 and (r or 10**6) <= 60000 or sev == 1 and (r or 10**6) <= 15000 or " " in k and sev >= 2):
            continue           # English Wiktionary has ~17k slang senses: keep the ones subtitles meet
        T["slang"].append({"src": w, "severity": sev, "hint": (gloss or "")[:100]})
    for w, k, fa, gender, kind, src in lx.qa("SELECT w, key, fa, gender, kind, src FROM names WHERE kind='given'"):
        if ("name", k) in done or (fa and src in X.Lexicon.TRUSTED_NAME_SRC):
            continue
        if lang == "en" and (rank(k) or 10**6) > 100000:
            continue           # 10k English given names: the ones that occur in subtitles
        T["name"].append({"src": w, "gender": gender, "fa": fa})
    return T

def prompt(lang, kind, items):
    ln = LN[lang]
    rows = [{"id": str(i), **{k: v for k, v in it.items() if k in ("src", "hint", "severity", "gender", "kind") and v not in ("", None)}}
            for i, it in enumerate(items)]
    head = ("You write a Persian (Farsi) dictionary for film/TV subtitle translators in Iran. Use natural spoken "
            "Iranian Persian as in good dubbing (محاوره‌ای), not bookish Persian, not Dari/Tajik. ")
    if kind == "word":
        task = (f"For every {ln} word form give its usual Persian equivalent as it would be said in film dialogue. "
                "Keep the meaning of the inflection (Turkish 'geliyorum' = 'دارم میام', 'evdeyim' = 'خونه‌ام'; Spanish "
                "'vámonos' = 'بریم'). Up to 3 alternatives separated by ' / ' when the word has clearly different senses. "
                "'hint' is an English gloss of the lemma (may be another sense). If the form is only a proper name, "
                "answer 'NAME: <Persian spelling>'. If it is not a real word of the language, answer ''.")
    elif kind == "phrase":
        task = (f"For every {ln} idiom, greeting, proverb or fixed phrase give the natural Persian expression a "
                "subtitle would use (the equivalent idiom/saying when Persian has one, e.g. Turkish 'Hayırlı olsun' = "
                "'مبارک باشه', 'İyi akşamlar' = 'عصر بخیر', 'Allah aşkına' = 'تو رو خدا'; never a literal word-by-word "
                "translation). For a verb idiom give it in the same neutral form. 'hint' is an English explanation.")
    elif kind == "slang":
        task = (f"For every {ln} slang word, insult or swear word give the Persian word or phrase with the SAME register "
                "and strength, as people really say it (severity 3 = strong vulgar swear word or slur -> an equally "
                "strong Persian one, e.g. جنده، کونی، حرومزاده، گاییدن، کس‌کش; severity 2 = rude/insulting -> عوضی، "
                "بی‌شرف، احمق ...; severity 1 = casual slang -> casual Persian slang). Never censor, soften or explain. "
                "Up to 2 alternatives separated by ' / '. 'hint' is an English gloss.")
    else:
        task = (f"For every {ln} given name give the Persian spelling Iranian subtitles use for a character of that "
                "language. Names of Arabic or Persian origin keep their Persian/Arabic spelling (Turkish Aliye = عالیه, "
                "Enver = انور, Ahmet = احمد, Hatice = خدیجه, Pakize = پاکیزه); other names are written by their "
                "pronunciation in that language (Turkish Cihan = جیهان, Burak = بوراک, Spanish Jorge = خورخه, English "
                "Michael = مایکل). One spelling per name.")
    return (head + task + "\nReturn ONLY a JSON object mapping every id to its Persian text, for exactly these ids: "
            + json.dumps([r["id"] for r in rows]) + "\n\nItems:\n" + json.dumps(rows, ensure_ascii=False))

def parse(txt, n):
    txt = (txt or "").strip()
    js = json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
    if not isinstance(js, dict):
        raise ValueError("not an object")
    out = {}
    for i in range(n):
        v = js.get(str(i))
        if isinstance(v, str):
            out[i] = " ".join(v.replace("\t", " ").split())
    if len(out) < max(1, n // 2):
        raise ValueError(f"only {len(out)}/{n} ids answered")
    return out

def persian_ok(s):
    import re
    return bool(re.search(r"[\u0600-\u06FF]", s)) and not re.search(r"[A-Za-z]{3,}", s.replace("NAME:", ""))

class Writer:
    def __init__(self):
        os.makedirs(os.path.join(ROOT, "llm"), exist_ok=True)
        self.n = 0; self.last_commit = time.time()

    def add(self, lang, rows, skips):
        with LOCK:
            path = os.path.join(ROOT, "llm", f"{lang}.tsv")
            new = not os.path.exists(path)
            with open(path, "a", encoding="utf-8") as f:
                if new:
                    f.write("# AI-filled Persian (lexicon-fill.yml, source = llm). kind<TAB>source<TAB>Persian<TAB>extra\n")
                for r in rows:
                    f.write("\t".join(r) + "\n")
            if skips:
                with open(os.path.join(ROOT, "llm", f"{lang}.skip"), "a", encoding="utf-8") as f:
                    for s in skips:
                        f.write("\t".join(s) + "\n")
            self.n += len(rows)
            if os.environ.get("LEXICON_COMMIT") == "1" and time.time() - self.last_commit > 600:
                commit(f"lexicon: AI-filled Persian (+{self.n} rows so far)"); self.last_commit = time.time()

def commit(msg):
    """Commit lexicon/llm on top of the latest origin/main as a row-level merge (tools/lexicon_merge.py): the remote
    rows are unioned with ours, so a commit never has fewer rows than main and never overwrites another copy's rows.
    Built with git plumbing on a private index, so the working tree keeps running; retried on non-fast-forward."""
    import lexicon_merge as M
    repo = os.path.join(ROOT, "..")
    g = lambda *a, **k: subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, **k)
    idx = os.path.join(repo, ".git", "lexicon-fill.index")
    env = {**os.environ, "GIT_INDEX_FILE": idx}
    for attempt in range(6):
        if g("fetch", "-q", "origin", "main").returncode:
            time.sleep(10 * (attempt + 1)); continue
        g("read-tree", "origin/main", env=env)
        remote = set(g("ls-tree", "--name-only", "origin/main", "lexicon/llm/").stdout.split())
        local = {f"lexicon/llm/{f}" for f in os.listdir(os.path.join(ROOT, "llm"))
                 if f.endswith((".tsv", ".skip", ".retried", ".revoke", ".rechecked"))}
        changed = False
        filled = {}      # lang -> (cat, key) of the merged .tsv: a .skip line for a filled row is dropped (moved)
        for f in sorted(remote | local, key=lambda f: (not f.endswith(".tsv"), f)):   # .tsv first
            r = g("show", f"origin/main:{f}").stdout if f in remote else ""
            p = os.path.join(repo, f)
            l = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
            m = M.merge_texts([r, l], f)
            if f.endswith(".tsv"):
                filled[M._lang(f)] = M.filled_cats(m, f)
            elif f.endswith(".skip"):
                m = M.drop_filled(m, filled.get(M._lang(f), set()))
            need = M.keys(r, f)
            if f.endswith(".skip"):       # a skip line whose row is in the .tsv now moved there; every other must stay
                moved = filled.get(M._lang(f), set())
                need = {k for k in need if tuple(k.split("\t")[:2]) not in moved}
            if not need <= M.keys(m, f):
                log("merge would drop remote rows; not committing", f); return False
            if m != l:
                open(p, "w", encoding="utf-8").write(m)    # take the other copy's rows into ours too
            if m != r:
                sha = g("hash-object", "-w", f).stdout.strip()
                g("update-index", "--add", "--cacheinfo", f"100644,{sha},{f}", env=env); changed = True
        if not changed:
            log("nothing new to commit"); return True
        tree = g("write-tree", env=env).stdout.strip()
        c = g("commit-tree", tree, "-p", "origin/main", "-m", msg).stdout.strip()
        if c and g("push", "-q", "origin", f"{c}:refs/heads/main").returncode == 0:
            log("pushed:", msg, c[:7]); return True
        log(f"push rejected (main moved?), merging again ({attempt + 1})"); time.sleep(5 * (attempt + 1))
    log("push failed"); return False

def run(lang, T, tr, W, deadline, workers):
    size = {"word": 120, "phrase": 50, "slang": 60, "name": 120}
    jobs = []
    for kind in ("name", "phrase", "slang", "word"):
        items = T[kind]
        jobs += [(kind, items[k:k + size[kind]]) for k in range(0, len(items), size[kind])]
    stats = {"rows": 0, "asked": 0, "failed_batches": 0}

    def one(job):
        kind, items = job
        ans = None
        for attempt in range(6):
            if time.time() > deadline:
                return
            with WAIT:
                if tr.all_gone():
                    # every model is out of credit / has a bad key / used up its daily quota: nothing to wait for
                    log("  no AI model left for this run (all dropped)"); return
                if not tr.providers():
                    # every usable model is rate-limited (429/503): wait, then bring back the rate-limited ones only
                    # (models dropped for no credit / bad key / daily quota stay dropped for the whole run)
                    log(f"  all providers rate-limited; waiting {60 * (attempt + 1)}s")
                    time.sleep(60 * (attempt + 1))
                    tr.restore_cooled()
            try:
                ans = tr.ask(prompt(lang, kind, items), lambda t: parse(t, len(items)), what=f"{lang}:{kind}")
                break
            except Exception as e:
                log(f"  {lang}:{kind} batch attempt {attempt + 1} failed: {str(e)[:150]}")
                time.sleep(20 * (attempt + 1))
        if ans is None:
            stats["failed_batches"] += 1; return
        rows, skips = [], []
        for i, it in enumerate(items):
            fa = ans.get(i, "")
            k = X.key_of(it["src"], lang)
            if kind == "word" and fa.startswith("NAME:"):
                fa = fa[5:].strip()
                if persian_ok(fa):
                    rows.append(("name", it["src"].capitalize() if lang != "tr" else it["src"][:1].replace("i", "İ").upper() + it["src"][1:], fa, ""))
                skips.append(("word", k)); continue
            if not fa or not persian_ok(fa):
                skips.append((kind, k)); continue
            if kind == "word":
                rows.append(("word", it["src"], fa, "llm"))
            elif kind == "phrase":
                rows.append((it.get("kind") or "phrase", it["src"], fa, "llm"))
            elif kind == "slang":
                rows.append(("slang", it["src"], fa, str(it["severity"])))
            else:
                rows.append(("name", it["src"], fa, it.get("gender") or ""))
        W.add(lang, rows, skips)
        stats["rows"] += len(rows); stats["asked"] += len(items)
        log(f"  {lang}:{kind} +{len(rows)}/{len(items)} (total {stats['rows']})")
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, jobs))
    return stats

# ---------------------------------------------------------------- retry of the rows the AI gave up on (--retry-skips)
import re
STRONG = {("gemini", "*"), ("cf", "@cf/google/gemma-4-26b-a4b-it")}
ABSTAIN = ("If you are not confident about an item (you do not know the word, or are unsure of its meaning), answer "
           "'?' for it. Never guess: '?' is better than a wrong Persian.")

def strong(pm):
    """Gemini, or gemma-4-26b on any provider (Cloudflare, OpenRouter :free): same weights, same strength."""
    return (pm[0], "*") in STRONG or tuple(pm) in STRONG or family(pm) == "gemma-4-26b-a4b-it"

def family(pm):
    """Same weights served by two providers count as one model (Groq and Cloudflare qwen3.8-27b)."""
    m = pm[1].lower().split("/")[-1].replace(":free", "")
    m = re.sub(r"-free$", "", m)                 # Orca/BazaarLink free tiers: ...-flash-free = the same weights
    m = re.sub(r"-\d{4}$", "", m)                # dated snapshot: deepseek-v4.1-flash-1017 = deepseek-v4.1-flash
    if m == "deepseek-flash":                    # BazaarLink deepseek-flash-free: served by v4(.1)-flash
        m = "deepseek-v4.1-flash"
    return "gemini" if pm[0] == "gemini" else m

def fa_norm(s):
    import re
    s = s.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("ۀ", "ه").replace("ة", "ه")
    s = s.replace("أ", "ا").replace("إ", "ا").replace("ٱ", "ا")
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"[\u064B-\u065F\u0670\u0640\u200c\u200d\u200e\u200f\s.,،؛;:!?؟«»\"'…-]", "", s)
    return s

def alts(ans, kind="word"):
    """A model's answer -> (is_name, set of normalized alternatives), or None when it abstained / is not Persian."""
    import re
    a = (ans or "").strip()
    is_name = a.startswith("NAME:")
    if is_name:
        a = a[5:].strip()
    if not a or a.strip("?؟ ") == "" or not persian_ok(a):
        return None
    parts = re.split(r"\s*[/|؛;]\s*" + (r"|\s*[,،]\s*" if kind != "phrase" else ""), a)
    out = {fa_norm(x) for x in parts if fa_norm(x)}
    return (is_name, frozenset(out)) if out else None

_LAT = [("sh", "S"), ("ch", "C"), ("kh", "x"), ("th", "t"), ("ph", "f"), ("ş", "S"), ("ç", "C"), ("ğ", ""), ("c", "j"),
        ("q", "k"), ("x", "ks"), ("w", ""), ("v", ""), ("y", ""), ("j", "j")]
_FA = {"ب": "b", "پ": "p", "ت": "t", "ط": "t", "ث": "s", "س": "s", "ص": "s", "ج": "j", "چ": "C", "ح": "h", "ه": "h",
       "خ": "x", "د": "d", "ذ": "z", "ز": "z", "ض": "z", "ظ": "z", "ر": "r", "ژ": "Z", "ش": "S", "غ": "g", "ق": "k",
       "ف": "f", "ک": "k", "گ": "g", "ل": "l", "م": "m", "ن": "n"}

def sounds_like(src, fa):
    """True when the Persian is just the source written in Persian letters (consonant skeletons match), e.g. te = تی."""
    a = src.lower()
    for x, y in _LAT:
        a = a.replace(x, y)
    a = "".join(ch for ch in a if ch in "bptsjChxdzrZSgkflmnkx")
    b = "".join(_FA.get(ch, "") for ch in fa_norm(fa))
    return a == b

NEED3_LANGS = ("tr", "es")   # Ali 2026-12-31: Turkish/Spanish forms their dictionary does not know need three models
SHORT = 3        # word forms this short are mostly fragments/typos: stricter rule

def decide(answers, kind="word", src="", need=2):
    """src: the source form (short word forms need a strong model among the agreeing ones; spellings are no answer).
    answers: [((provider, model), raw answer)] from different models, strongest first not required.
    Returns (Persian, [models that agree]) when confident, else None. Confident = two different models give overlapping
    alternatives (same NAME/word type), or exactly one model answered, it is strong (Gemini / Cloudflare gemma-4-26b),
    and at least one other model looked at it and abstained (did not contradict). Any other answer = not confident.
    need=3 (a form the language's dictionary does not know, Ali 2026-12-31): only three different models with
    overlapping alternatives count; a strong model alone never does."""
    short = kind == "word" and 0 < len(src) <= SHORT
    seen, got = set(), []
    for pm, raw in answers:
        f = family(pm)
        if f in seen:
            continue
        al = alts(raw, kind)
        if al and short and not al[0] and any(sounds_like(src, x) for x in re.split(r"\s*[/|,،؛;]\s*", raw)):
            al = None       # 'te' = 'تی', 'ın' = 'این': a spelling, not a meaning
        seen.add(f); got.append((pm, raw, al))
    said = [g for g in got if g[2] is not None]
    rank = lambda g: (0 if strong(g[0]) else 1)
    best, agree = None, []
    for i in range(len(said)):
        for j in range(i + 1, len(said)):
            a, b = said[i], said[j]
            if a[2][0] == b[2][0] and a[2][1] & b[2][1]:
                grp = [x for x in said if x[2][0] == a[2][0] and x[2][1] & (a[2][1] & b[2][1])]
                if len(grp) > len(agree):
                    agree, best = grp, a[2][1] & b[2][1]
    if agree:
        # a strong model that answered something else entirely is a contradiction only when it is not outvoted
        others = [x for x in said if x not in agree]
        if any(strong(x[0]) for x in others) and len(agree) < 2 + len([x for x in others if strong(x[0])]):
            return None
        if short and not any(strong(x[0]) for x in agree):
            return None     # a short form needs a strong model among the ones that agree
        if len(agree) < need:
            return None     # not in the dictionary: three different models must give the same meaning
        top = sorted(agree, key=rank)[0]
        return _pick(top[1], best), [f"{x[0][0]}:{x[0][1]}" for x in agree]
    if len(said) == 1 and strong(said[0][0]) and len(got) >= 2 and not short and need <= 2:
        return said[0][1].strip(), [f"{said[0][0][0]}:{said[0][0][1]} (others abstained: "
                                    + ", ".join(f"{g[0][0]}:{g[0][1]}" for g in got if g[2] is None) + ")"]
    return None

def _pick(raw, agreed):
    """Keep the model's own spelling; the agreed alternatives first, then its others (at most 3)."""
    import re
    a = raw.strip()
    pre = ""
    if a.startswith("NAME:"):
        pre, a = "NAME: ", a[5:].strip()
    parts = [x.strip() for x in re.split(r"\s*/\s*", a) if x.strip()]
    first = [x for x in parts if fa_norm(x) in agreed or any(fa_norm(y) in agreed for y in re.split(r"\s*[,،|؛;]\s*", x))]
    rest = [x for x in parts if x not in first]
    return pre + " / ".join((first + rest)[:3])

PASSES = "retry-passes.retried"     # start<TAB>pass<TAB>utc | fill<TAB>pass<TAB>lang<TAB>kind<TAB>key | filled<TAB>pass<TAB>n<TAB>note
MAX_PASSES = 6                      # a hard stop so the retry can never loop forever on rows the AI keeps disagreeing on

def _pass_lines():
    return [p for p in X._lines(os.path.join(ROOT, "llm", PASSES)) if len(p) >= 2]

def current_pass():
    """The retry pass in progress (pass 1 = every .retried line written before passes were tagged)."""
    return max([int(p[1]) for p in _pass_lines() if p[0] == "start" and p[1].isdigit()] + [1])

def pass_filled(n):
    """Rows the retry filled (moved out of .skip) in pass n."""
    out = 0
    for p in _pass_lines():
        if p[0] == "fill" and p[1] == str(n):
            out += 1
        elif p[0] == "filled" and p[1] == str(n) and len(p) >= 3 and p[2].isdigit():
            out += int(p[2])
    return out

def start_pass(n):
    with open(os.path.join(ROOT, "llm", PASSES), "a", encoding="utf-8") as f:
        f.write(f"start\t{n}\t{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n")

def skip_left(lang):
    """Every .skip row not filled since (the uncertain rows, whatever pass)."""
    filled = set()
    for path in (os.path.join(ROOT, "llm", f"{lang}.tsv"), os.path.join(ROOT, "curated", f"{lang}.tsv")):
        for kind, src, fa, extra in X._read_tsv(path):
            filled.add((kind if kind in ("word", "name", "slang") else "phrase", X.key_of(src, lang)))
    return len({tuple(p) for p in X._lines(os.path.join(ROOT, "llm", f"{lang}.skip"))
                if len(p) == 2 and p[0] in ("word", "phrase", "slang", "name") and tuple(p) not in filled})

def retried_keys(lang, pass_no=None):
    """(kind, key) already asked in this pass (lines without a pass column belong to pass 1)."""
    n = str(pass_no or current_pass())
    try:
        out = set()
        for l in open(os.path.join(ROOT, "llm", f"{lang}.retried"), encoding="utf-8"):
            p = l.rstrip("\n").split("\t")
            if len(p) >= 2 and l.strip() and (p[2] if len(p) >= 3 else "1") == n:
                out.add((p[0], p[1]))
        return out
    except FileNotFoundError:
        return set()

def retry_plan(langs, pass_no=None):
    """-> (pass to run, {lang: rows to ask}, rollover): when the current pass has asked every row and filled at least one,
    the next pass (all unresolved .skip rows again) is the one to run, unless MAX_PASSES is reached."""
    n = pass_no or current_pass()
    todo = {l: sum(len(v) for v in skip_targets(l, n).values()) for l in langs}
    if sum(todo.values()) == 0 and pass_filled(n) > 0 and n < MAX_PASSES and sum(skip_left(l) for l in langs) > 0:
        return n + 1, {l: sum(len(v) for v in skip_targets(l, n + 1).values()) for l in langs}, True
    return n, todo, False

def skip_targets(lang, pass_no=None):
    """The .skip rows not filled since and not retried yet in this pass, with the same item fields as targets()."""
    lx = X.Lexicon(lang)
    filled = set()
    for path in (os.path.join(ROOT, "llm", f"{lang}.tsv"), os.path.join(ROOT, "curated", f"{lang}.tsv")):
        for kind, src, fa, extra in X._read_tsv(path):
            filled.add((kind if kind in ("word", "name", "slang") else "phrase", X.key_of(src, lang)))
    done = retried_keys(lang, pass_no)
    rv = X.revoked(lang)
    filled -= rv
    rechecked = {(p[0], p[1]) for p in X._lines(os.path.join(ROOT, "llm", f"{lang}.rechecked")) if len(p) >= 2}
    want = {"word": set(), "phrase": set(), "slang": set(), "name": set()}
    for cat, k in rv:              # taken back: ask again under the three-model rule (as the word it came from), once
        if ("word", k) not in rechecked:
            want["word"].add(k)
    try:
        for line in open(os.path.join(ROOT, "llm", f"{lang}.skip"), encoding="utf-8"):
            p = tuple(line.rstrip("\n").split("\t"))
            if len(p) == 2 and p[0] in want and p not in filled and p not in done and p not in rv:
                want[p[0]].add(p[1])
    except FileNotFoundError:
        pass
    T = {"word": [], "phrase": [], "slang": [], "name": []}
    if want["word"]:
        got = set()
        for w, rank, lemma in lx.qa("SELECT w, rank, lemma FROM forms WHERE rank IS NOT NULL ORDER BY rank"):
            k = X.key_of(w, lang)
            if k in want["word"] and k not in got:
                got.add(k)
                g = lx.q1("SELECT gloss FROM fa WHERE w=?", lemma or w)
                T["word"].append({"src": w, "hint": (g[0] if g else "")[:80]})
        T["word"] += [{"src": k, "hint": ""} for k in sorted(want["word"] - got)]
    if want["phrase"]:
        got = set()
        for w, k, kind, gloss, score in lx.qa("SELECT w, key, kind, gloss, score FROM phrases ORDER BY score"):
            if k in want["phrase"] and k not in got:
                got.add(k); T["phrase"].append({"src": w, "kind": kind, "hint": (gloss or "")[:100], "score": score})
        T["phrase"] += [{"src": k, "hint": ""} for k in sorted(want["phrase"] - got)]
    if want["slang"]:
        got = set()
        for w, k, sev, gloss in lx.qa("SELECT w, key, severity, gloss FROM slang ORDER BY severity DESC"):
            if k in want["slang"] and k not in got:
                got.add(k); T["slang"].append({"src": w, "severity": sev, "hint": (gloss or "")[:100]})
        T["slang"] += [{"src": k, "severity": 1, "hint": ""} for k in sorted(want["slang"] - got)]
    if want["name"]:
        got = set()
        for w, k, gender in lx.qa("SELECT w, key, gender FROM names"):
            if k in want["name"] and k not in got:
                got.add(k); T["name"].append({"src": w, "gender": gender})
        T["name"] += [{"src": k.capitalize()} for k in sorted(want["name"] - got)]
    return T

def auto_revoke(lang):
    """Rows the two-model retry filled for a form the dictionary does not know (before the three-model rule) are taken
    back once: llm rows (word / NAME) that only a retry can have made (lexicon/llm/<lang>.retry-origin: kind<TAB>key for each
    .skip word when --retry-skips started, 2026-12-31, minus the rows that existed then) and that no three-model decision has settled (.rechecked). Returns how many were
    added to <lang>.revoke (readers ignore them; this retry asks them again under the three-model rule)."""
    if lang not in NEED3_LANGS:
        return 0
    try:
        origin = {tuple(l.rstrip("\n").split("\t")[:2]) for l in open(os.path.join(ROOT, "llm", f"{lang}.retry-origin"), encoding="utf-8") if l.strip()}
    except FileNotFoundError:
        return 0
    lx = X.Lexicon(lang)
    have = {(p[0], p[1]) for p in X._lines(os.path.join(ROOT, "llm", f"{lang}.revoke")) if len(p) >= 2}
    settled = {p[1] for p in X._lines(os.path.join(ROOT, "llm", f"{lang}.rechecked")) if len(p) >= 2}
    new = []
    for kind, src, fa, extra in X._read_tsv(os.path.join(ROOT, "llm", f"{lang}.tsv")):
        k = X.key_of(src, lang)
        if kind in ("word", "name") and (kind, k) in origin and k not in settled and (kind, k) not in have \
                and not lx.in_dictionary(src):
            new.append((kind, k)); have.add((kind, k))
    if new:
        with open(os.path.join(ROOT, "llm", f"{lang}.revoke"), "a", encoding="utf-8") as f:
            for kind, k in new:
                f.write(f"{kind}\t{k}\n")
    return len(new)

def remove_skips(lang, keys):
    """Take moved rows out of the local .skip (every other line kept as it is)."""
    path = os.path.join(ROOT, "llm", f"{lang}.skip")
    lines = open(path, encoding="utf-8").read().splitlines()
    keep = [l for l in lines if tuple(l.split("\t")[:2]) not in keys]
    open(path, "w", encoding="utf-8").write("".join(l + "\n" for l in keep))

def run_retry(lang, T, tr, W, deadline, workers, samples, pass_no=1):
    size = {"word": 40, "phrase": 25, "slang": 30, "name": 40}
    jobs = []
    for kind in ("name", "phrase", "slang", "word"):
        items = T[kind]
        jobs += [(kind, items[k:k + size[kind]]) for k in range(0, len(items), size[kind])]
    stats = {"filled": 0, "uncertain": 0, "names": 0, "asked": 0, "failed_batches": 0}
    have_names = set()
    rv = X.revoked(lang)
    for path in (os.path.join(ROOT, "llm", f"{lang}.tsv"), os.path.join(ROOT, "curated", f"{lang}.tsv")):
        for kd, src, fa, extra in X._read_tsv(path):
            if kd == "name" and not (path.endswith(f"llm/{lang}.tsv") and ("name", X.key_of(src, lang)) in rv):
                have_names.add(("name", X.key_of(src, lang)))
    lx = X.Lexicon(lang)
    rv_words = {k for _, k in rv}
    stats["need3"] = 0
    def need(kind, it):
        """Three agreeing models for a word form the language's dictionary does not know (Ali 2026-12-31)."""
        return 3 if kind == "word" and lang in NEED3_LANGS and not lx.in_dictionary(it["src"]) else 2

    def ask_one(kind, items, exclude):
        if len(items) > L.EDGEONE_MAX_ITEMS:     # EdgeOne (tiny monthly budget): small batches only
            exclude = set(exclude) | {("edgeone", "*")}
        for attempt in range(6):
            if time.time() > deadline:
                return None
            with WAIT:
                if tr.all_gone():
                    log("  no AI model left for this run (all dropped)"); return None
                left = [x for x in tr.providers() if x not in exclude and (x[0], "*") not in exclude]
                if not left:
                    usable = [x for x in tr.candidates() if x not in exclude and (x[0], "*") not in exclude
                              and x not in tr.GONE and (x[0], "*") not in tr.GONE]
                    if not usable:
                        return None        # no other model at all (the others are dropped): no second opinion
                    log(f"  other models rate-limited; waiting {60 * (attempt + 1)}s")
                    time.sleep(60 * (attempt + 1)); tr.restore_cooled()
            try:
                return tr.ask(prompt(lang, kind, items) + "\n\n" + ABSTAIN, lambda t: parse(t, len(items)),
                              what=f"{lang}:{kind} retry", exclude=exclude, with_model=True)
            except Exception as e:
                log(f"  {lang}:{kind} retry attempt {attempt + 1} failed: {str(e)[:150]}")
                time.sleep(20 * (attempt + 1))
        return None

    def excl(used):
        fams = {family(pm) for pm in used}
        return {pm for pm in tr.candidates() if family(pm) in fams}

    def one(job):
        kind, items = job
        r1 = ask_one(kind, items, set())
        if r1 is None:
            stats["failed_batches"] += 1; return
        answers = {i: [(r1[1], r1[0].get(i, ""))] for i in range(len(items))}
        used = [r1[1]]
        r2 = ask_one(kind, items, excl(used))
        if r2 is None:
            stats["failed_batches"] += 1; return       # no second opinion: ask again in a later run
        used.append(r2[1])
        for i in range(len(items)):
            answers[i].append((r2[1], r2[0].get(i, "")))
        # a third model for the rows two models could not settle (one weak answer, or two different answers)
        # (also for 'one strong model answered, the other abstained': a third model must not contradict it either)
        open_ = []
        nd = [need(kind, it) for it in items]
        for i in range(len(items)):
            d = decide(answers[i], kind, X.key_of(items[i]["src"], lang))
            if nd[i] >= 3:
                if d and len(d[1]) >= 2:
                    open_.append(i)      # two agree: the third must give the same meaning too
                continue
            if (d is None and any(alts(a, kind) is not None for _, a in answers[i])) or (d and len(d[1]) == 1):
                open_.append(i)
        third = {}
        if open_ and time.time() < deadline - 300:
            sub = [items[i] for i in open_]
            r3 = ask_one(kind, sub, excl(used))
            if r3 is not None:
                for j, i in enumerate(open_):
                    answers[i].append((r3[1], r3[0].get(j, "")))
        rows, moved, still, recheck = [], set(), [], []
        for i, it in enumerate(items):
            k = X.key_of(it["src"], lang)
            d = decide(answers[i], kind, k, need=nd[i])
            if nd[i] >= 3:
                stats["need3"] += 1
            if kind == "word" and (k in rv_words or nd[i] >= 3):     # every three-model decision is recorded
                recheck.append((k, "-" if d is None else "name" if d[0].startswith("NAME:") else "word"))
            if d is None:
                still.append((kind, k)); continue
            fa, who = d
            if kind == "word" and fa.startswith("NAME:"):
                fa = fa[5:].strip()
                still.append((kind, k))       # the word itself stays in .skip (it is a name)
                stats["names"] += 1
                if ("name", k) in have_names or len(k) <= SHORT or "/" in fa:
                    recheck[:] = [(a, ("-" if a == k else b)) for a, b in recheck]
                    continue    # never overwrite a name row; no name from a 2-3 letter form (man = من) or a non-single spelling
                have_names.add(("name", k))
                rows.append(("name", it["src"].capitalize() if lang != "tr" else it["src"][:1].replace("i", "İ").upper() + it["src"][1:], fa, ""))
                log("  name " + json.dumps({"lang": lang, "src": it["src"], "fa": fa, "agree": who}, ensure_ascii=False))
                continue
            elif kind == "word":
                rows.append(("word", it["src"], fa, "llm")); moved.add((kind, k))
            elif kind == "phrase":
                rows.append((it.get("kind") or "phrase", it["src"], fa, "llm")); moved.add((kind, k))
            elif kind == "slang":
                rows.append(("slang", it["src"], fa, str(it["severity"]))); moved.add((kind, k))
            else:
                rows.append(("name", it["src"], fa, it.get("gender") or "")); moved.add((kind, k))
            x = {"lang": lang, "kind": kind, "src": it["src"], "fa": fa, "agree": who}
            log("  filled " + json.dumps(x, ensure_ascii=False))
            with LOCK:
                if len(samples) < 400:
                    samples.append(x)
        with LOCK:
            if moved:
                remove_skips(lang, moved)
                with open(os.path.join(ROOT, "llm", PASSES), "a", encoding="utf-8") as f:
                    for kd, k in sorted(moved):
                        f.write(f"fill\t{pass_no}\t{lang}\t{kd}\t{k}\n")
            with open(os.path.join(ROOT, "llm", f"{lang}.retried"), "a", encoding="utf-8") as f:
                for s in still:
                    f.write("\t".join(s) + f"\t{pass_no}\n")
            if recheck:
                with open(os.path.join(ROOT, "llm", f"{lang}.rechecked"), "a", encoding="utf-8") as f:
                    for k, res in recheck:
                        f.write(f"word\t{k}\t{res}\n")
        W.add(lang, rows, [])
        stats["filled"] += len(moved); stats["uncertain"] += len(still); stats["asked"] += len(items)
        log(f"  {lang}:{kind} retry filled {len(moved)}/{len(items)} (total {stats['filled']}, uncertain {stats['uncertain']}, "
            f"of which only a name {stats['names']})")
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, jobs))
    return stats

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--langs", default="tr,en,es"); ap.add_argument("--words", type=int, default=WORDS)
    ap.add_argument("--seconds", type=float, default=19000); ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--retry-skips", action="store_true", help="ask again for the .skip rows; fill only confident answers")
    a = ap.parse_args()
    deadline = time.time() + a.seconds
    W = Writer(); summary = {}; samples = []
    langs = a.langs.split(",")
    result = {"mode": "retry" if a.retry_skips else "normal", "langs": {}}   # for tools/lexicon_chain.py
    P = None
    if a.retry_skips:
        for lang in langs:
            n = auto_revoke(lang)
            if n: log(f"{lang}: {n} rows filled under the old two-model rule for non-dictionary forms taken back for a recheck")
        P, _, roll = retry_plan(langs)
        if roll:
            log(f"retry pass {P - 1} asked every row and filled {pass_filled(P - 1)}: starting pass {P} (every uncertain row again)")
            if not a.dry:
                start_pass(P)
        log(f"retry pass {P}")
        result["pass"] = P
    for lang in langs:
        T = skip_targets(lang, P) if a.retry_skips else targets(lang, a.words)
        counts = {k: len(v) for k, v in T.items()}
        log(f"{lang}: to fill {json.dumps(counts)}")
        if a.dry:
            summary[lang] = counts; continue
        if not sum(counts.values()):
            summary[lang] = {"todo": counts}; continue
        tr = L.Translator("", lang, log)
        # Ali: every row is filled by the AI only (several meanings), never by Google Translate / Argos.
        # The fill only calls tr.ask (AI chain); these guards make sure no free fallback can slip in.
        tr.purpose = "lexicon"     # keyless models only where they passed the lexicon quality gate
        tr.retry_opinions = a.retry_skips    # EdgeOne: an extra opinion in the retry only (tiny monthly budget)
        tr.use_google = False
        tr.google = tr.argos = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no Google/Argos in the lexicon fill"))
        if not tr.providers():
            log("no AI provider keys"); sys.exit(1)
        log(f"{lang}: AI order: " + ", ".join(f"{p}:{m}" for p, m in tr.providers()))
        if a.retry_skips:
            summary[lang] = {"todo": counts, **run_retry(lang, T, tr, W, deadline, a.workers, samples, P)}
            if tr.TOKENS.get("edgeone"):
                summary[lang]["edgeone_tokens"] = tr.TOKENS["edgeone"]
                log(f"{lang}: EdgeOne tokens used: {tr.TOKENS['edgeone']}")
        else:
            summary[lang] = {"todo": counts, **run(lang, T, tr, W, deadline, a.workers)}
        st = summary[lang]
        result["langs"][lang] = {"todo": sum(counts.values()), "asked": st.get("asked", 0),
                                 "filled": st.get("filled", st.get("rows", 0)), "failed_batches": st.get("failed_batches", 0),
                                 "all_gone": bool(tr.all_gone())}
    log("summary: " + json.dumps(summary))
    if os.environ.get("LEXICON_RESULT") and not a.dry:
        open(os.environ["LEXICON_RESULT"], "w").write(json.dumps(result))
    if samples:
        log("retry samples (filled rows and the models that agreed):")
        for x in samples[:60]:
            log("  " + json.dumps(x, ensure_ascii=False))
    if os.environ.get("LEXICON_COMMIT") == "1" and not a.dry:
        commit(f"lexicon: AI-filled Persian ({W.n} rows{', retry of skipped rows' if a.retry_skips else ''})")
    s = os.environ.get("GITHUB_STEP_SUMMARY")
    if s:
        open(s, "a").write("### lexicon fill\n```\n" + json.dumps(summary, indent=1) + "\n```\n")
