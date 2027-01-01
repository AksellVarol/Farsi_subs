"""CI benchmark for the speech-to-text setup (run by asr-bench.yml, no Telegram).
1) English 20 min: TinyASR vs whisper large-v3-turbo (beam 5) sequential vs parallel chunks (timing, boundary check)
2) Persian FLEURS dev utterances: WER of TinyASR vs whisper turbo
3) BENCH_TR=1: Turkish FLEURS dev utterances: WER and speed of Bitig Large 1.0 vs whisper turbo vs TinyASR
Writes a markdown summary to $GITHUB_STEP_SUMMARY."""
import csv, io, json, os, re, subprocess, sys, tarfile, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import asr, subs_lib as L

out = []
def md(s): out.append(s); print(s, flush=True)

def run(src, lang, engine, workers=1):
    os.environ["ASR_ENGINE"] = engine; os.environ["WHISPER_WORKERS"] = str(workers)
    t = time.time(); cues, lg, eng, conf = asr.transcribe(src, lang, workdir="bench_" + engine + str(workers))
    return cues, eng, time.time() - t, conf

def words(t):
    t = re.sub(r"[^\w\s]", " ", t.lower().replace("ي", "ی").replace("ك", "ک").replace("\u200c", " "))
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

md("## ASR benchmark")
t0 = time.time()
from faster_whisper import download_model
download_model(os.environ.get("WHISPER_MODEL", "large-v3-turbo"))
md(f"whisper model ready in {time.time() - t0:.0f}s (cache)")
md(f"cpu cores: {os.cpu_count()}, TinyASR binary: {'yes' if asr.tiny_bin() else 'NO'}")
secs = int(os.environ.get("BENCH_SECONDS", "1200"))
if os.environ.get("BENCH_EN", "1") == "1":
    url = "https://archive.org/download/pride_and_prejudice_librivox/prideandprejudice_01-03_austen_64kb.mp3"
    subprocess.run(["bash", "-c", f"curl -sL '{url}' -o en.mp3 && ffmpeg -v error -y -i en.mp3 -t {secs} -ac 1 -ar 16000 en.wav"], check=True)
    res = {}
    for name, eng, w in [("tinyasr", "tinyasr", 1), ("whisper seq", "whisper", 1), ("whisper 2x2 chunks", "whisper", 2)]:
        try:
            cues, e, dt, conf = run("en.wav", "en", eng, w)
            txt = " ".join(c[2] for c in cues); res[name] = txt
            low = sum(1 for c in conf if c is not None and c < L.LOW_CONF)
            md(f"- EN {secs // 60} min, {name}: {dt:.0f}s ({dt / secs:.2f}x realtime), engine {e}, {len(cues)} cues, {len(words(txt))} words, low-confidence cues {low}")
        except Exception as ex:
            md(f"- EN {name}: FAILED {ex!r}")
    if "whisper seq" in res and "whisper 2x2 chunks" in res:
        md(f"- parallel vs sequential word difference (WER of parallel against sequential): {wer(res['whisper seq'], res['whisper 2x2 chunks']):.3f}")
    if "whisper seq" in res and "tinyasr" in res:
        md(f"- tinyasr vs whisper-seq disagreement: {wer(res['whisper seq'], res['tinyasr']):.3f}")

if os.environ.get("BENCH_FA", "1") == "1":
    n = int(os.environ.get("BENCH_FA_N", "40"))
    base = "https://huggingface.co/datasets/google/fleurs/resolve/main/data/fa_ir/"
    refs = {}
    for row in csv.reader(io.TextIOWrapper(urllib.request.urlopen(base + "dev.tsv"), "utf-8"), delimiter="\t"):
        refs[row[1]] = row[2]
    got = []
    with urllib.request.urlopen(base + "audio/dev.tar.gz") as r, tarfile.open(fileobj=r, mode="r|gz") as tf:
        for m in tf:
            name = os.path.basename(m.name)
            if m.isfile() and name in refs:
                open(name, "wb").write(tf.extractfile(m).read()); got.append(name)
                if len(got) >= n: break
    lst = "fa_list.txt"; open(lst, "w").write("".join(f"file '{g}'\nfile 'sil.wav'\n" for g in got))
    subprocess.run("ffmpeg -v error -y -f lavfi -i anullsrc=r=16000:cl=mono -t 1.5 sil.wav && "
                   f"ffmpeg -v error -y -f concat -safe 0 -i {lst} -ac 1 -ar 16000 fa.wav", shell=True, check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", "fa.wav"], capture_output=True, text=True).stdout)
    ref = " ".join(refs[g] for g in got)
    for name, eng in [("tinyasr", "tinyasr"), ("whisper turbo", "whisper")]:
        try:
            cues, e, dt, _ = run("fa.wav", "fa", eng)
            md(f"- FA FLEURS dev ({len(got)} clips, {dur / 60:.1f} min) {name}: WER {wer(ref, ' '.join(c[2] for c in cues)):.3f}, {dt:.0f}s, engine {e}")
        except Exception as ex:
            md(f"- FA {name}: FAILED {ex!r}")

if os.environ.get("BENCH_TR", "0") == "1":
    # Turkish FLEURS dev (CC-BY 4.0): WER and speed of Bitig Large 1.0 vs whisper large-v3-turbo vs TinyASR
    n = int(os.environ.get("BENCH_TR_N", "60"))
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
    trl = lambda t: t.replace("İ", "i").replace("I", "ı").lower()     # Turkish casing before the common normalizer
    ref = trl(" ".join(refs[g] for g in got))
    md(f"### Turkish FLEURS dev: {len(got)} clips, {dur / 60:.1f} min")
    t0 = time.time(); asr.bitig_dir(); md(f"- Bitig model ready in {time.time() - t0:.0f}s (download or cache)")
    variants = [("tinyasr", "tinyasr", {}), ("whisper turbo beam 5", "whisper", {"TR_ASR": "turbo"}),
                ("bitig beam 5 (batched VAD chunks)", "whisper", {"TR_ASR": "bitig", "BITIG_BEAM": "5"})]
    for b in [x for x in os.environ.get("BENCH_TR_EXTRA_BEAMS", "1").split(",") if x.strip()]:
        variants.append((f"bitig beam {b}", "whisper", {"TR_ASR": "bitig", "BITIG_BEAM": b}))
    for name, eng, env in variants:
        old = {k: os.environ.get(k) for k in env}; os.environ.update(env)
        try:
            cues, e, dt, conf = run("tr.wav", "tr", eng)
            hyp = trl(" ".join(c[2] for c in cues))
            md(f"- TR {name}: WER {wer(ref, hyp):.3f}, {dt:.0f}s ({dt / dur:.3f}x realtime), engine {e}, {len(cues)} cues, "
               f"longest cue {max((c[1] - c[0] for c in cues), default=0):.1f}s")
        except Exception as ex:
            md(f"- TR {name}: FAILED {ex!r}")
        finally:
            for k, v in old.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v

s = os.environ.get("GITHUB_STEP_SUMMARY")
if s: open(s, "a").write("\n".join(out) + "\n")
