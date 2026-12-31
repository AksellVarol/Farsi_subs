"""Unit tests for the reading-speed policy (extend -> split -> keep fast, never cut) and the completeness check in
scripts/subs_lib.py, plus the Turkish 'sense' rows and name-confusion fix (no audio, no network).
run: python tools/test_fit.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import subs_lib as L

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

words_of = lambda cues: " ".join(t for _, _, t in cues).split()

# --- 1) extend into the gap, >= 80 ms before the next cue, never overlapping
cues = [(0.0, 1.0, "یکی از آدم‌هامون رو زنده‌زنده سوزوند و فرستاد"), (5.0, 6.0, "چی؟")]
out = L.extend_for_reading(cues)
check("extend: end moved into the gap", out[0][1] > 1.0)
check("extend: reaches ~15 cps when the gap allows", abs(out[0][1] - L.chars(cues[0][2]) / L.CPS_TARGET) < 0.01)
check("extend: starts never move", [a for a, _, _ in out] == [a for a, _, _ in cues])
cues = [(0.0, 1.0, "یکی از آدم‌هامون رو زنده‌زنده سوزوند و فرستاد"), (1.5, 2.5, "چی؟")]
out = L.extend_for_reading(cues)
check("extend: stops 80 ms before the next cue", abs(out[0][1] - 1.42) < 1e-6)
check("extend: short cue gets at least 1.2 s when free", L.extend_for_reading([(0, 0.4, "نه.")])[0][1] >= 1.2)
check("extend: text unchanged", [t for *_, t in out] == [t for *_, t in cues])

# --- 2) split at a clause boundary, time by characters, never a word lost
t = "پس همین‌جا قایم شو. من با رئیس حرف می‌زنم و بعد بهت خبر می‌دم که چی شد."
k = L.split_point(t)
w = t.split()
check("split point after the sentence end", w[k - 1].endswith("."))
parts = L.split_cue(10.0, 13.0, t)
check("split: two cues", len(parts) == 2)
check("split: no word lost or added", words_of(parts) == w)
check("split: contiguous and inside the original", parts[0][0] == 10.0 and parts[1][1] == 13.0 and parts[0][1] == parts[1][0])
exp = 10.0 + 3.0 * L.chars(parts[0][2]) / (L.chars(parts[0][2]) + L.chars(parts[1][2]))
check("split: time proportional to characters", abs(parts[0][1] - exp) < 1e-6)
m0 = parts[0][1]                      # proportional split time; a real pause 0.3 s later should win
src_words = [(10.0, 10.3), (10.3, m0 - 0.05), (m0 - 0.02, m0 + 0.2), (m0 + 0.6, m0 + 0.9), (m0 + 0.95, 12.4), (12.5, 13.0)]
parts2 = L.split_cue(10.0, 13.0, t, src_words)
check(f"split: snapped to the pause between source words ({parts2[0][1]:.3f})", abs(parts2[0][1] - (m0 + 0.4)) < 1e-6)
check("split: conjunction used when there is no punctuation",
      L.split_point("من با رئیس حرف می‌زنم ولی اون هیچ‌وقت به حرف من گوش نمی‌ده").__class__ is int and
      "ولی" == "من با رئیس حرف می‌زنم ولی اون هیچ‌وقت به حرف من گوش نمی‌ده".split()[
          L.split_point("من با رئیس حرف می‌زنم ولی اون هیچ‌وقت به حرف من گوش نمی‌ده")])
check("split: a one-word cue is never split", L.split_cue(0, 3, "سلام") == [(0, 3, "سلام")])
check("split: a too-short cue is never split", len(L.split_cue(0, 1.0, t)) == 1)
check("split: clause_only refuses a plain-space cut", L.split_point("یه بار دیگه دست بلند کنی می‌کشمت", clause_only=True) is None)

# --- lead-in: a still-fast cue may start up to 0.3 s earlier, >= 80 ms after the previous cue
li = L.lead_in([(0.0, 1.0, "الف"), (2.0, 3.0, "این یه جمله‌ی خیلی طولانیه که تند خونده می‌شه")])
check("lead-in: start moved back at most 0.3 s", abs(li[1][0] - 1.7) < 1e-6 and li[0] == (0.0, 1.0, "الف"))
li = L.lead_in([(0.0, 1.9, "الف"), (2.0, 3.0, "این یه جمله‌ی خیلی طولانیه که تند خونده می‌شه")])
check("lead-in: never closer than 80 ms to the previous cue", abs(li[1][0] - 1.98) < 1e-6)

# --- 3) fit_reading: extend first, split only when still too fast and long, keep fast, never cut
long_fast = ("یعنی چه می‌دونم، بی‌شرف، بی‌اخلاق، چشم‌دوز به ناموس مردم، بی‌ناموس، "
             "حواست باشه که من از اون آدما نیستم و هیچ‌وقت نبودم")
cues = [(0.0, 3.0, long_fast), (3.1, 4.0, "می‌دونم."), (4.5, 5.0, "باشه.")]
st = {}
out, origin = L.fit_reading(cues, None, "asr", st)
check("fit: long fast cue split", st["split"] >= 1 and len(out) > len(cues))
check("fit: nothing cut", words_of(out) == words_of(cues))
check("fit: origin maps back", origin[0] == 0 and origin[-1] == 2 and len(origin) == len(out))
check("fit: no overlap, order kept", all(out[i][1] <= out[i + 1][0] + 1e-9 for i in range(len(out) - 1)))
check("fit: extended cue counted", st["extended"] >= 1)
check("fit: still-fast cues counted, not removed", "fast_kept" in st)
ok_cues = [(0.0, 3.0, "سلام، خوبی؟"), (4.0, 6.0, "آره، مرسی.")]
check("fit: comfortable cues untouched", L.fit_reading(ok_cues, None, "asr", {})[0] == ok_cues)
st = {}
kept, origin = L.fit_reading(cues, None, "keep", st)
check("fit keep mode: timecodes and count unchanged", kept == cues and origin == [0, 1, 2])
info = {}
cl = L.cleanup(cues, "asr", None, info)
check("cleanup: returns origin + stats, wraps to <= 2 lines", len(info["origin"]) == len(cl) and all(c[2].count("\n") <= 1 for c in cl))
rep = L.report(cl, sub_stats={**info["stats"], "comp_flagged": 3, "comp_fixed": 2})
check("report: reading-speed line", "هیچ متنی حذف نشد" in rep)
check("report: completeness line", "کامل بودن ترجمه" in rep and "۳" in rep)

# --- 4) completeness heuristic (examples from the Esref Tek S01E03 audit)
src = ["Gizlen burada o zaman. Ben patronla konuşurum.", "Öldürdük ama ölmemiş.",
       "Korkacak bir şey yok. En fazla beni vururlar.", "Ya ne olur kusura bakma. Bak hiçbir art niyetim yok.",
       "Bir şeye ihtiyacın olursa yaz ya da ara.", "Tamam.", "Ben de tam adamını bulmuşum."]
bad = ["من با رئیس صحبت می‌کنم.", "اما نمرده.", "نهایتش منو می‌زنن.", "ببین هیچ قصد بدی ندارم.",
       "بنویس یا زنگ بزن.", "باشه.", "منم دقیقاً آدمش رو پیدا کردم."]
good = ["پس همین‌جا قایم شو. من با رئیس حرف می‌زنم.", "کشتیمش ولی نمرده.",
        "چیزی برای ترسیدن نیست. نهایتش منو می‌زنن.", "تو رو خدا ببخشید. ببین، هیچ قصد بدی ندارم.",
        "اگه چیزی لازم داشتی بنویس یا زنگ بزن.", "باشه.", "منم دقیقاً آدمش رو پیدا کردم."]
flag = L.incomplete_lines(src, bad, "tr")
check(f"completeness: omissions flagged {flag}", {0, 2, 3, 4} <= set(flag) and 6 not in flag and 5 not in flag)
check("completeness: full translations not flagged", L.incomplete_lines(src, good, "tr") == [])
check("completeness: Persian source skipped", L.incomplete_lines(src, bad, "fa") == [])

# --- 5) verify_complete parsing with a fake provider (no network)
tr = L.Translator("", "tr", log=lambda *a: None)
tr.GEMINI_KEY = "x"; tr.GEMINI_MODELS = ["fake"]
import json as _j
def fake(prov, model, prompt):
    assert "Completeness comes first" in prompt and "grammatical person" in prompt
    return _j.dumps([{"i": 0, "complete": False, "fa": "پس همین‌جا قایم شو. من با رئیس حرف می‌زنم."},
                     {"i": 2, "complete": True, "fa": ""}, {"i": 99, "complete": False, "fa": "x"}])
tr._call = fake
fix = tr.verify_complete(src, bad, [0, 2])
check("verify: incomplete line gets a full translation, complete/unknown ones ignored", list(fix) == [0])
p = tr.build_prompt(["Sıkalım."], [], [])
check("prompt: no 'Keep lines short'", "Keep lines short" not in p and "never shorten" in p)

# --- 6) Turkish senses, names, name-confusion fix (needs lexicon/tr.db.gz)
import lexicon as X
lx = X.get("tr")
if lx is None:
    check("Turkish lexicon available", False)
else:
    g = {X.key_of(a, "tr"): (b, n) for a, b, n in lx.glossary(["Sıkalım mı?"])}
    check("sense: 'Sıkalım' -> شلیک hint", any("شلیک" in b for b, n in g.values()))
    g = {X.key_of(a, "tr"): (b, n) for a, b, n in lx.glossary(["Adamımızı yakıp gönderdi."])}
    check("sense: 'yakıp gönderdi' -> سوزوند hint", any("سوزوند" in b for b, n in g.values()))
    check("sense: 'sıkıldım' (bored) is not the gun sense",
          not any("شلیک" in b for _, b, _ in lx.glossary(["Çok sıkıldım."])))
    g = {X.key_of(a, "tr"): b for a, b, n in lx.glossary(["Bu kara sevda seni bitirecek."])}
    check("idiom: kara sevda = عشق جنون‌آمیز", "جنون" in g.get("kara sevda", ""))
    nm = dict(lx.names_in(["Azat kapıda.", "Kamil, gel buraya.", "Sadi ile Tayfun geldi.", "Yakup Eşref'i arıyor."]))
    for n, f in (("Azat", "آزات"), ("Kamil", "کامیل"), ("Sadi", "سادی"), ("Tayfun", "تایفون"), ("Yakup", "یاکوپ"),
                 ("Eşref", "اشرف")):
        check(f"name: {n} = {f}", nm.get(n) == f)
    fixed = L.fix_name_confusions(["Azat kapıda bekliyor.", "Kamil, gel.", "Bu iş kamil olmalı."],
                                  ["عذاب دم در منتظره.", "کامل، بیا.", "این کار باید کامل باشه."], lx, [])
    check(f"name fix: عذاب -> آزات {fixed[0]}", fixed[0] == "آزات دم در منتظره.")
    check(f"name fix: کامل -> کامیل {fixed[1]}", fixed[1] == "کامیل، بیا.")
    check("name fix: lower-case common word 'kamil' untouched", fixed[2] == "این کار باید کامل باشه.")

# --- 7) provider failures (no network): no credit / bad key / daily quota are never retried in a run
import urllib.error, io, email.message
def _err(code, body, retry_after=None):
    h = email.message.Message()
    if retry_after: h["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("http://x", code, "err", h, io.BytesIO(body.encode()))
os.environ["KEYLESS_AI"] = "0"
pt = L.Translator("", "tr", log=lambda *a: None)
pt.GEMINI_KEY = "x"; pt.GEMINI_MODELS = ["g1", "g2"]; pt.FREEMODEL_KEY = "x"; pt.GROQ_KEY = "x"; pt._models_cache["groq"] = None
calls = []
def fake2(prov, model, prompt):
    calls.append((prov, model))
    if prov == "freemodel": raise _err(402, '{"error":"Insufficient credits"}')
    if model == "g1": raise _err(429, '{"message":"You exceeded your current quota, please check your plan and billing details. quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier"}')
    if model == "g2": raise _err(429, '{"message":"You exceeded your current quota, please check your plan and billing details. quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}')
    if prov == "groq": raise _err(429, 'Rate limit reached for model qwen on tokens per minute (TPM). Need more tokens? Upgrade at https://console.groq.com/settings/billing')
    return "[]"
pt._call = fake2
for _ in range(4):
    try: pt.ask("p", lambda t: t)
    except RuntimeError: pass
fm = [c for c in calls if c[0] == "freemodel"]
check(f"402: whole provider dropped after one call each model at most ({len(fm)} calls)", len(fm) == 1 and ("freemodel", "*") in pt.GONE)
check("per-day quota 429: model dropped for the run", ("gemini", "g1") in pt.GONE and calls.count(("gemini", "g1")) == 1)
check("per-minute 429 (with 'billing' text): only cooled, not dropped", ("gemini", "g2") in pt.COOL and ("gemini", "g2") not in pt.GONE)
check("Groq TPM 429 mentioning billing: provider kept", ("groq", "*") not in pt.GONE and ("groq", "qwen/qwen3.8-27b") in pt.COOL)
check("all exhausted -> providers() empty, but not all_gone", pt.providers() == [] and not pt.all_gone())
pt.restore_cooled()
check("restore brings back rate-limited models only", ("gemini", "g2") in pt.providers() and ("gemini", "g1") not in pt.providers()
      and not any(p == "freemodel" for p, _ in pt.providers()))
for _ in range(2):            # g2 rate-capped again twice more without a success -> dropped for the run
    for _ in range(3):
        try: pt.ask("p", lambda t: t)
        except RuntimeError: pass
    pt.restore_cooled()
check("rate cap hit repeatedly (3 cool-downs, no success): dropped", ("gemini", "g2") in pt.GONE)
check("everything dropped -> all_gone()", pt.all_gone())
check("402 for one paid-only model drops only that model", pt._failure("x", "m", 402, '{"error":"model requires a paid plan"}', 0) == "model")
check("SambaNova 402 PAYMENT_METHOD_REQUIRED (balance 0): whole provider", pt._failure("sambanova", "gemma-4-31B-it", 402, '{"error":{"balance_units":0,"code":"PAYMENT_METHOD_REQUIRED"}}', 0) == "provider")
check("Cloudflare 403 'not available on the Workers Free plan' drops only that model", pt._failure("cf", "@cf/zai-org/glm-5.3", 403, '{"errors":[{"message":"AiError: Model @cf/zai-org/glm-5.3 is not available on the Workers Free plan"}]}', 0) == "model")
check("401 drops the provider", pt._failure("groq", "m", 401, "", 0) == "provider")
check("OVH yearly 429 (retry-after 41593 s): model dropped", pt._failure("ovh", "m", 429, '{"message":"API rate limit exceeded"}', 41593) == "model")
check("Cloudflare neurons used up: provider dropped", pt._failure("cf", "m", 429, "you have used up your daily free allocation of 10,000 neurons", 0) == "provider")
check("Groq 'request too large' is not a rate limit", pt._failure("groq", "m", 429, "Request too large for model on output tokens per minute", 0) == "error")
check("gpt-oss off by default", not any("gpt-oss" in m for _, m in pt.candidates()))
check("Groq default = Qwen only", [m for p, m in L.Translator.candidates(pt) if p == "groq"] == ["qwen/qwen3.8-27b"])

print("FAILED" if fails else "ALL OK", fails)
sys.exit(1 if fails else 0)
