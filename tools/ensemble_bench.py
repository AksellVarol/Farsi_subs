"""CI check of the two-engine ensemble on real Turkish speech (run by asr-bench.yml when turkish=1, no Telegram).
Audio: Google FLEURS tr_tr dev utterances (CC-BY 4.0), joined with 1.5 s silences.
Reports: runtime of each engine and of the AI judge, WER against the FLEURS transcripts for whisper alone, TinyASR
alone and the merged result, agreement counts, a synthetic gap test (primary words removed for 20 s), then
make_subs.py end to end (ASR_ENSEMBLE=1) with its untranslated-line check."""
import csv, io, json, os, re, subprocess, sys, tarfile, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import asr, ensemble as E, subs_lib as L

out = []
def md(s): out.append(s); print(s, flush=True)

def words(t):
    t = re.sub(r"[^\w\s]", " ", t.casefold())
    return t.split()

def wer(ref, hyp):
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))

md("## Two-engine ensemble, Turkish (FLEURS tr_tr dev, CC-BY 4.0)")
n = int(os.environ.get("BENCH_TR_N", "30"))
base = "https://huggingface.co/datasets/google/fleurs/resolve/main/data/tr_tr/"
refs = {}
for row in csv.reader(io.TextIOWrapper(urllib.request.urlopen(base + "dev.tsv"), "utf-8"), delimiter="\t"):
    refs[row[1]] = row[2]
got = []
with urllib.request.urlopen(base + "audio/dev.tar.gz") as r, tarfile.open(fileobj=r, mode="r|gz") as tf:
    for m in tf:
        name = os.path.basename(m.name)
        if m.isfile() and name in refs and name not in got:
            open(name, "wb").write(tf.extractfile(m).read()); got.append(name)
            if len(got) >= n: break
open("tr_list.txt", "w").write("".join(f"file '{g}'\nfile 'sil.wav'\n" for g in got))
subprocess.run("ffmpeg -v error -y -f lavfi -i anullsrc=r=16000:cl=mono -t 1.5 sil.wav && "
               "ffmpeg -v error -y -f concat -safe 0 -i tr_list.txt -ac 1 -ar 16000 tr.wav", shell=True, check=True)
dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", "tr.wav"],
                           capture_output=True, text=True).stdout)
ref = " ".join(refs[g] for g in got)
md(f"- audio: {len(got)} clips, {dur / 60:.1f} min")

os.environ["ASR_ENGINE"] = "auto"
t0 = time.time()
cues, lang, eng, conf = asr.transcribe("tr.wav", "tr", workdir="ens_out", dual=True)
a = json.load(open("ens_out/asr.json"))
md(f"- primary {eng}: {a.get('primary_seconds')}s ({a.get('primary_seconds', 0) / dur:.3f}x realtime); "
   f"secondary {a.get('secondary', 'NONE')}: {a.get('secondary_seconds')}s "
   f"({(a.get('secondary_seconds') or 0) / dur:.3f}x realtime)")
P, S = asr.LAST.get("primary"), asr.LAST.get("secondary")
if not S:
    md("- **secondary engine produced nothing; ensemble not testable**")
