"""Unit tests for scripts/ensemble.py on synthetic word lists (no audio, no network).
run: python tools/test_ensemble.py"""
import os, sys, json
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import ensemble as E, subs_lib as L

def words(t0, text, step=0.4, prob=0.9, join=False):
    """'merhaba nasılsın' starting at t0 -> [(s, e, ' word', p)]"""
    out = []
    for k, w in enumerate(text.split()):
        out.append((round(t0 + k * step, 2), round(t0 + k * step + step * 0.8, 2), ("" if join and k else " ") + w, prob))
    return out

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name)
    fails += 0 if cond else 1

# --- normalization / similarity
check("norm strips punctuation, case, diacritics", E.norm("Merhaba, NASILSIN?") == ["merhaba", "nasilsin"])
check("norm unifies Arabic/Persian letters and ZWNJ", E.norm("مي‌روم كتاب") == E.norm("می روم کتاب"))
check("identical -> 1.0", E.similarity("Ben eve gidiyorum.", "ben eve gidiyorum") == 1.0)
check("one word of five differs -> 0.8", abs(E.similarity("a b c d e", "a b x d e") - 0.8) < 1e-9)
check("both empty agree, one empty disagrees", E.similarity("", "") == 1.0 and E.similarity("abc", "") == 0.0)

# --- flatten keeps tuple segments without words
fl = E.flatten([[(1.0, 1.4, " a", 0.9)], (2.0, 3.0, "whole segment", 0.3), [(0.1, 0.3, " z", None)]])
check("flatten sorts and keeps segment tuples", [w[2] for w in fl] == [" z", " a", " whole segment"])

# --- assign by time (with tolerance) and free words
cues = [(0.0, 2.0, "x"), (5.0, 7.0, "y")]
sec = words(0.2, "one two") + words(2.0, "edge") + words(3.2, "lost words here") + words(5.5, "three")
owned, free = E.assign(cues, sec)
check("words inside cues are owned", [w[2] for w in owned[0]] == [" one", " two", " edge"]
      and [w[2] for w in owned[1]] == [" three"])
check("words in the silence are free", E.text_of(free) == "lost words here")

# --- gap runs: only in a primary silence longer than 1 s
runs = E.gap_runs(cues, free)
check("gap run found in a 3 s silence", len(runs) == 1 and E.text_of(runs[0]) == "lost words here")
tight = [(0.0, 2.0, "x"), (2.6, 4.0, "y")]
_, free2 = E.assign(tight, words(2.25, "mm", step=0.1))
check("no gap cue in a 0.6 s silence", E.gap_runs(tight, free2) == [])
check("punctuation-only run ignored", E.gap_runs(cues, [(3.0, 3.5, " ...", 0.9)]) == [])
two = E.gap_runs([(0.0, 1.0, "x"), (10.0, 11.0, "y")], words(2.0, "first part") + words(6.0, "second part"))
check("a long pause splits gap runs", len(two) == 2)

# --- plan: agree / disagree / low confidence / gap
primary = [
    words(0.0, "Ben eve gidiyorum şimdi"),                 # 0 agree
    words(3.0, "Nerdesin Kemal abi"),                       # 1 disagree (name)
    words(6.0, "Bunu bilmiyorum", prob=0.2),               # 2 same text but primary low conf -> identical => agree
    words(9.0, "Yarın gel bakalım", prob=0.2),             # 3 small diff + low conf -> ai
    words(20.0, "Altyazı M.K."),                            # 4 hallucination, secondary heard nothing -> ai
]
secondary = [
    words(0.05, "ben eve gidiyorum şimdi", prob=None),
    words(3.05, "Nerdesin Kerem abi", prob=None),
    words(6.0, "bunu bilmiyorum", prob=None),
    words(9.0, "yarın gel bakarız", prob=None),
    words(13.0, "bu cümleyi whisper kaçırdı", prob=None),  # gap 10.x .. 20 -> gap cue
]
items, pc, pconf = E.plan(primary, secondary)
paths = [x["path"] for x in items]
check("plan paths", paths == ["agree", "ai", "agree", "ai", "gap", "ai"])
gap = items[4]
check("gap cue timed from secondary words", gap["s"] == "bu cümleyi whisper kaçırdı" and abs(gap["a"] - 13.0) < 0.06
      and gap["b"] <= 20.0 - L.MIN_GAP)
