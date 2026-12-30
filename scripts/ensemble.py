"""Two-engine speech recognition ensemble (TinyASR + faster-whisper) for make_subs.py.

primary   = the engine routed for the language (subs_lib.pick_engine: fa etc. -> TinyASR, en/es/tr -> whisper)
secondary = the other engine, run on the same 16 kHz audio with the same language.

1) primary words -> cues (subs_lib.words_to_cues, same segmentation as the single-engine path)
2) every secondary word is assigned by time to the primary cue it falls in (+-0.25 s); words that fall nowhere and sit
   in a primary silence longer than GAP_MIN seconds become new "gap" cues (timed from the secondary's words)
3) per cue: normalized word similarity (difflib ratio on tokens). >= AGREE and neither engine low-confidence -> keep
   the primary text ("agree"). Otherwise ("ai") and for every gap cue: the AI chain (Translator.providers()) gets both
   versions, +-3 neighbouring lines, the story summary / names and the user's context, and returns the most likely
   source-language line or "[nothing]".
4) Anything that fails (no AI key, every provider down, nothing answered) -> the primary cues exactly as before.
Pure functions apart from run(); unit tests in tools/test_ensemble.py."""
import bisect, difflib, json, re, time, unicodedata
from concurrent.futures import ThreadPoolExecutor
import subs_lib as L

AGREE = 0.85       # token similarity at or above this counts as agreement
TOL = 0.25         # a secondary word may sit this far outside a primary cue and still belong to it
GAP_MIN = 1.0      # primary silence (s) in which secondary speech becomes a new cue
CTX = 3            # neighbouring lines given to the AI on each side
BATCH = 25         # cues per AI call
NOTHING = "[nothing]"