else:
    ptxt = " ".join(c[2] for c in cues)
    stxt = " ".join(c[2] for c in L.words_to_cues(S))
    md(f"- WER whisper alone: {wer(ref, ptxt):.3f}; TinyASR alone: {wer(ref, stxt):.3f}; "
       f"disagreement between them: {wer(ptxt, stxt):.3f}")
    tr = L.Translator("", "tr", print)
    md(f"- AI providers available: {len(tr.providers())}")
    t1 = time.time()
    summary, names = tr.analyze([c[2] for c in cues]); tr.add_analysis(summary, names)
    t_an = time.time() - t1
    # lexicon off vs on on the same two transcripts (scripts/lexicon.py)
    import lexicon as X
    t1 = time.time(); lex = X.get("tr"); lex.known("abc"); t_load = time.time() - t1
    md(f"- lexicon load (unpack + open): {t_load:.1f}s")
    merged = {}
    for mode in ("off", "on"):
        tr.lex = lex if mode == "on" else None
        t1 = time.time()
        res = E.run(P, S, tr, "tr", asr.LAST["primary_engine"], asr.LAST["secondary_engine"], print)
        t_ens = time.time() - t1
        if not res:
            md(f"- lexicon {mode}: **ensemble returned None (fell back to single engine)**"); continue
        mc, mconf, det = res; st = det["stats"]
        merged[mode] = mc
        md(f"- lexicon {mode}: merged WER {wer(ref, ' '.join(c[2] for c in mc)):.3f} (previous merged 0.064); "
           f"AI items {st.get('ai_asked')}, AI judge {t_ens:.0f}s; lexicon check {st.get('lex_seconds', 0)}s, "
           f"{st.get('lex_doubtful', 0)} agreeing cues sent to the AI for unknown words")
        md(f"  - ensemble: {json.dumps(st)}")
        for d in [d for d in det["disputed"] if mode == "off" or d.get("unknown")][:10]:
            md(f"  - {d['path']} sim {d['sim']}: A=`{d['A']}` B=`{d['B']}` unknown={d.get('unknown')} -> `{d['answer']}`")
    md(f"- analysis {t_an:.0f}s")
    # synthetic mishearing as in the audit ('Hamile' heard as 'Amila' by both engines): a common word of 5+ letters
    # is replaced by a non-word in BOTH transcripts, so the engines agree; only the lexicon can flag it
    import collections
    def toks(pieces):
        return [w[2].strip(" .,!?").lower() for p in pieces if not isinstance(p, tuple) for w in p]
    both = collections.Counter(toks(P)) & collections.Counter(toks(S))
    pick = [w for w, c in both.most_common() if len(w) >= 6 and w.isalpha() and lex.known(w)][3:11]
    def mangle(w):
        return (w[1:] if w[0] in "hHkKgG" else w[:-2] + "x" + w[-1]).capitalize()
    swap = {w: mangle(w) for w in pick}
    def corrupt(pieces):
        outp = []
        for p in pieces:
            if isinstance(p, tuple):
                outp.append(p); continue
            outp.append([(w[0], w[1], (" " if w[2].startswith(" ") else "") + swap.get(w[2].strip(" .,!?").lower(), w[2].strip()), *w[3:])
                         if w[2].strip(" .,!?").lower() in swap else w for w in p])
        return outp
    Pc, Sc = corrupt(P), corrupt(S)
    md(f"- synthetic agreeing mishearings: {json.dumps(swap, ensure_ascii=False)}")
    for mode in ("off", "on"):
        tr.lex = lex if mode == "on" else None
        res3 = E.run(Pc, Sc, tr, "tr", "whisper (corrupted)", "tinyasr (corrupted)", print)
        if res3:
            txt = " ".join(c[2] for c in res3[0])
            left = sum(txt.count(v) for v in swap.values())
            n0 = sum(" ".join(c[2] for c in L.words_to_cues(Pc)).count(v) for v in swap.values())
            md(f"- synthetic, lexicon {mode}: {left} of {n0} non-words left after the judge; "
               f"WER {wer(ref, txt):.3f}; doubtful {res3[2]['stats'].get('lex_doubtful', 0)}")
    tr.lex = lex
    # synthetic gap: whisper loses 20 s of speech, TinyASR still has it
    gs, ge = dur * 0.3, dur * 0.3 + 20
    def cut(pieces):
        outp = []
        for p in pieces:
            if isinstance(p, tuple):
                if not (gs <= p[0] < ge): outp.append(p)
            else:
                ws = [w for w in p if not (gs <= w[0] < ge)]
                if ws: outp.append(ws)
        return outp
    full = " ".join(c[2] for c in L.words_to_cues(P) if gs <= c[0] < ge)
    tr.lex = None
    res2 = E.run(cut(P), S, tr, "tr", "whisper (20 s removed)", "tinyasr", print)
    if res2:
        inwin = [(c, x["path"]) for c, x in zip(res2[0], res2[2]["cues"]) if gs - 1 <= c[0] < ge + 1]
        filled = " ".join(c[2] for c, p in inwin)
        md(f"- synthetic gap window: {sum(1 for _, p in inwin if p == 'gap')} of {len(inwin)} cues there came from gap filling")
        md(f"- synthetic gap {gs:.0f}-{ge:.0f}s: gap_filled {res2[2]['stats']['gap_filled']} cues; "
           f"WER of the window vs whisper's original there: {wer(full, filled):.3f}")
    else:
        md("- synthetic gap: ensemble returned None")
md(f"- ASR + ensemble wall time: {time.time() - t0:.0f}s")

# make_subs end to end with the ensemble on (translation, untranslated guard, report line), lexicon on
t1 = time.time()
env = dict(os.environ, SUB_LANG="tr", ASR_ENSEMBLE="1", LEXICON="1")
p = subprocess.run([sys.executable, "scripts/make_subs.py", "tr.wav", "large-v3-turbo"], env=env,
                   capture_output=True, text=True)
md(f"- make_subs end to end (lexicon on): exit {p.returncode}, {time.time() - t1:.0f}s")
for line in p.stdout.splitlines():
    if line.startswith(("lexicon", "ensemble: {", "whisper hotwords", "completeness", "reading speed", "name fix",
                        "translator:")):
        md(f"  - `{line[:400]}`")
if p.returncode == 0:
    st = json.load(open("out/state.json"))
    srcs = [c[2] for c in st["cues"]]; fas = [c[3] for c in st["cues"]]
    md(f"- {len(fas)} cues, untranslated left: {len(L.untranslated(srcs, fas))}, blank: {sum(1 for t in fas if not t.strip())}")
    md("```\n" + L.report([(c[0], c[1], c[3]) for c in st["cues"]], [], st.get("low", []), st.get("asr_stats"),
                           st.get("lex_stats"), st.get("sub_stats")) + "\n```")
    md("```\n" + open("out/subtitles.fa.srt", encoding="utf-8").read()[:1500] + "\n```")
else:
    md("```\n" + (p.stdout[-3000:] + p.stderr[-3000:]) + "\n```")
print(p.stdout[-6000:])
s = os.environ.get("GITHUB_STEP_SUMMARY")
if s: open(s, "a").write("\n".join(out) + "\n")
