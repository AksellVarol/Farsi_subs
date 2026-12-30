"""Stream a kaikki.org JSONL (stdin) -> compact JSONL (stdout): word, pos, glosses, tags, categories, forms,
Persian translations. Keeps only what the lexicon build needs."""
import sys, json
FA = ("fa", "Persian")
for line in sys.stdin:
    try: e = json.loads(line)
    except Exception: continue
    w = e.get("word")
    if not w: continue
    senses = []
    for s in e.get("senses", [])[:8]:
        g = (s.get("glosses") or s.get("raw_glosses") or [""])[0][:160]
        tags = s.get("tags", [])
        cats = [c.get("name") if isinstance(c, dict) else c for c in s.get("categories", [])]
        cats = [c for c in cats if c and any(k in c for k in ("given names", "vulgar", "slang", "idiom", "swear", "derogatory", "offensive", "colloquial", "phrases", "greetings", "proverbs", "interjections"))]
        senses.append({"g": g, "t": tags, "c": cats[:6]})
    tr = []
    for t in e.get("translations", []) or []:
        if t.get("code") == "fa" or t.get("lang") == "Persian":
            if t.get("word"): tr.append({"w": t["word"], "s": (t.get("sense") or "")[:80], "r": t.get("roman", ""), "t": t.get("tags", [])})
    for s in e.get("senses", []):
        for t in s.get("translations", []) or []:
            if (t.get("code") == "fa" or t.get("lang") == "Persian") and t.get("word"):
                tr.append({"w": t["word"], "s": (t.get("sense") or "")[:80], "r": t.get("roman", ""), "t": t.get("tags", [])})
    forms = sorted({f["form"] for f in e.get("forms", []) if f.get("form") and " " not in f["form"] and "-" not in f.get("form","")[:1] and "table-tags" not in f.get("tags", []) and "inflection-template" not in f.get("tags", [])})
    cats = [c.get("name") if isinstance(c, dict) else c for c in e.get("categories", [])]
    cats = [c for c in cats if c and any(k in c for k in ("given names", "vulgar", "slang", "idiom", "swear", "derogatory", "offensive", "phrases", "greetings", "proverbs"))]
    out = {"w": w, "p": e.get("pos", ""), "s": senses}
    if tr: out["fa"] = tr
    if forms: out["f"] = forms[:200]
    if cats: out["c"] = cats[:8]
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
