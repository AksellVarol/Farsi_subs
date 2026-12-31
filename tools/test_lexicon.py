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
check("merge: .retried is a union", M.merge_texts(["word\ta\n", "word\tb\nword\ta\n"], "x/tr.retried") == "word\ta\nword\tb\n")

print("ALL PASSED" if not fails else f"FAILED {fails}")
sys.exit(1 if fails else 0)
