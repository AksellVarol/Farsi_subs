"""Persian quality gate for AI models before they join the lexicon fill (Ali's rule, 2026-12-31).
Sends the lexicon fill's real prompts (tools/lexicon_fill.prompt) for ~17 hard items to each model through
subs_lib.Translator._call and writes a side-by-side table (Markdown + JSON) against Gemini 3.5 Flash.
usage: provider_qa.py [--models gemini:gemini-3.5-flash,kilo:...,ovh:...] [--out qa]   (keys from the usual env vars)"""
import argparse, json, os, sys, time, threading
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subs_lib as L
import lexicon_fill as F

# (lang, kind, item) - kinds and fields exactly as lexicon_fill.targets() builds them
ITEMS = [
    ("tr", "word", {"src": "hamile", "hint": "pregnant"}),
    ("tr", "word", {"src": "infaz", "hint": "execution (of a sentence), carrying out"}),
    ("tr", "word", {"src": "sıkalım", "hint": "to squeeze; to fire (a gun)"}),
    ("tr", "word", {"src": "yakmak", "hint": "to burn"}),
    ("tr", "word", {"src": "yakılmak", "hint": "to be burned"}),
    ("tr", "word", {"src": "kardeşim", "hint": "my sibling; (address) bro"}),
    ("tr", "word", {"src": "abi", "hint": "elder brother; (address) bro, sir"}),
    ("tr", "slang", {"src": "ulan", "severity": 2, "hint": "hey you, damn (rude interjection / address)"}),
    ("tr", "slang", {"src": "lan", "severity": 2, "hint": "short form of ulan: dude, man (rude)"}),
    ("tr", "phrase", {"src": "helal olsun", "kind": "phrase", "hint": "well done, bravo; may it be lawful to you"}),
    ("tr", "phrase", {"src": "kusura bakma", "kind": "phrase", "hint": "sorry"}),
    ("en", "slang", {"src": "bail", "severity": 1, "hint": "To leave or exit abruptly."}),
    ("en", "slang", {"src": "salty", "severity": 1, "hint": "Irritated, annoyed, angry, bitter."}),
    ("en", "slang", {"src": "ghosted", "severity": 1, "hint": "to cut off all contact without explanation"}),
    ("es", "word", {"src": "vale", "hint": "okay; voucher; to be worth"}),
    ("es", "slang", {"src": "tío", "severity": 1, "hint": "uncle; (Spain) guy, dude"}),
    ("es", "slang", {"src": "coger", "severity": 3, "hint": "to have sex, to fuck, to bang"}),
]
DEFAULT = ("gemini:gemini-3.5-flash,groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,"
           "kilo:nvidia/nemotron-3.5-super-vl:free,kilo:prime-intellect/intellect-4:free,"
           "kilo:upstage/solar-mini-4-5-free,kilo:nvidia/nemotron-3.5-lightning:free,"
           "ovh:gpt-oss-120b,ovh:gpt-oss-20b,ovh:Meta-Llama-3_3-70B-Instruct,ovh:Qwen3.8-27B,ovh:Qwen3.5-397B-A17B,"
           "ovh:DeepSeek-V4.1-Flash-1017,ovh:Mistral-Small-3.2-24B-Instruct-2506,ovh:gemma-4-26b-a4b,"
           "cf:@cf/qwen/qwen3.8-27b,cf:@cf/google/gemma-4-26b-a4b-it,cf:@cf/meta/llama-3.3-70b-instruct-fp8-fast,"
           "cf:@cf/openai/gpt-oss-120b,sambanova:gpt-oss-120b,sambanova:gemma-4-31B-it")

def groups():
    g = {}
    for lang, kind, it in ITEMS:
        g.setdefault((lang, kind), []).append(it)
    return g

SEM = {"bazaarlink": threading.Semaphore(2)}     # BazaarLink free tier: 2 concurrent requests

def run_model(tr, prov, model):
    res, errs = {}, []
    sem = SEM.get(prov)
    for (lang, kind), items in groups().items():
        p = F.prompt(lang, kind, items)
        for attempt in range(10 if prov == "gemini" else 3):
            gap = tr.MIN_GAP.get(prov, 0)
            if gap:
                w = gap - (time.time() - tr.LAST_CALL.get((prov, model), 0))
                if w > 0: time.sleep(w)
                tr.LAST_CALL[(prov, model)] = time.time()
            t0 = time.time()
            try:
                if sem: sem.acquire()
                try:
                    raw = tr._call(prov, model, p)
                finally:
                    if sem: sem.release()
                ans = F.parse(raw, len(items))
                for i, it in enumerate(items):
                    res[f"{lang}:{it['src']}"] = ans.get(i, "")
                break
            except Exception as e:
                body = ""
                if hasattr(e, "read"):
                    try: body = e.read().decode("utf-8", "replace")[:200]
                    except Exception: pass
                errs.append(f"{lang}:{kind} try {attempt + 1}: {str(e)[:80]} {body}")
                print(f"{prov}:{model} {lang}:{kind} failed: {str(e)[:100]} {body[:150]}", flush=True)
                time.sleep(30 if "429" in str(e) else 5)
        print(f"{prov}:{model} {lang}:{kind} done in {time.time() - t0:.0f}s", flush=True)
    return {"model": f"{prov}:{model}", "answers": res, "errors": errs}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=DEFAULT); ap.add_argument("--out", default="qa")
    a = ap.parse_args()
    tr = L.Translator("", "tr", print)
    tr.MIN_GAP = {**tr.MIN_GAP, "gemini": 20.0, "groq": 15.0}   # stay under per-minute caps during the test
    models = [m.split(":", 1) for m in a.models.split(",") if m.strip()]
    lock = threading.Lock()
    with ThreadPoolExecutor(8) as ex:
        out = list(ex.map(lambda pm: run_model(tr, *pm), models))
    os.makedirs(a.out, exist_ok=True)
    json.dump(out, open(os.path.join(a.out, "qa.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    keys = [f"{l}:{it['src']}" for l, _, it in ITEMS]
    md = ["| item | " + " | ".join(o["model"] for o in out) + " |", "|---" * (len(out) + 1) + "|"]
    for k in keys:
        md.append(f"| {k} | " + " | ".join((o["answers"].get(k) or "—").replace("|", "/") for o in out) + " |")
    open(os.path.join(a.out, "qa.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")
    print("\n".join(md))
    s = os.environ.get("GITHUB_STEP_SUMMARY")
    if s: open(s, "a").write("\n".join(md) + "\n")