check("low confidence recorded", items[3]["plow"] and not items[1]["plow"])

# --- prompt contains both versions, neighbours and only the asked ids
ids = [i for i, x in enumerate(items) if x["path"] != "agree"]
pr = E.build_prompt(items, ids, "tr", "whisper", "tinyasr", "Kerem = کرم", [("Kerem", "کرم")])
check("prompt has both versions + context + names", "Nerdesin Kemal abi" in pr and "Nerdesin Kerem abi" in pr
      and "Kerem = کرم" in pr and "Turkish" in pr and json.dumps([str(i) for i in ids]) in pr)
rows = json.loads(pr[pr.index("Items:\n") + 7:])
check("±3 neighbours", rows[0]["before"] == ["Ben eve gidiyorum şimdi"] and len(rows[0]["after"]) == 3)

# --- parse
ans = E.parse_answer('```json\n{"1": "Nerdesin Kerem abi?", "3": "Yarın gel bakalım.", "4": "Bu cümleyi kaçırdı.", "5": "[nothing]"}\n```', ids)
check("parse answer", ans[1] == "Nerdesin Kerem abi?" and E.is_nothing(ans[5]))
try:
    E.parse_answer("[]", ids); check("parse rejects non-object", False)
except Exception:
    check("parse rejects non-object", True)

# --- apply
cues2, conf2, p2, st = E.apply(items, ans)
check("hallucination removed (secondary heard nothing)", all("Altyazı" not in c[2] for c in cues2))
check("gap filled", any(c[2] == "Bu cümleyi kaçırdı." for c in cues2) and st["gap_filled"] == 1)
check("AI choice used", cues2[1][2] == "Nerdesin Kerem abi?" and p2[1] == "ai")
check("stats", st["agreed"] == 2 and st["ai_resolved"] == 2 and st["ai_removed"] == 1 and st["unresolved"] == 0)
check("nothing flagged when AI answered close to a version", st["uncertain"] == 0 and all(c is None for c in conf2))
check("cues sorted and non-overlapping", all(cues2[k][1] <= cues2[k + 1][0] for k in range(len(cues2) - 1)))

# unanswered disagreement -> primary kept and flagged; unanswered gap -> dropped
cues3, conf3, p3, st3 = E.apply(items, {})
check("no answers: primary kept, flagged, gap dropped", [c[2] for c in cues3] == [L.words_to_cues([w])[0][2] for w in primary]
      and st3["unresolved"] == 3 and st3["gap_rejected"] == 1 and conf3.count(0.3) == 3)
# [nothing] on a confident primary line that engine B also heard -> kept, flagged
c4, f4, p4, s4 = E.apply(items, {1: "[nothing]"})
check("[nothing] on a heard line is not deleted", c4[1][2] == "Nerdesin Kemal abi" and f4[1] == 0.3)
# drifting answer (merged neighbours) rejected
c5, f5, p5, s5 = E.apply(items, {1: "Nerdesin Kerem abi " * 12})
check("implausibly long answer rejected", c5[1][2] == "Nerdesin Kemal abi" and p5[1] == "unresolved")
# a guess unlike either version stays flagged
c6, f6, p6, s6 = E.apply(items, {1: "Tamamen başka bir şey söyledi"})
check("guess unlike both versions flagged", f6[1] == 0.3)

# --- run(): fallbacks
class FakeTr:
    context = "Kerem = کرم"; names = [("Kerem", "کرم")]
    def __init__(self, reply=None, keys=True): self.reply, self.keys, self.calls = reply, keys, 0
    def providers(self): return [("fake", "m")] if self.keys else []
    def ask(self, prompt, parse, what=""):
        self.calls += 1
        if self.reply is None: raise RuntimeError("all providers down")
        return parse(self.reply(prompt))
