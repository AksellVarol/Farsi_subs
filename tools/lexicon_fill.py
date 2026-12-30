"""Fill missing Persian in the lexicon with the bot's AI chain (subs_lib.Translator providers, repo secrets).
Targets per language: the top N word forms of the frequency list without a direct Wiktionary/curated Persian
(rough English-pivot ones are redone too), idioms/greetings/proverbs, slang/profanity and given names without Persian.
Results are appended to lexicon/llm/<lang>.tsv (kind<TAB>source<TAB>Persian<TAB>extra, source = llm) and committed
every few minutes when LEXICON_COMMIT=1 (lexicon-fill.yml). Re-running continues where it stopped.
usage: lexicon_fill.py [--langs tr,en,es] [--words 25000] [--seconds 19000] [--workers 3] [--dry]"""
import argparse, json, os, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import lexicon as X, subs_lib as L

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
    for cmd in (["git", "add", "lexicon/llm"], ["git", "commit", "-q", "-m", msg]):
        subprocess.run(cmd, cwd=os.path.join(ROOT, ".."))
    for attempt in range(4):
        r = subprocess.run(["git", "push", "-q"], cwd=os.path.join(ROOT, ".."))
        if r.returncode == 0:
            log("pushed:", msg); return True
        subprocess.run(["git", "pull", "-q", "--rebase", "-X", "theirs"], cwd=os.path.join(ROOT, ".."))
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
                if not tr.providers():
                    # every model answered 429/503 (free-tier rate limits): wait and bring them all back
                    log(f"  all providers rate-limited; waiting {60 * (attempt + 1)}s")
                    time.sleep(60 * (attempt + 1))
                    tr.DEAD.clear(); tr.HITS.clear()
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

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--langs", default="tr,en,es"); ap.add_argument("--words", type=int, default=25000)
    ap.add_argument("--seconds", type=float, default=19000); ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    deadline = time.time() + a.seconds
    W = Writer(); summary = {}
    for lang in a.langs.split(","):
        T = targets(lang, a.words)
        counts = {k: len(v) for k, v in T.items()}
        log(f"{lang}: to fill {json.dumps(counts)}")
        if a.dry:
            summary[lang] = counts; continue
        tr = L.Translator("", lang, log)
        if not tr.providers():
            log("no AI provider keys"); sys.exit(1)
        summary[lang] = {"todo": counts, **run(lang, T, tr, W, deadline, a.workers)}
    log("summary: " + json.dumps(summary))
    if os.environ.get("LEXICON_COMMIT") == "1" and not a.dry:
        commit(f"lexicon: AI-filled Persian ({W.n} rows)")
    s = os.environ.get("GITHUB_STEP_SUMMARY")
    if s:
        open(s, "a").write("### lexicon fill\n```\n" + json.dumps(summary, indent=1) + "\n```\n")
