"""Unit tests for scripts/lexicon.py and its use in ensemble.py / subs_lib.py / asr.py (no audio, no network).
run: python tools/test_lexicon.py"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import lexicon as X, ensemble as E, subs_lib as L

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

t0 = time.time()
tr = X.get("tr")
check("Turkish lexicon available", tr is not None)
tr.known("abc")
check(f"load time {time.time() - t0:.1f}s < 20s", time.time() - t0 < 20)

# --- morphology-aware valid words
for w in ("hamile", "Hamilesin", "geliyorum", "evlenme", "meselesiyle", "infaz", "edilecek", "eşliğinde",
          "alkışlar", "benzemesin", "Aliye'nin", "hâlâ", "konuşabilir"):
    check(f"tr known: {w}", tr.known(w))
for w in ("Amila", "gelyorum", "qwzrt", "işçiliğindex"):
    check(f"tr unknown: {w}", not tr.known(w))
check("unknown words in a misheard line", tr.unknown_words("Amila, niye böyle saçma sapan konuşuyorsun?") == ["Amila"])
check("context names are not unknown", tr.unknown_words("Alboran için infaz.", skip=["Alboran"]) == [])
check("correct line has no unknown word", tr.unknown_words("Hamile kıza niye böyle saçma sapan konuşuyorsun?") == [])

# --- names
nm = dict(tr.names_in(["Cihan Bey'im, ben gideyim.", "Enver'le o nikâh masasına", "Bak, Aliye!", "Şu, Pakize'nin evlenme meselesi"]))
check("names: Cihan = جیهان", nm.get("Cihan") == "جیهان")
check("names: Enver = انور (with suffix 'le)", nm.get("Enver") == "انور")
check("names: Aliye = عالیه", nm.get("Aliye") == "عالیه")
check("names: Pakize = پاکیزه", nm.get("Pakize") == "پاکیزه")
check("a common word at a sentence start is not a name ('Deniz' = sea)", "Deniz" not in dict(tr.names_in(["Deniz çok güzel."])))
check("Turkish given names from Wiktionary are known", tr.is_name("Kübra") and tr.is_name("Tilbe"))

# --- glossary for a batch
def gl(line, lex=tr):
    return {X.key_of(a, lex.lang): (b, n) for a, b, n in lex.glossary([line])}
g = gl("İyi akşamlar.")
check("İyi akşamlar -> عصر بخیر (not صبح بخیر)", "عصر بخیر" in g.get("iyi akşamlar", ("",))[0])
check("Hayırlı olsun -> مبارک باشه", gl("Hayırlı olsun.").get("hayırlı olsun", ("",))[0] == "مبارک باشه")
check("Allah aşkına -> تو رو خدا", gl("Allah aşkına?!").get("allah aşkına", ("",))[0] == "تو رو خدا")
g = gl("Siktir git lan!")
check("siktir git is profanity severity 3", "severity 3" in g.get("siktir git", ("", ""))[1])
check("'siktir' inside 'siktir git' is not listed twice", "siktir" not in g)
check("a common word with a rare slang sense is not profanity ('baş')", "baş" not in gl("Başım ağrıyor, baş belası."))
check("inflected idiom: 'Kafayı yedin mi' matches 'Kafayı yemek'", "kafayı yemek" in gl("Kafayı yedin mi sen?"))
check("rare word gets a Persian hint: infaz", gl("Alboran için infaz.").get("infaz", ("",))[0] == "اعدام")
check("persian() of an inflected form", (tr.persian("hamilesin") or ("",))[0] == "حامله")
check("hotwords from «زمینه»", tr.hotwords("Aliye = عالیه، Cihan ve Pakize evli") == ["Aliye", "Cihan", "Pakize"])

en, es = X.get("en"), X.get("es")
check("English idiom: break a leg", gl("Break a leg tonight!", en).get("break a leg", ("",))[0] == "موفق باشی")
check("English slang severity", "severity 3" in gl("Fuck you!", en).get("fuck you", ("", ""))[1])
check("English unknown word", en.unknown_words("I saw him yesterdy") == ["yesterdy"])
check("Spanish idiom: tomando el pelo", "me estás tomando el pelo" in gl("¡Me estás tomando el pelo!", es))
check("Spanish profanity: joder 3", "severity 3" in gl("¡Joder, tío!", es).get("joder", ("", ""))[1])
check("Spanish valid forms", es.known("vámonos") and es.known("embarazada") and not es.known("xqzt"))

# --- ensemble: an agreeing cue with an unknown word goes to the AI
def words(t0, text, step=0.4, prob=0.9):
    return [(round(t0 + k * step, 2), round(t0 + k * step + step * 0.8, 2), " " + w, prob) for k, w in enumerate(text.split())]
P = [words(0.0, "Amila niye böyle saçma konuşuyorsun"), words(5.0, "Çok sevindim")]
S = [words(0.0, "Amila niye böyle saçma konuşuyorsun"), words(5.0, "Çok sevindim")]
items, _, _ = E.plan(P, S, doubt=lambda t: tr.unknown_words(t))
check("agreeing cue with unknown word -> ai", items[0]["path"] == "ai" and items[0].get("lexdoubt") and items[0]["unk"] == ["Amila"])
check("clean agreeing cue stays agree", items[1]["path"] == "agree")
items0, _, _ = E.plan(P, S)
check("without lexicon both agree", [x["path"] for x in items0] == ["agree", "agree"])
pr = E.build_prompt(items, [0], "tr", "whisper", "tinyasr")
check("judge prompt lists A_unknown", '"A_unknown": ["Amila"]' in pr)

# --- translator prompt gets the lexicon section
T = L.Translator("", "tr", lambda *a: None); T.lex = tr
p = T.build_prompt(["İyi akşamlar.", "Hayırlı olsun."], [], [])
check("translation prompt has dictionary entries", "Dictionary entries" in p and "مبارک باشه" in p and "عصر بخیر" in p)
rep = L.report([(0, 2, "سلام")], lex_stats={"phrases": 3, "slang": 1, "names": 2, "words": 4, "doubtful_cues": 5})
check("report has the lexicon line", "📚 واژه‌نامه" in rep and "۵ خط" in rep)

# --- speed: unknown-word check per line (warm cache)
lines = ["Bütün Alboran'ın gözü önünde kaymakam plaket verirken alkışlar eşliğinde infaz edilecek."] * 50 + \
        [f"Bugün {w} çok güzel bir gün oldu, değil mi?" for w in ("hava", "deniz", "yemek", "film", "maç")] * 50
t = time.time()
for l in lines:
    tr.unknown_words(l); tr.glossary([l])
dt = (time.time() - t) / len(lines) * 1000
check(f"per line lexicon cost {dt:.2f} ms < 20 ms", dt < 20)

# --- off switch
os.environ["LEXICON"] = "0"
check("LEXICON=0 turns it off", X.get("tr") is None and not X.available("en"))
os.environ.pop("LEXICON")
import asr
os.environ.pop("WHISPER_HOTWORDS", None)
asr.set_hotwords("tr", "Aliye = عالیه، Cihan ve Pakize")
check("asr hotwords env", os.environ.get("WHISPER_HOTWORDS") == "Aliye, Cihan, Pakize")
check("asr hot kwargs", asr.hot_kwargs() == {"hotwords": "Aliye, Cihan, Pakize"})
asr.set_hotwords("tr", "")
check("no context -> no hotwords", "WHISPER_HOTWORDS" not in os.environ)

# --- lexicon fill: retry of skipped rows (only confident answers are filled) and the .skip -> .tsv move in the merge
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lexicon_fill as F, lexicon_merge as M
G, GM, QW, QC, KI = ("gemini", "gemini-3.5-flash"), ("cf", "@cf/google/gemma-4-26b-a4b-it"), ("groq", "qwen/qwen3.8-27b"), \
    ("cf", "@cf/qwen/qwen3.8-27b"), ("kilo", "prime-intellect/intellect-4:free")
check("retry: two models agree (alternatives overlap, ZWNJ/ي normalized)",
      (F.decide([(QW, "می‌رم / میرم"), (KI, "ميرم")]) or [""])[0].startswith("می‌رم"))
check("retry: the agreed alternative comes first", (F.decide([(QW, "الف / باران"), (KI, "باران")]) or [""])[0].startswith("باران"))
check("retry: two answers that differ are not filled", F.decide([(QW, "باران"), (KI, "برف")]) is None)
check("retry: one weak model alone is not filled", F.decide([(QW, "باران"), (KI, "?")]) is None)
check("retry: a strong model + an abstaining model is filled", F.decide([(G, "باران"), (KI, "?")]) is not None)
check("retry: a strong model + a contradicting model is not filled", F.decide([(G, "باران"), (KI, "برف")]) is None)
check("retry: strong, abstain, then a third that contradicts: not filled",
      F.decide([(G, "باران"), (KI, "?"), (QW, "برف")]) is None)
check("retry: the same model from two providers is one opinion", F.decide([(QW, "باران"), (QC, "باران")]) is None)
check("retry: everyone abstains: not filled", F.decide([(G, "?"), (GM, ""), (KI, "؟")]) is None)
check("retry: NAME and a word never agree", F.decide([(QW, "NAME: باران"), (KI, "باران")]) is None)
check("retry: 2 agree against a strong model: not filled (needs 3)",
      F.decide([(GM, "برف"), (QW, "باران"), (KI, "باران")]) is None)
check("retry: 3 agree against a strong model: filled",
      F.decide([(GM, "برف"), (QW, "باران"), (KI, "باران"), (G, "باران")]) is not None)
check("retry: a short form written in Persian letters is no answer (te = تی, ın = این)",
      F.decide([(G, "تی"), (QW, "تی")], "word", "te") is None and F.decide([(G, "این"), (KI, "این")], "word", "ın") is None)
check("retry: a short form needs a strong model among the agreeing ones",
      F.decide([(QW, "را"), (KI, "را")], "word", "yı") is None and F.decide([(G, "را"), (KI, "را")], "word", "yı") is not None)
check("retry: a short form is not filled by a strong model alone", F.decide([(G, "کی بود"), (KI, "?")], "word", "kim") is None)
check("retry: a longer word may sound like its Persian (loanword)", F.decide([(G, "دوست"), (KI, "دوست")], "word", "dost") is not None)
check("retry: gemma-4-26b on OpenRouter is as strong as on Cloudflare",
      F.strong(("openrouter", "google/gemma-4-26b-a4b-it:free")) and F.family(("openrouter", "google/gemma-4-26b-a4b-it:free")) == F.family(GM))
check("retry: OpenRouter gemma-4-26b and Cloudflare gemma-4-26b are one opinion",
      F.decide([(GM, "باران"), (("openrouter", "google/gemma-4-26b-a4b-it:free"), "باران")]) is None)
check("OpenRouter :free models only join the chain after the quality gate",
      all(("openrouter", m) not in L.Translator("", "tr", lambda *a: None).candidates() for m in L.OR_FREE_PENDING if m not in L.OR_FREE_PASSED))
_t = L.Translator("", "tr", lambda *a: None)
check("LLM7: a short free-allowance wait is a rate limit, an hours-long one ends LLM7 for the run, pro-only = that model",
      _t._failure("llm7", "gemma4:31b", 429, '{"error":{"code":"quota_exceeded","type":"insufficient_quota","retry_after":59}}', 59) == "rate"
      and _t._failure("llm7", "gemma4:31b", 429, '{"error":{"code":"quota_exceeded","retry_after":41315}}', 41315) == "provider"
      and _t._failure("llm7", "minimax-m3", 402, '{"error":{"type":"insufficient_quota","code":"pro_access_required"}}', 0) == "model")
check("LLM7: only its free models can ever be listed", all(m in L.LLM7_FREE for m in _t.LLM7_MODELS))
check("retry: latin answer is no answer", F.decide([(G, "rain"), (KI, "?")]) is None)
_tsv = M.HEADER + "\nword\tyağmur\tباران\tllm\nidiom\tkolay gelsin\tخسته نباشی\tllm\n"
_sk = "word\tyağmur\nword\tkar\nphrase\tkolay gelsin\nslang\tyağmur\n"
check("merge: filled rows leave .skip, every other line stays",
      M.drop_filled(M.merge_texts([_sk], "x/tr.skip"), M.filled_cats(_tsv, "lexicon/llm/tr.tsv")) == "word\tkar\nslang\tyağmur\n")
# three-model rule for forms the dictionary does not know (Ali 2026-12-31; nün = برهنه slipped through on two models)
_lt = X.Lexicon("tr")
check("dictionary: 'nün' and English 'street' are not Turkish dictionary words; hamile, sıkalım, evlerimizden are",
      not _lt.in_dictionary("nün") and not _lt.in_dictionary("street") and all(_lt.in_dictionary(w) for w in ("hamile", "sıkalım", "evlerimizden")))
check("dictionary: Spanish knows vale/coger, not 'street'", X.Lexicon("es").in_dictionary("vale") and X.Lexicon("es").in_dictionary("coger")
      and not X.Lexicon("es").in_dictionary("street"))
check("retry: nün = برهنه from two models (one strong) is not filled when three are needed",
      F.decide([(G, "برهنه"), (KI, "برهنه")], "word", "nün", need=3) is None)
check("retry: three different models giving the same meaning fill a non-dictionary form",
      F.decide([(G, "برهنه"), (KI, "لخت / برهنه"), (QW, "برهنه")], "word", "nünler", need=3) is not None)
check("retry: the same model on two providers is one opinion (2 opinions, not 3)",
      F.decide([(QW, "خیابان"), (QC, "خیابان"), (KI, "خیابان")], "word", "street", need=3) is None)
check("retry: a strong model alone never fills a non-dictionary form",
      F.decide([(G, "خیابان"), (KI, "?"), (QW, "?")], "word", "street", need=3) is None)
check("retry: family: Orca/BazaarLink free DeepSeek Flash = FreeModel deepseek-v4.1-flash-1017",
      F.family(("orca", "deepseek/deepseek-v4.1-flash-free")) == F.family(("freemodel", "deepseek-v4.1-flash-1017"))
      == F.family(("bazaarlink", "deepseek/deepseek-flash-free:free")) == F.family(("pollinations", "deepseek/deepseek-v4.1-flash-1017")))
import tempfile, shutil
_root = tempfile.mkdtemp(); os.makedirs(os.path.join(_root, "llm"))
_old_root = X.ROOT; X.ROOT = _root
open(os.path.join(_root, "llm", "tr.tsv"), "w").write(M.HEADER + "\nword\tnün\tبرهنه\tllm\nword\tyağmur\tباران\tllm\n")
open(os.path.join(_root, "llm", "tr.revoke"), "w").write("word\tnün\n")
check("revoke: a taken-back row is ignored by readers", X.revoked("tr") == {("word", "nün")})
open(os.path.join(_root, "llm", "tr.rechecked"), "w").write("word\tnün\t-\n")
check("revoke: a recheck that found no three-model answer keeps it taken back", X.revoked("tr") == {("word", "nün")})
open(os.path.join(_root, "llm", "tr.rechecked"), "w").write("word\tnün\tword\n")
check("revoke: a three-model refill brings the row back", X.revoked("tr") == set())
X.ROOT = _old_root; shutil.rmtree(_root)
check("merge: .revoke and .rechecked are unions", M.merge_texts(["word\ta\n", "word\tb\n"], "x/tr.revoke") == "word\ta\nword\tb\n"
      and M.merge_texts(["word\ta\t-\n", "word\ta\t-\n"], "x/tr.rechecked") == "word\ta\t-\n")
# Pollinations
_t = L.Translator("", "tr", lambda *a: None)
check("Pollinations: off without POLLINATIONS_KEY; only gate-passed models", not [x for x in _t.candidates() if x[0] == "pollinations"]
      and all(m in L.POLLINATIONS_EFFORT for m in L.POLLINATIONS_PASSED))
check("Pollinations: no gpt-oss / gpt-6 / grok / community models",
      not [m for m in L.POLLINATIONS_EFFORT if any(b in m for b in ("gpt-oss", "gpt-6", "grok", "community/"))])
check("Pollinations: 402 (pollen spent) drops the provider, invalid model drops the model, 429 cools",
      _t._failure("pollinations", "z-ai/glm-5.3", 402, '{"error":{"message":"Insufficient pollen balance"}}', 0) == "provider"
      and _t._failure("pollinations", "x/y", 400, '{"error":{"message":"Invalid model or alias"}}', 0) == "model"
      and _t._failure("pollinations", "z-ai/glm-5.3", 403, '{}', 0) == "provider"
      and _t._failure("pollinations", "z-ai/glm-5.3", 429, '{"error":"rate limited"}', 5) == "rate")
os.environ.update({"POLLINATIONS_KEY": "x", "CF_AI_TOKEN": "x", "CF_ACCOUNT_ID": "x", "GEMINI_KEY": "x"})
_t = L.Translator("", "tr", lambda *a: None); _t._models_cache["cf"] = None
_c = _t.candidates()
_pi = [i for i, x in enumerate(_c) if x[0] == "pollinations"]
check("Pollinations: after Gemini and Cloudflare gemma-4-26b, before Cloudflare qwen",
      not _pi or (_pi[0] > _c.index(("cf", "@cf/google/gemma-4-26b-a4b-it")) and _pi[-1] < _c.index(("cf", "@cf/qwen/qwen3.8-27b"))
                  and _pi[0] > max(i for i, x in enumerate(_c) if x[0] == "gemini")))
for _k in ("POLLINATIONS_KEY", "CF_AI_TOKEN", "CF_ACCOUNT_ID", "GEMINI_KEY"): os.environ.pop(_k, None)
_t = L.Translator("", "tr", lambda *a: None)
check("BazaarLink: off without BAZAARLINK_KEY; only :free models; never falls back to paid",
      not [x for x in _t.candidates() if x[0] == "bazaarlink"] and all(m.endswith(":free") for m in L.BAZAARLINK_PENDING + L.BAZAARLINK_PASSED)
      and _t._endpoint("bazaarlink")[1].get("X-Free-Fallback") == "false")
check("BazaarLink: 402 / spent daily units drop it, plain 429 cools",
      _t._failure("bazaarlink", "qwen/qwen3.7-flash:free", 402, "{}", 0) == "provider"
      and _t._failure("bazaarlink", "qwen/qwen3.7-flash:free", 429, '{"error":"daily free units exhausted"}', 0) == "provider"
      and _t._failure("bazaarlink", "qwen/qwen3.7-flash:free", 429, '{"error":"rate limit: 10 requests per minute"}', 6) == "rate")
_t = L.Translator("", "tr", lambda *a: None)
check("Vaaya: off without VAAYA_KEY; only its two free models; 402 / daily tokens drop it",
      not [x for x in _t.candidates() if x[0] == "vaaya"] and all(m in L.VAAYA_FREE for m in L.VAAYA_PASSED)
      and _t._failure("vaaya", "deepseek/deepseek-v4.1-flash:free", 429, '{"error":"daily token limit reached"}', 0) == "provider"
      and _t._failure("vaaya", "deepseek/deepseek-v4.1-flash:free", 429, '{"error":"30 requests per minute"}', 2) == "rate")
check("Vaaya gemma-4-26b = Cloudflare gemma-4-26b (one opinion, strong); Vaaya DeepSeek = FreeModel DeepSeek",
      F.family(("vaaya", "google/gemma-4-26b-a4b-it:free")) == F.family(GM) and F.strong(("vaaya", "google/gemma-4-26b-a4b-it:free"))
      and F.family(("vaaya", "deepseek/deepseek-v4.1-flash:free")) == F.family(("freemodel", "deepseek-v4.1-flash-1017")))
_t = L.Translator("", "tr", lambda *a: None)
check("dl.new: off without DLNEW_KEY; only DeepSeek V4.1 Flash 1214; 402 / weekly quota drop it, plain 429 cools",
      not [x for x in _t.candidates() if x[0] == "dlnew"] and L.DLNEW_PASSED == ["deepseek/deepseek-v4.1-flash-1214"]
      and all(m in L.DLNEW_FREE for m in L.DLNEW_PASSED)
      and _t._failure("dlnew", "deepseek/deepseek-v4.1-flash-1214", 402, "{}", 0) == "provider"
      and _t._failure("dlnew", "deepseek/deepseek-v4.1-flash-1214", 429, '{"error":{"message":"weekly token quota exceeded"}}', 0) == "provider"
      and _t._failure("dlnew", "deepseek/deepseek-v4.1-flash-1214", 429, '{"error":"slow down"}', 5) == "rate"
      and _t._failure("dlnew", "x/y", 400, '{"error":{"code":"model_not_allowed"}}', 0) == "model")
os.environ.update({"DLNEW_KEY": "x", "POLLINATIONS_KEY": "x", "CF_AI_TOKEN": "x", "CF_ACCOUNT_ID": "x", "GEMINI_KEY": "x"})
_t = L.Translator("", "tr", lambda *a: None); _t._models_cache["cf"] = None
_c = _t.candidates(); _d = _c.index(("dlnew", "deepseek/deepseek-v4.1-flash-1214"))
check("dl.new: right after Pollinations GLM-5.3, before Cloudflare qwen",
      _d == _c.index(("pollinations", "z-ai/glm-5.3")) + 1 and _d < _c.index(("cf", "@cf/qwen/qwen3.8-27b")))
for _k in ("DLNEW_KEY", "POLLINATIONS_KEY", "CF_AI_TOKEN", "CF_ACCOUNT_ID", "GEMINI_KEY"): os.environ.pop(_k, None)
check("dl.new DeepSeek 1214 = FreeModel DeepSeek 1017 = Vaaya DeepSeek (one opinion in the retry), not strong",
      F.family(("dlnew", "deepseek/deepseek-v4.1-flash-1214")) == F.family(("freemodel", "deepseek-v4.1-flash-1017"))
      == F.family(("vaaya", "deepseek/deepseek-v4.1-flash:free")) and not F.strong(("dlnew", "deepseek/deepseek-v4.1-flash-1214")))
_t = L.Translator("", "tr", lambda *a: None)
_E = ("edgeone", "@makers/deepseek-v4-pro")
check("EdgeOne: only DeepSeek V4 Pro (reasoning low, ~14k max tokens); quota answers / 402 drop it, plain 429 cools",
      list(L.EDGEONE_MODELS) == ["@makers/deepseek-v4-pro"] and L.EDGEONE_EFFORT[_E[1]] == "low"
      and _t._failure(*_E, 402, "{}", 0) == "provider"
      and _t._failure(*_E, 429, '{"error":{"message":"monthly token quota exceeded"}}', 0) == "provider"
      and _t._failure(*_E, 400, '{"error":"insufficient balance"}', 0) == "provider"
      and _t._failure(*_E, 429, '{"error":"slow down"}', 5) == "rate")
os.environ.update({"EDGEONE_KEY": "x", "GEMINI_KEY": "x"})
_t = L.Translator("", "tr", lambda *a: None)
check("EdgeOne: never in films or the normal fill, only as a retry opinion (late, after the strong models)",
      _E not in _t.candidates() and (_t.__setattr__("purpose", "lexicon") or _E not in _t.candidates())
      and (_t.__setattr__("retry_opinions", True) or _E in _t.candidates())
      and _t.candidates().index(_E) > _t.candidates().index(("gemini", _t.candidates()[0][1])))
L.RUN_TOKENS["edgeone"] = L.EDGEONE_RUN_TOKENS
check("EdgeOne: gone for the run once its run budget is used", _E not in _t.candidates())
L.RUN_TOKENS.pop("edgeone", None)
for _k in ("EDGEONE_KEY", "GEMINI_KEY"): os.environ.pop(_k, None)
check("EdgeOne DeepSeek V4 Pro is its own family (not V4.1 Flash), an ordinary opinion (not strong)",
      F.family(_E) not in (F.family(("dlnew", "deepseek/deepseek-v4.1-flash-1214")), F.family(("gemini", "gemini-3.5-flash")))
      and not F.strong(_E))
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "lexicon_fill.py"), encoding="utf-8").read()
check("EdgeOne: retry batches larger than EDGEONE_MAX_ITEMS leave it out; the retry turns it on",
      'len(items) > L.EDGEONE_MAX_ITEMS' in src and "tr.retry_opinions = a.retry_skips" in src and L.EDGEONE_MAX_ITEMS <= 15)
check("merge: .retried is a union", M.merge_texts(["word\ta\n", "word\tb\nword\ta\n"], "x/tr.retried") == "word\ta\nword\tb\n")

# --- self-continuing chain (Ali 2026-12-31): retry passes and the next-run decision (tools/lexicon_chain.py)
import lexicon_chain as C
_root = tempfile.mkdtemp(); os.makedirs(os.path.join(_root, "llm")); _old_root, _old_froot = X.ROOT, F.ROOT; X.ROOT = F.ROOT = _root
open(os.path.join(_root, "llm", "tr.tsv"), "w").write(M.HEADER + "\nword\tyağmur\tباران\tllm\n")
open(os.path.join(_root, "llm", "tr.skip"), "w").write("word\ta\nword\tb\nword\tyağmur\n")
open(os.path.join(_root, "llm", "tr.retried"), "w").write("word\ta\nword\tb\t2\n")
check("pass: untagged .retried lines are pass 1, tagged ones their pass",
      F.retried_keys("tr", 1) == {("word", "a")} and F.retried_keys("tr", 2) == {("word", "b")})
check("pass: no pass log = pass 1, nothing filled", F.current_pass() == 1 and F.pass_filled(1) == 0)
open(os.path.join(_root, "llm", F.PASSES), "w").write("filled\t1\t535\tseed\nstart\t2\tT\nfill\t2\ttr\tword\tx\nfill\t2\ttr\tword\ty\n")
check("pass: the log gives the current pass and its fills", F.current_pass() == 2 and F.pass_filled(1) == 535 and F.pass_filled(2) == 2)
check("pass: skip_left counts unresolved .skip rows only (a filled one moved)", F.skip_left("tr") == 2)
_st = F.skip_targets
F.skip_targets = lambda lang, n=None: {"word": [] if n == 2 else [{"src": "a"}], "phrase": [], "slang": [], "name": []}
check("pass: a finished pass that filled rows rolls over to the next", F.retry_plan(["tr"]) == (3, {"tr": 1}, True))
open(os.path.join(_root, "llm", F.PASSES), "w").write("start\t2\tT\n")
check("pass: a finished pass with no new fill is the end", F.retry_plan(["tr"]) == (2, {"tr": 0}, False))
open(os.path.join(_root, "llm", F.PASSES), "w").write(f"start\t{F.MAX_PASSES}\tT\nfill\t{F.MAX_PASSES}\ttr\tword\tx\n")
F.skip_targets = lambda lang, n=None: {"word": [], "phrase": [], "slang": [], "name": []}
check("pass: never more than MAX_PASSES passes", F.retry_plan(["tr"])[2] is False)
F.skip_targets = _st
X.ROOT, F.ROOT = _old_root, _old_froot; shutil.rmtree(_root)
_ok = {"langs": {"tr": {"todo": 40, "asked": 40, "filled": 5, "all_gone": False}}}
_gone = {"langs": {"tr": {"todo": 40, "asked": 10, "filled": 1, "all_gone": True}, "en": {"todo": 0, "asked": 0, "all_gone": False},
                   "es": {"todo": 9, "asked": 0, "filled": 0, "all_gone": False}}}
check("chain: normal rows left and progress -> next normal run", C.after("normal", 100, "success", _ok, {}, 60, 500, 0)[:2] == ("normal", "running"))
check("chain: normal stuck (no progress) -> the retry of .skip rows",
      C.after("normal", 10, "success", _ok, {}, 10, 500, 0)[:3] == ("retry", "running", 10))
check("chain: normal stuck stays stuck in later runs", C.after("retry", 500, "success", _ok, {"normal_stuck": 10}, 10, 400, 0)[:2] == ("retry", "running"))
check("chain: retry pass rows left -> next retry run", C.after("retry", 500, "success", _ok, {}, 0, 400, 0)[:2] == ("retry", "running"))
check("chain: retry done (no pending, no rollover) -> stop, done", C.after("retry", 500, "success", _ok, {}, 0, 0, 0)[:2] == ("none", "done"))
check("chain: every language lost all models -> stop, quota_exhausted", C.after("retry", 500, "success", _gone, {}, 0, 400, 0)[:2] == ("none", "quota_exhausted"))
check("chain: one language still had models -> go on", not C.run_exhausted({"langs": {"tr": _gone["langs"]["tr"], "es": _ok["langs"]["tr"]}}))
check("chain: a crashed fill (no summary) does not loop at once", C.after("retry", 500, "failure", None, {}, 0, 400, 0)[0] == "none")
check("chain: gate found nothing in this mode -> no same-mode re-dispatch, other mode yes",
      C.after("normal", 0, "skipped", None, {}, 0, 400, 0)[0] == "retry" and C.after("retry", 0, "skipped", None, {}, 0, 400, 0)[0] == "none")
check("watch: quota_exhausted waits COOLDOWN, then resumes", C.watch({"state": "quota_exhausted", "ts": 1000}, 0, 400, 1000 + 60)[0] == "none"
      and C.watch({"state": "quota_exhausted", "ts": 1000}, 0, 400, 1000 + C.COOLDOWN + 1)[0] == "retry")
check("watch: a lost chain is restarted; stopped by hand stays stopped; done stays done",
      C.watch({"state": "running"}, 5, 0, 0)[0] == "normal" and C.watch({"state": "stopped"}, 5, 400, 0)[0] == "none"
      and C.watch({"state": "done"}, 0, 0, 0) == ("none", "done"))

# --- reviewed AI answers (lexicon/reviewed/<lang>.tsv, Muse rows approved by Ali and the reviewer, 2027-01-01)
_root = tempfile.mkdtemp(); [os.makedirs(os.path.join(_root, d)) for d in ("llm", "reviewed", "curated")]
os.symlink(os.path.join(X.ROOT, "tr.db.gz"), os.path.join(_root, "tr.db.gz"))
_old_root, _old_froot = X.ROOT, F.ROOT; X.ROOT = F.ROOT = _root
open(os.path.join(_root, "llm", "tr.tsv"), "w").write(M.HEADER + "\nname\tpeter\tپتر\tm\nname\tlan\tبابا\t\n")
open(os.path.join(_root, "reviewed", "tr.tsv"), "w").write("# x\nname\tpeter\tپیتر\tm\nword\tada\tجزیره\t\nname\tlan\tلن\t\n")
open(os.path.join(_root, "curated", "tr.tsv"), "w").write("name\tlan\tمرتیکه\t\n")
open(os.path.join(_root, "llm", "tr.skip"), "w").write("word\tpeter\nword\tada\nword\tchffffff\n")
_lx = X.Lexicon("tr")
check("reviewed: beats llm (peter = پیتر), curated beats reviewed (lan = مرتیکه)",
      _lx.name_fa("Peter") == "پیتر" and _lx.overlay["name"]["peter"]["src"] == "reviewed" and _lx.name_fa("lan") == "مرتیکه")
check("reviewed: a word row is used for the word", _lx.persian("ada") == ("جزیره", "reviewed"))
check("reviewed: a name row also settles the skipped word form", ("word", "peter") in X.reviewed_resolved("tr"))
check("reviewed: settled .skip rows are never asked again (retry, normal fill, skip count)",
      F.skip_left("tr") == 1 and [i["src"] for i in F.skip_targets("tr", 1)["word"]] == ["chffffff"]
      and {("word", "peter"), ("word", "ada")} <= F.done_keys("tr"))
X.ROOT, F.ROOT = _old_root, _old_froot; shutil.rmtree(_root)
check("reviewed: the real files parse and every row has Persian",
      all(len(X._read_tsv(p)) == sum(1 for l in open(p, encoding="utf-8") if l.strip() and not l.startswith("#"))
          for p in (os.path.join(X.ROOT, "reviewed", f"{l}.tsv") for l in ("tr", "en", "es")) if os.path.exists(p)))

print("ALL PASSED" if not fails else f"FAILED {fails}")
sys.exit(1 if fails else 0)