log = lambda *a: None
check("no AI key -> None (single engine)", E.run(primary, secondary, FakeTr(keys=False), "tr", "w", "t", log) is None)
check("no secondary -> None", E.run(primary, None, FakeTr(), "tr", "w", "t", log) is None)
check("AI down -> None", E.run(primary, secondary, FakeTr(reply=None), "tr", "w", "t", log) is None)
def echo_b(prompt):
    rows = json.loads(prompt[prompt.index("Items:\n") + 7:])
    return json.dumps({r["id"]: (r["B"] or "[nothing]") for r in rows}, ensure_ascii=False)
r = E.run(primary, secondary, FakeTr(reply=echo_b), "tr", "whisper", "tinyasr", log)
check("run end to end", r is not None and r[2]["stats"]["gap_filled"] == 1 and r[2]["stats"]["ai_removed"] == 1
      and len(r[0]) == len(r[1]) == len(r[2]["cues"]))

# --- big synthetic film: 1500 cues, batching and speed
import random, time
random.seed(1)
vocab = "bir iki üç dört beş altı yedi sekiz dokuz on ev araba kitap su ekmek gel git bak".split()
P, S, t = [], [], 0.0
for k in range(1500):
    line = " ".join(random.choice(vocab) for _ in range(random.randint(2, 7)))
    P.append(words(t, line))
    s = line if random.random() < 0.7 else line.replace(line.split()[0], "xx", 1)
    S.append(words(t + 0.03, s, prob=None))
    t += 4.0
calls = []
class CountTr(FakeTr):
    def ask(self, prompt, parse, what=""):
        calls.append(1); return parse(echo_b(prompt))
