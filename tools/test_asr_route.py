"""Unit tests for the Turkish ASR routing in scripts/asr.py (no audio models, no network).
tr -> Bitig (TR_ASR=bitig, or the default when TR_ASR_DEFAULT is bitig), en/es -> whisper turbo; Bitig chunk timing.
run: python tools/test_asr_route.py"""
import os, sys, types, wave
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import asr, subs_lib as L

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name)
    fails += 0 if cond else 1

# --- routing table
os.environ["TR_ASR"] = "bitig"
check("tr -> bitig", asr.asr_engine("tr") == "bitig")
check("en -> turbo", asr.asr_engine("en") == "turbo")
check("es -> turbo", asr.asr_engine("es") == "turbo")
check("unknown language -> turbo", asr.asr_engine(None) == "turbo")
os.environ["TR_ASR"] = "turbo"
check("TR_ASR=turbo keeps tr on turbo", asr.asr_engine("tr") == "turbo")
os.environ.pop("TR_ASR")
check("default follows TR_ASR_DEFAULT", asr.asr_engine("tr") == asr.TR_ASR_DEFAULT)

# --- transcribe() routing with fake engines
def fake_wav(src, wav):
    with wave.open(wav, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\0\0" * 16000)
calls = []
asr.extract_wav = fake_wav
asr.tiny_bin = lambda: None
asr.bitig_transcribe = lambda wav, beam: calls.append(("bitig", beam)) or [[(0.5, 0.9, " merhaba", 0.9)]]
asr.whisper_transcribe = lambda wav, lang, model, beam, workers: (calls.append(("turbo", lang, model)) or
                                                                [[(0.5, 0.9, " hello", 0.9)]], lang)
os.environ["TR_ASR"] = "bitig"; os.environ["ASR_ENGINE"] = "auto"
for lang, want, eng in [("tr", "bitig", "whisper:bitig-large-v1.0"), ("en", "turbo", "whisper:large-v3-turbo"),
                        ("es", "turbo", "whisper:large-v3-turbo")]:
    calls.clear()
    cues, lg, engine, _ = asr.transcribe("x", lang, model="large-v3-turbo", workdir="/tmp/asr_route_test")
    check(f"transcribe {lang}: {want} ran, engine {engine}", calls and calls[0][0] == want and engine == eng)
# Bitig failing falls back to turbo
asr.bitig_transcribe = lambda wav, beam: (_ for _ in ()).throw(RuntimeError("no model"))
calls.clear()
_, _, engine, _ = asr.transcribe("x", "tr", model="large-v3-turbo", workdir="/tmp/asr_route_test")
check("Bitig failure -> whisper turbo", engine == "whisper:large-v3-turbo" and calls[0][0] == "turbo")

# --- VAD-chunk timing: Bitig segments carry the VAD chunk borders; words from the alignment
W = lambda s, e, t, p=0.9: types.SimpleNamespace(start=s, end=e, word=t, probability=p)
def seg(s, e, text, words=None, lp=-0.2, ns=0.01):
    return types.SimpleNamespace(start=s, end=e, text=text, words=words, avg_logprob=lp, no_speech_prob=ns)
chunk = seg(12.0, 40.0, "Bir iki üç dört beş altı yedi sekiz dokuz on on bir on iki on üç on dört on beş")
ps = asr.bitig_pieces(chunk)
check("chunk without words -> pieces <= 7 s", all(p[1] - p[0] <= 7.0 + 1e-6 for p in ps) and len(ps) >= 4)
check("pieces stay inside the VAD chunk and in order",
      ps[0][0] == 12.0 and abs(ps[-1][1] - 40.0) < 1e-6 and all(a[1] <= b[0] + 1e-6 for a, b in zip(ps, ps[1:])))
check("no text lost when splitting", " ".join(p[2] for p in ps) == " ".join(chunk.text.split()))
short = asr.bitig_pieces(seg(3.0, 6.5, "Kısa bir cümle."))
check("short chunk kept whole", len(short) == 1 and short[0][:3] == (3.0, 6.5, "Kısa bir cümle."))
ww = [W(50.2, 50.6, " Nereye"), W(50.7, 51.2, " gidiyorsun?"), W(53.0, 53.4, " Eve.")]
pw = asr.bitig_pieces(seg(50.0, 58.0, "Nereye gidiyorsun? Eve.", ww))
check("chunk with word timings -> word tuples", len(pw) == 1 and pw[0][0][:3] == (50.2, 50.6, " Nereye"))
cues = L.words_to_cues(pw + ps)
check("cues sorted with real word times", cues[0][0] == 12.0 and any(c[0] == 50.2 for c in cues)
      and all(c[1] - c[0] <= 7.0 + 1e-6 for c in cues))
st = asr.bitig_pieces(seg(90.0, 95.0, "Altyazı M.K.", [W(90.1, 91.0, " Altyazı"), W(91.1, 91.5, " M.K.")]))
check("stock phrase over silence marked low confidence", all(w[3] == 0.3 for w in st[0]))
ok = asr.bitig_pieces(seg(96.0, 98.0, "Altı kişi geldi.", [W(96.1, 96.5, " Altı"), W(96.6, 97.0, " kişi"),
                                                          W(97.1, 97.5, " geldi.")]))
check("ordinary line not marked", all(w[3] == 0.9 for w in ok[0]))

# --- «متن اصلی» (transcribe-only): tr = TinyASR only (no Bitig, no second engine); Bitig when TinyASR fails
os.environ["TR_ASR"] = "bitig"; os.environ["ASR_ENGINE"] = "auto"
asr.bitig_transcribe = lambda wav, beam: calls.append(("bitig", beam)) or [[(0.5, 0.9, " merhaba", 0.9)]]
asr.tiny_bin = lambda: "/bin/true"
asr.wav_to_f32 = lambda wav, f32: open(f32, "wb").write(b"\0" * 8)
tiny_out = {"v": [[(0.5, 0.9, " merhaba")]]}
asr.tiny_transcribe = lambda f32, lang, ctx="": calls.append(("tiny", lang)) or tiny_out["v"]
asr.tiny_lid = lambda f32: "tr"
calls.clear()
_, lg, engine, _ = asr.transcribe("x", "tr", model="large-v3-turbo", workdir="/tmp/asr_route_test", tiny_first={"tr"})
check("transcribe-only tr: TinyASR alone", [c[0] for c in calls] == ["tiny"] and engine == "tinyasr" and not asr.LAST.get("secondary"))
calls.clear()
_, lg, engine, _ = asr.transcribe("x", None, model="large-v3-turbo", workdir="/tmp/asr_route_test", tiny_first={"tr"})
check("transcribe-only, language detected as tr: TinyASR alone", [c[0] for c in calls] == ["tiny"] and lg == "tr")
tiny_out["v"] = None; calls.clear()
_, lg, engine, _ = asr.transcribe("x", "tr", model="large-v3-turbo", workdir="/tmp/asr_route_test", tiny_first={"tr"})
check("transcribe-only tr: TinyASR fails -> Bitig delivers", [c[0] for c in calls] == ["tiny", "bitig"] and engine == "whisper:bitig-large-v1.0")
tiny_out["v"] = [[(0.5, 0.9, " merhaba")]]; calls.clear()
_, lg, engine, _ = asr.transcribe("x", "tr", model="large-v3-turbo", workdir="/tmp/asr_route_test", dual=True)
check("normal / Persian-translation path tr: Bitig primary + TinyASR second", [c[0] for c in calls] == ["bitig", "tiny"]
      and asr.LAST.get("secondary_engine") == "tinyasr")
calls.clear()
_, lg, engine, _ = asr.transcribe("x", "en", model="large-v3-turbo", workdir="/tmp/asr_route_test", tiny_first={"tr"})
check("transcribe-only en: unchanged (whisper turbo, one engine)", [c[0] for c in calls] == ["turbo"])
import subprocess
ms = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "make_subs.py")).read()
check("make_subs passes tiny_first=tr only for --transcribe-only", 'TRANSCRIBE_TINY_LANGS", "tr"' in ms
      and 'if flag == "--transcribe-only" else set()' in ms and "tiny_first=tiny_first" in ms)

print("all ok" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