LANG_EN = {"tr": "Turkish", "fa": "Persian", "en": "English", "es": "Spanish", "ar": "Arabic", "it": "Italian",
           "pt": "Portuguese", "fr": "French", "de": "German", "ru": "Russian", "az": "Azerbaijani", "ku": "Kurdish",
           "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "hi": "Hindi", "ur": "Urdu", "uk": "Ukrainian"}

# ---------------------------------------------------------------- words and text
def flatten(pieces):
    """asr.py pieces (word lists, or a (start, end, text[, prob]) tuple for a segment without words) ->
    sorted [(start, end, text_with_leading_space, prob_or_None)]."""
    out = []
    for p in pieces or []:
        if isinstance(p, tuple):
            if len(p) > 2 and str(p[2]).strip():
                out.append((p[0], p[1], " " + str(p[2]).strip(), p[3] if len(p) > 3 else None))
            continue
        for w in p:
            if str(w[2]).strip():
                out.append((w[0], w[1], w[2], w[3] if len(w) > 3 else None))
    out.sort(key=lambda w: (w[0], w[1]))
    return out

def text_of(words):
    return " ".join("".join(w[2] for w in words).split())

def conf_of(words):
    ps = [w[3] for w in words if w[3] is not None]
    return round(sum(ps) / len(ps), 3) if ps else None

def norm(t):
    """lowercase, no punctuation, no diacritics, Arabic/Persian letter variants unified -> tokens."""
    t = (t or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک").replace("ة", "ه").replace("ـ", "")
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    t = re.sub(r"[^\w\s]|_", " ", t)
    return t.split()

def similarity(a, b):
    ta, tb = norm(a), norm(b)
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio()

# ---------------------------------------------------------------- alignment
def assign(cues, words, tol=TOL):
    """Each word (by its midpoint) goes to the primary cue that contains it, or the nearest one within tol seconds.
    Returns (owned: list of word lists per cue, free: words that belong to no cue)."""
    order = sorted(range(len(cues)), key=lambda k: cues[k][0])
    starts = [cues[k][0] for k in order]
    owned = [[] for _ in cues]; free = []
    for w in words:
        m = (w[0] + w[1]) / 2
        p = bisect.bisect_right(starts, m) - 1
        best, bd = None, None
        for j in range(max(0, p - 2), min(len(order), p + 3)):
            a, b = cues[order[j]][0], cues[order[j]][1]
            d = 0.0 if a <= m <= b else min(abs(m - a), abs(m - b))
            if d <= tol and (bd is None or d < bd):
                best, bd = order[j], d
        (owned[best] if best is not None else free).append(w)
    return owned, free

def _bounds(cues, a, b):
    """end of the last primary cue before a, start of the first primary cue after b."""
    prev_end = max([c[1] for c in cues if c[1] <= a + TOL] or [0.0])
    nxt = min([c[0] for c in cues if c[0] >= b - TOL] or [float("inf")])
    return prev_end, nxt

def gap_runs(cues, free, min_gap=GAP_MIN, pause=0.8):
    """Free secondary words -> runs (split at a 0.8 s pause or a primary cue in between). A run is kept when it sits
    in a primary silence longer than min_gap and has at least one real token."""
    runs, cur = [], []
    starts = sorted(c[0] for c in cues)
    for w in free:
        if cur:
            k = bisect.bisect_right(starts, cur[-1][1])
            between = k < len(starts) and starts[k] < w[0]
            if w[0] - cur[-1][1] >= pause or between:
                runs.append(cur); cur = []
        cur.append(w)
    if cur:
        runs.append(cur)
    out = []
    for r in runs:
        prev_end, nxt = _bounds(cues, r[0][0], r[-1][1])
        if nxt - prev_end > min_gap and norm(text_of(r)):
            out.append(r)
    return out

def plan(primary_pieces, secondary_pieces, agree=AGREE, low=L.LOW_CONF, doubt=None):
    """-> (items, primary_cues, primary_conf). items: one dict per cue (primary cues + gap cues), sorted by start,
    with p (primary text), s (secondary text), sim, pconf, sconf, path ('agree' | 'ai' | 'gap').
    doubt(text) -> words not in the dictionary (scripts/lexicon.py); an agreeing cue with such a word (a common word
    misheard as a name, 'hamile' -> 'Amila') goes to the AI as doubtful ('unk')."""
    pc, pconf = L.words_to_cues(primary_pieces, with_conf=True)
    sw = flatten(secondary_pieces)
    owned, free = assign(pc, sw)
    items = []
    for k, (a, b, t) in enumerate(pc):
        st, sc = text_of(owned[k]), conf_of(owned[k])
        sim = similarity(t, st)
        plow = pconf[k] is not None and pconf[k] < low
        slow = sc is not None and sc < low
        # identical text from two independent engines is trusted even when one of them reported low confidence
        ok = sim >= 0.999 or (sim >= agree and not plow and not slow)
        items.append({"a": a, "b": b, "p": " ".join(t.split()), "s": st, "sim": round(sim, 3), "pconf": pconf[k],
                      "sconf": sc, "plow": plow, "path": "agree" if ok else "ai"})
    if doubt:
        for x in items:
            x["unk"] = doubt(x["p"]) if x["p"] else []
            x["sunk"] = doubt(x["s"]) if x["s"] else []
            if x["path"] == "agree" and x["unk"]:
                x.update(path="ai", lexdoubt=True)
    # whisper repetition loops (same line 3+ times within 30 s): every repeat goes to the AI as doubtful
    for k in L.repeat_loops([x["p"] for x in items], [x["a"] for x in items]):
        items[k].update(path="ai", plow=True, loop=True)
    for r in gap_runs(pc, free):
        prev_end, nxt = _bounds(pc, r[0][0], r[-1][1])
        gc, gconf = L.words_to_cues([r], with_conf=True)
        for (a, b, t), c in zip(gc, gconf):
            a = max(a, prev_end + L.MIN_GAP); b = min(b, nxt - L.MIN_GAP)
            if b - a < 0.2:
                b = a + 0.2
            items.append({"a": a, "b": b, "p": "", "s": " ".join(t.split()), "sim": 0.0, "pconf": None,
                          "sconf": c, "plow": False, "path": "gap",
                          **({"unk": [], "sunk": doubt(" ".join(t.split()))} if doubt else {})})
    items.sort(key=lambda x: (x["a"], x["b"]))
    return items, pc, pconf

# ---------------------------------------------------------------- AI judge
def best_text(x):
    return x["p"] or x["s"]

def build_prompt(items, ids, lang, eng_a, eng_b, context="", names=()):
    lname = LANG_EN.get(lang, lang or "the original language")
    rows = []
    for i in ids:
        x = items[i]
        rows.append({"id": str(i), "A": x["p"], "B": x["s"],
                     **({"A_unsure": True} if x["plow"] else {}),
                     **({"B_unsure": True} if x["sconf"] is not None and x["sconf"] < L.LOW_CONF else {}),
                     **({"A_repeat": True} if x.get("loop") else {}),
                     **({"A_unknown": x["unk"]} if x.get("unk") else {}),
                     **({"B_unknown": x["sunk"]} if x.get("sunk") else {}),
                     "before": [best_text(items[j]) for j in range(max(0, i - CTX), i)],
                     "after": [best_text(items[j]) for j in range(i + 1, min(len(items), i + 1 + CTX))]})
    nm = ""
    if names:
        nm = ("Proper nouns found in the transcript (source spelling = Persian spelling; use the source spelling "
              "when one of the engines misheard a name):\n" + "\n".join(f"- {a} = {b}" for a, b in names[:40]) + "\n\n")
    ctx = ("Story notes (reference only):\n" + context.strip() + "\n\n") if context and context.strip() else ""
    return (ctx + nm +
            f"You review speech recognition of a film in {lname}. Two independent engines transcribed the same audio: "
            f"A = {eng_a}, B = {eng_b}. An empty A means engine A heard nothing there; an empty B likewise.\n"
            f"For every item write the line most likely really spoken, in {lname} and its normal script. "
            "Do NOT translate. Choose A or B, or combine words from both, using grammar, the neighbouring lines "
            "('before'/'after'), the story and the names above. Correct obvious mishearings (especially names), but do "
            "not invent words that neither engine heard and do not merge in the neighbouring lines. "
            f"If neither version is real speech (silence, music, noise, a subtitle credit such as 'Altyazı M.K.', "
            f"'Thank you for watching', 'Subtitles by ...', a meaningless repetition), answer \"{NOTHING}\". "
            f"A_unknown / B_unknown list words of that version that are not in a {lname} dictionary and not known "
            "names: often a misheard common word (e.g. a word heard as a made-up name); prefer the version or the real "
            "word that fits the sentence, unless the word is a name from the story. "
            "A_repeat marks a line engine A repeated several times in a row (a known speech recognition loop): keep A "
            f"only if B shows it was really said again, otherwise give B's line or \"{NOTHING}\". "
            "Each answer is one subtitle line without line breaks.\n"
            "Return ONLY a JSON object mapping every id to its line, for exactly these ids: "
            + json.dumps([r["id"] for r in rows]) + "\n\nItems:\n" + json.dumps(rows, ensure_ascii=False))

def parse_answer(txt, ids):
    txt = (txt or "").strip()
    txt = txt[txt.find("{"):txt.rfind("}") + 1]
    js = json.loads(txt)
    if not isinstance(js, dict):
        raise ValueError("not an object")
    out = {}
    for i in ids:
        v = js.get(str(i), js.get(i))
        if isinstance(v, (str, int, float)):
            out[i] = " ".join(str(v).split())
    if not out:
        raise ValueError("no ids answered")
    return out

def is_nothing(t):
    t = (t or "").strip().lower()
    return not t or "[nothing]" in t or t in ("nothing", "[]", "-", "…")

def plausible(ans, x):
    """An answer much longer than both versions is the model drifting (merging neighbours) -> rejected."""
    if is_nothing(ans):
        return True
    return len(ans) <= 2.5 * max(len(x["p"]), len(x["s"]), 8) + 20

def apply(items, answers, low=L.LOW_CONF):
    """-> cues [(a, b, text)], conf (0.3 = still uncertain, else None), paths, stats."""
    cues, conf, paths = [], [], []
    st = {"agreed": 0, "ai_resolved": 0, "ai_removed": 0, "gap_filled": 0, "gap_rejected": 0, "unresolved": 0,
          "uncertain": 0}
    for i, x in enumerate(items):
        ans = answers.get(i)
        if ans is not None and not plausible(ans, x):
            ans = None
        if x["path"] == "agree":
            cues.append((x["a"], x["b"], x["p"])); paths.append("agree"); st["agreed"] += 1
            flag = x["plow"] and x["sim"] < 0.999
        elif x["path"] == "gap":
            if ans is None or is_nothing(ans):
                st["gap_rejected"] += 1; continue
            cues.append((x["a"], x["b"], ans)); paths.append("gap"); st["gap_filled"] += 1
            flag = similarity(ans, x["s"]) < 0.5
        elif ans is None:                      # AI did not answer this one: primary text, flagged
            cues.append((x["a"], x["b"], x["p"])); paths.append("unresolved"); st["unresolved"] += 1
            flag = True
        elif is_nothing(ans):
            if x["plow"] or not x["s"].strip():   # remove only what engine A doubted or engine B did not hear
                st["ai_removed"] += 1; continue
            cues.append((x["a"], x["b"], x["p"])); paths.append("unresolved"); st["unresolved"] += 1
            flag = True
        elif x.get("loop") and similarity(ans, x["p"]) >= 0.9 and similarity(ans, x["s"]) < 0.5:
            st["ai_removed"] += 1; continue      # the repeat is only in engine A: a loop, not speech
        else:
            cues.append((x["a"], x["b"], ans)); paths.append("ai"); st["ai_resolved"] += 1
            flag = similarity(ans, x["p"]) < 0.5 and similarity(ans, x["s"]) < 0.5
        conf.append(0.3 if flag else None)
        st["uncertain"] += 1 if flag else 0
    return cues, conf, paths, st

def judge(items, ask, lang, eng_a, eng_b, context="", names=(), log=print, budget=1500, workers=2, batch=BATCH):
    """ask(prompt, ids) -> {index: line}. Batches run in parallel until the time budget is spent."""
    ids = [i for i, x in enumerate(items) if x["path"] in ("ai", "gap")]
    chunks = [ids[k:k + batch] for k in range(0, len(ids), batch)]
    deadline = time.time() + budget
    answers, done = {}, [0]

    def one(ch):
        if time.time() > deadline:
            return {}
        try:
            return ask(build_prompt(items, ch, lang, eng_a, eng_b, context, names), ch)
        except Exception as e:
            log(f"  ensemble batch failed: {str(e)[:200]}")
            return {}
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for ch, res in zip(chunks, ex.map(one, chunks)):
            answers.update(res); done[0] += len(ch)
            log(f"  ensemble AI {done[0]}/{len(ids)} ({len(answers)} answered)")
    return answers, len(ids)

# ---------------------------------------------------------------- entry
def run(primary_pieces, secondary_pieces, tr, lang, eng_a, eng_b, log=print, budget=None):
    """-> (cues, conf, report dict) or None to keep the single-engine result."""
    t0 = time.time()
    if not secondary_pieces or not tr or not tr.providers():
        log("ensemble: no second transcript or no AI provider -> single engine")
        return None
    names = list(getattr(tr, "names", []) or [])
    lex = getattr(tr, "lex", None)
    doubt = None
    if lex is not None:
        skip = [a for a, _ in names] + [a for a, _ in L.context_glossary(getattr(tr, "context", ""))]
        doubt = lambda text: lex.unknown_words(text, skip)
    t_lex = time.time()
    items, pc, pconf = plan(primary_pieces, secondary_pieces, doubt=doubt)
    t_lex = time.time() - t_lex
    n_ai = sum(1 for x in items if x["path"] == "ai"); n_gap = sum(1 for x in items if x["path"] == "gap")
    n_lex = sum(1 for x in items if x.get("lexdoubt"))
    log(f"ensemble: {len(pc)} primary cues, {len(pc) - n_ai} agree, {n_ai} disagree/unsure "
        f"({n_lex} only for unknown words), {n_gap} gap cues")

    def ask(prompt, ids):
        return tr.ask(prompt, lambda txt: parse_answer(txt, ids), what="ensemble")
    budget = budget if budget is not None else float(__import__("os").environ.get("ENSEMBLE_AI_SECONDS", "1500"))
    answers, asked = judge(items, ask, lang, eng_a, eng_b, tr.context, names, log, budget)
    if asked and not answers:
        log("ensemble: the AI answered nothing -> single engine")
        return None
    cues, conf, paths, st = apply(items, answers)
    if not cues:
        return None
    st.update({"primary": eng_a, "secondary": eng_b, "primary_cues": len(pc), "cues": len(cues),
               "ai_asked": asked, "seconds": round(time.time() - t0)})
    if doubt:
        st.update({"lex_doubtful": n_lex, "lex_seconds": round(t_lex, 2)})
    log("ensemble: " + json.dumps(st))
    detail = [{"i": k, "a": round(c[0], 2), "b": round(c[1], 2), "path": p, "text": c[2]}
              for k, (c, p) in enumerate(zip(cues, paths))]
    disputed = [{"a": round(x["a"], 2), "A": x["p"], "B": x["s"], "sim": x["sim"], "path": x["path"],
                 **({"unknown": x["unk"]} if x.get("unk") else {}),
                 "answer": answers.get(i)} for i, x in enumerate(items) if x["path"] != "agree"]
    return cues, conf, {"stats": st, "cues": detail, "disputed": disputed}