t0 = time.time()
r = E.run(P, S, CountTr(), "tr", "whisper", "tinyasr", log)
st = r[2]["stats"]
check(f"1500-cue film: {st['agreed']} agreed, {st['ai_resolved']} AI, {len(calls)} calls in {time.time() - t0:.1f}s",
      st["agreed"] + st["ai_resolved"] == 1500 and len(calls) == -(-st["ai_asked"] // E.BATCH))

# --- report line and untranslated guard
rep = L.report([(0, 2, "سلام")], [], [], st)
check("report shows ensemble counts", "دو موتور" in rep and "توافق" in rep)
check("untranslated detects blank/identical/latin", L.untranslated(["Merhaba", "Nasılsın", "Evet", "1990"],
      ["", "Nasılsın", "سلام", "1990"]) == [0, 1])

# --- (a) source-language words left in Persian lines (real cases from a Turkish film)
check("fully Turkish line flagged", L.latin_left("Hayırdır Serin?") == ["Hayırdır", "Serin"])
check("mixed line flagged", L.latin_left("بیایید anlaşالیم") == ["anlaş"])
check("Turkish letters count", L.latin_left("گفت ğüş") == ["ğüş"])
check("OK, TV, numbers and short tokens allowed", L.latin_left("باشه OK، TV روشنه، ساعت 10:30 و A") == [])
check("name left in Latin flagged", L.latin_left("Mirza کجاست؟") == ["Mirza"])
src = ["Hayırdır Serin?", "Anlaşalım.", "Günaydın.", "Mirza nerede?", "Tamam.", "1990"]
fa_ = ["Hayırdır Serin?", "بیایید anlaşالیم", "صبح بخیر.", "Mirza کجاست؟", "OK", "1990"]
check("weak_lines catches identical / mixed / Latin name", L.weak_lines(src, fa_, [], "tr") == [0, 1, 3])
check("untranslated catches the same lines", L.untranslated(src, fa_, "tr") == [0, 1, 3])
check("Persian source never flagged for Latin", L.untranslated(["سلام OK"], ["سلام OK test"], "fa") == [])
check("leftover Latin name -> Persian spelling", L.fix_latin_names("Mirza'ya بگو", [("Mirza", "میرزا")]) == "میرزا بگو")

class EchoTr(L.Translator):
    """first provider echoes the source (the 1:19-1:56 failure), the second translates"""
    def __init__(self):
        super().__init__("", "tr", lambda *a: None); self.GEMINI_KEY = "x"; self.GEMINI_MODELS = ["echo", "good"]
        self.used = []
    def _call(self, provider, model, prompt):
        self.used.append(model)
        batch = json.loads(prompt[prompt.index("Lines to translate:\n") + 20:prompt.index("\n\nLater lines")])
        return json.dumps(batch if model == "echo" else ["ترجمه " + str(k) for k in range(len(batch))])
et = EchoTr()
r = et.translate(["Hayırdır Serin?", "Anlaşalım.", "Günaydın.", "Gel buraya."])
check("echoing provider rejected, next provider used", et.used[:2] == ["echo", "good"] and all("ترجمه" in v for v in r.values()))
et.ROT = 1
check("ROT=1 starts the retry on another provider", et.providers()[0][1] == "good")

# --- (c) whisper repetition loops
txt = ["Günaydın."] * 6 + ["Nasılsın?", "İyiyim.", "İyiyim.", "Günaydın."]
st_ = [0, 4, 8, 12, 16, 20, 30, 34, 38, 42]
check("6 repeats in 24 s -> 5 extras", L.repeat_loops(txt, st_) == [1, 2, 3, 4, 5])
check("two in a row is not a loop", L.repeat_loops(["a b", "a b", "c"], [0, 1, 2]) == [])
check("repeats spread over > 30 s are kept", L.repeat_loops(["Evet."] * 3, [0, 20, 40]) == [])
check("punctuation/case ignored", L.repeat_loops(["Günaydın.", "günaydın", "GÜNAYDIN!"], [0, 3, 6]) == [1, 2])
loopP = [words(100 + 4 * k, "Günaydın") for k in range(6)]
loopS = [words(100, "Günaydın", prob=None), words(108, "Ne oldu sana", step=0.1, prob=None)]
li, _, _ = E.plan(loopP, loopS)
check("loop repeats sent to AI as doubtful", [x.get("loop", False) for x in li] == [False] + [True] * 5
      and all(x["path"] == "ai" for x in li[1:]))
prl = E.build_prompt(li, [1, 2], "tr", "whisper", "tinyasr")
check("prompt marks repeats", '"A_repeat": true' in prl)
cl, _, _, sl = E.apply(li, {1: "Günaydın", 2: "Ne oldu sana", 3: "[nothing]", 4: "Günaydın", 5: "Günaydın"})
check("loop resolved: repeats only in A removed, B's real line kept",
      [c[2] for c in cl] == ["Günaydın", "Ne oldu sana"] and sl["ai_removed"] == 4)

# --- (d) names: ASR spelling variants map to one Persian spelling
nm = [("Aliye", "عالیه"), ("Mirza", "میرزا")]
check("variant 'Aliya' hits Aliye", L.name_hits("Aliya nerede?", nm) == [("Aliye", "عالیه")])
check("suffix 'Aliye'nin' hits", L.name_hits("Aliye'nin evi", nm) == [("Aliye", "عالیه")])
check("unrelated word does not hit", L.name_hits("Ali geldi, mirasyedi", nm) == [])
check("line with a variant but other Persian spelling is weak",
      L.weak_lines(["Aliya nerede?"], ["آلیا کجاست؟"], nm, "tr") == [0]
      and L.weak_lines(["Aliya nerede?"], ["عالیه کجاست؟"], nm, "tr") == [])
gt = L.Translator("", "tr", lambda *a: None); gt.add_analysis("", nm)
check("glossary for a variant line includes the name", ("Aliye", "عالیه") in gt.glossary_for(["Alya, gel!"]))
print("FAILED:" if fails else "ALL PASSED", fails)
if __name__ == "__main__":
    sys.exit(1 if fails else 0)
