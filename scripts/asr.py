"""Speech to text for the bots: TinyASR (Telegram, GPL-3.0, https://github.com/dkaraush/tinyasr) or faster-whisper,
picked per language from the FLEURS benchmark (subs_lib.TINY_BETTER), with automatic fallback to whisper.
Turkish whisper = Bitig Large 1.0 (turkish-sa-asr, Apache-2.0; see bitig_transcribe), falling back to turbo.
Language: forced by the user, else detected once on the first speech (tinylid, else whisper)."""
import gzip, json, os, re, shutil, subprocess, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subs_lib as L

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
HF = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/"

def log(*a):
    print(*a, flush=True)

def tiny_bin():
    p = os.environ.get("TINYASR_BIN") or os.path.join(ROOT, "tools", "bin", "tinyasr-cli")
    return p if os.path.isfile(p) and os.access(p, os.X_OK) else None

def tiny_dir():
    d = os.environ.get("TINYASR_MODELS") or os.path.expanduser("~/.cache/tinyasr")
    os.makedirs(d, exist_ok=True)
    return d

def tiny_file(name):
    """models/<name>.gz from Hugging Face, unpacked into the cache dir (kept by actions/cache)."""
    out = os.path.join(tiny_dir(), name)
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out
    try:
        log("downloading TinyASR", name)
        with urllib.request.urlopen(HF + name + ".gz", timeout=300) as r, open(out + ".part", "wb") as f:
            with gzip.GzipFile(fileobj=r) as g:
                shutil.copyfileobj(g, f)
        os.replace(out + ".part", out)
        return out
    except Exception as e:
        log("TinyASR download failed", name, e)
        return None

def extract_wav(src, wav):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                    "-c:a", "pcm_s16le", wav], check=True)

def wav_to_f32(wav, f32):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", wav, "-f", "f32le", "-ac", "1", "-ar", "16000", f32], check=True)

def load_wav(wav):
    import numpy as np, wave
    with wave.open(wav) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0

# ---------------------------------------------------------------- TinyASR
def tiny_lid(f32):
    b = tiny_bin(); lid = tiny_file("tinylid.bin"); vad = tiny_file("silero_vad.onnx")
    if not (b and lid and vad):
        return None
    try:
        r = subprocess.run([b, "lid", lid, vad, f32], capture_output=True, text=True, timeout=600)
        code, p = r.stdout.split()[:2]
        log("tinylid:", code, p)
        return None if code == "none" else code.split("-")[0].lower()
    except Exception as e:
        log("tinylid failed", e)
        return None

def tiny_transcribe(f32, lang, context=""):
    b = tiny_bin(); pack = L.TINY_PACK.get(lang)
    if not (b and pack):
        return None
    model = tiny_file(pack + ".tzf"); vad = tiny_file("silero_vad.onnx")
    if not (model and vad):
        return None
    cmd = [b, "asr", model, vad, f32, lang]
    if context.strip():
        cp = f32 + ".ctx.txt"; open(cp, "w", encoding="utf-8").write(context); cmd.append(cp)
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    pieces = []
    for line in p.stdout:
        line = line.strip()
        if line.startswith("["):
            ws = json.loads(line)
            pieces.append([(w["start"], w["end"], ("" if w["join"] else " ") + w["text"]) for w in ws
                           if w["text"].strip()])
            if len(pieces) % 50 == 0:
                log(f"  tinyasr {pieces[-1][-1][1] if pieces[-1] else 0:.0f}s" if pieces[-1] else "  tinyasr ...")
    err = p.stderr.read(); p.wait()
    if p.returncode != 0:
        log("tinyasr failed:", err[-500:]); return None
    n = sum(len(x) for x in pieces)
    log(f"tinyasr: {n} words in {time.time() - t0:.0f}s ({pack}, {lang})")
    return pieces if n else None

# ---------------------------------------------------------------- whisper
def seg_piece(s, off=0.0):
    """Word tuples with an effective probability: a segment whisper itself doubts (avg_logprob < -1 or
    no_speech_prob > 0.6) caps its words at 0.3, so the cue is flagged as low confidence."""
    doubt = (s.avg_logprob is not None and s.avg_logprob < -1.0) or (s.no_speech_prob or 0) > 0.6
    ws = [(w.start + off, w.end + off, w.word, min(w.probability, 0.3) if doubt else w.probability)
          for w in (s.words or []) if w.word.strip()]
    return ws if ws else (s.start + off, s.end + off, s.text.strip(), 0.3 if doubt else None)

def whisper_chunk_cli(argv):
    """Child process for one chunk: asr.py --chunk <f32> <s0> <s1> <lang|-> <beam> <model> <threads> <out.json>"""
    f32, s0, s1, lang, beam, model, threads, out = argv
    import numpy as np
    from faster_whisper import WhisperModel
    m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=int(threads))
    s0, s1 = int(s0), int(s1)
    audio = np.memmap(f32, dtype=np.float32, mode="r")[s0:s1].copy()
    it, info = _transcribe(m, audio, language=None if lang == "-" else lang, vad_filter=True, beam_size=int(beam),
                           word_timestamps=True)
    pieces = [seg_piece(x, s0 / 16000) for x in it]
    json.dump({"lang": info.language, "pieces": pieces}, open(out, "w"))

def hot_kwargs():
    """Names from the user's «زمینه» (and known names in it) as whisper hotwords: WHISPER_HOTWORDS set by transcribe().
    ASR_INITIAL_PROMPT=1 also gives them as the first window's prompt."""
    hw = (os.environ.get("WHISPER_HOTWORDS") or "").strip()
    if not hw:
        return {}
    kw = {"hotwords": hw}
    if os.environ.get("ASR_INITIAL_PROMPT") == "1":
        kw["initial_prompt"] = hw + "."
    return kw

def _transcribe(m, audio, **kw):
    kw.update(hot_kwargs())
    try:
        return m.transcribe(audio, **kw)
    except TypeError:          # an old faster-whisper without hotwords
        kw.pop("hotwords", None)
        return m.transcribe(audio, **kw)

def cut_points(audio, chunk_sec=600, window=120, min_gap=0.3):
    """Chunk borders in the middle of silences (never inside speech), about every chunk_sec seconds."""
    from faster_whisper.vad import get_speech_timestamps, VadOptions
    sp = get_speech_timestamps(audio, VadOptions())
    gaps = [((sp[i]["end"] + sp[i + 1]["start"]) / 2 / 16000, (sp[i + 1]["start"] - sp[i]["end"]) / 16000)
            for i in range(len(sp) - 1) if (sp[i + 1]["start"] - sp[i]["end"]) / 16000 >= min_gap]
    total = len(audio) / 16000; cuts = []; t = chunk_sec
    while t < total - chunk_sec / 3:
        near = [g for g in gaps if abs(g[0] - t) <= window and (not cuts or g[0] > cuts[-1] + 60)]
        if near:
            best = max(near, key=lambda g: (min(g[1], 2.0), -abs(g[0] - t)))   # a real pause, close to the target
            cuts.append(best[0]); t = best[0] + chunk_sec
        else:
            t += window
    return cuts

def whisper_transcribe(wav, lang, model, beam, workers):
    import numpy as np
    audio = load_wav(wav)
    cores = os.cpu_count() or 4
    if workers <= 1 or len(audio) < 16000 * 900:
        from faster_whisper import WhisperModel
        m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=cores)
        if not lang:
            lang = whisper_detect(m, audio)
        it, info = _transcribe(m, audio, language=lang, vad_filter=True, beam_size=beam, word_timestamps=True)
        log("whisper language:", info.language, "duration:", round(info.duration))
        pieces = []
        for s in it:
            pieces.append(seg_piece(s))
            if len(pieces) % 100 == 0:
                log(f"  {s.end:.0f}s / {info.duration:.0f}s")
        return pieces, info.language
    # parallel: chunks cut at silences, each worker its own model and threads
    if not lang:
        from faster_whisper import WhisperModel
        lang = whisper_detect(WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=cores), audio)
    f32 = wav + ".f32"; audio.tofile(f32)
    cuts = cut_points(audio)
    bounds = [0] + [int(c * 16000) for c in cuts] + [len(audio)]
    jobs = [(f32, bounds[i], bounds[i + 1], lang, beam) for i in range(len(bounds) - 1)]
    threads = max(1, cores // workers)
    log(f"whisper parallel: {len(jobs)} chunks, {workers} workers x {threads} threads, cuts {[round(c) for c in cuts]}")
    # each chunk in its own process (separate model, its own threads); results merged in time order
    from concurrent.futures import ThreadPoolExecutor
    def one(k):
        f32_, s0, s1, lg, bm = jobs[k]; out = f"{wav}.chunk{k}.json"
        subprocess.run([sys.executable, os.path.abspath(__file__), "--chunk", f32_, str(s0), str(s1), lg or "-", str(bm),
                        model, str(threads), out], check=True)
        d = json.load(open(out)); os.remove(out)
        return [tuple(w) if isinstance(w, list) and w and not isinstance(w[0], list) else [tuple(x) for x in w]
                for w in d["pieces"]], d["lang"]
    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, range(len(jobs))))
    pieces = [p for r, _ in res for p in r]
    return pieces, lang

# ---------------------------------------------------------------- Bitig (Turkish)
# Bitig Large 1.0 (turkish-sa-asr, Apache-2.0): whisper-large-v3 fine-tuned for Turkish, CTranslate2 build.
# Trained WITHOUT timestamp tokens, so it never decodes long audio by itself: faster-whisper's
# BatchedInferencePipeline cuts the audio with Silero VAD into speech chunks of at most 30 s (the authors' --long
# mode), decodes each chunk with without_timestamps=True, and the timing comes from the VAD chunk borders plus the
# cross-attention word alignment (alignment_heads are in the model's config). words_to_cues then cuts ~6 s lines.
BITIG = "turkish-sa-asr/bitig-large-v1.0-ct2"
BITIG_REV = "dd4fc0082c84bbab00ce81f294944801956ca2ff"
TR_ASR_DEFAULT = "bitig"    # TR_ASR=turbo puts Turkish back on whisper turbo (CI bench 2027-01-01: WER 0.117 vs 0.181)
# phrases a fine-tuned whisper writes over music/silence (credits, outros): such a chunk is marked low confidence,
# so the ensemble's AI judge sees it as doubtful (and removes it when the other engine heard nothing real there)
STOCK_TR = re.compile(r"^\W*(altyaz\w*\b.*|izledi\w* i\w*in te\w*ekk\w*r\w*.*|abone ol\w*.*|"
                      r"bir sonraki (videoda|b\w*l\w*mde) g\w*r\w*\w*.*|m\.?\s?k\.?)\W*$", re.I)

def asr_engine(lang):
    """Which whisper build runs for a language: 'bitig' for Turkish (unless TR_ASR=turbo), else 'turbo' (the
    model given by WHISPER_MODEL / the workflow input)."""
    if lang != "tr":
        return "turbo"
    return "bitig" if (os.environ.get("TR_ASR") or TR_ASR_DEFAULT).strip().lower() == "bitig" else "turbo"

def bitig_dir():
    d = os.environ.get("BITIG_DIR") or os.path.expanduser(f"~/.cache/bitig/{BITIG_REV[:12]}")
    if not os.path.isfile(os.path.join(d, "model.bin")):
        from faster_whisper import download_model
        t = time.time(); log("downloading", BITIG, BITIG_REV[:7])
        download_model(BITIG, output_dir=d, revision=BITIG_REV)
        log(f"Bitig downloaded in {time.time() - t:.0f}s")
    return d

def split_piece(s, e, text, p, max_len=7.0):
    """A chunk without word timings: cut into <= max_len s pieces at word borders, time by characters."""
    ws = text.split()
    if e - s <= max_len or len(ws) < 2:
        return [(s, e, text, p)]
    n = int((e - s) // max_len) + 1; per = max(1, round(len(ws) / n)); out = []
    tot = sum(len(w) + 1 for w in ws); pos = 0
    for k in range(0, len(ws), per):
        part = ws[k:k + per]; ln = sum(len(w) + 1 for w in part)
        out.append((s + (e - s) * pos / tot, s + (e - s) * (pos + ln) / tot, " ".join(part), p)); pos += ln
    return out

def bitig_pieces(s):
    txt = (s.text or "").strip()
    piece = seg_piece(s)
    if txt and STOCK_TR.match(txt):
        log("  bitig stock phrase marked doubtful:", txt[:80])
        piece = [(w[0], w[1], w[2], 0.3) for w in piece] if isinstance(piece, list) else (*piece[:3], 0.3)
    if isinstance(piece, tuple):
        return [p for p in split_piece(*piece)]
    return [piece]

def bitig_transcribe(wav, beam):
    from faster_whisper import WhisperModel, BatchedInferencePipeline
    audio = load_wav(wav)
    t = time.time(); d = bitig_dir()
    m = WhisperModel(d, device="cpu", compute_type=os.environ.get("BITIG_COMPUTE", "int8"),
                     cpu_threads=os.cpu_count() or 4)
    log(f"Bitig loaded in {time.time() - t:.0f}s")
    kw = dict(language="tr", beam_size=beam, without_timestamps=True, word_timestamps=True,
              condition_on_previous_text=False, vad_filter=True, batch_size=int(os.environ.get("BITIG_BATCH", "8")))
    if os.environ.get("BITIG_HOTWORDS") == "1":     # the model was not trained with prompts: off unless asked
        it, info = _transcribe(BatchedInferencePipeline(m), audio, **kw)
    else:
        it, info = BatchedInferencePipeline(m).transcribe(audio, **kw)
    pieces = []
    for s in it:
        pieces += bitig_pieces(s)
        if len(pieces) % 100 == 0:
            log(f"  bitig {s.end:.0f}s / {info.duration:.0f}s")
    log(f"bitig: {len(pieces)} chunks in {time.time() - t:.0f}s (beam {beam})")
    return pieces

def whisper_detect(m, audio):
    try:
        lang, p, _ = m.detect_language(audio, vad_filter=True, language_detection_segments=2)
        log("whisper detect:", lang, round(p, 2)); return lang
    except Exception as e:
        log("whisper detect_language unavailable:", e); return None

def set_hotwords(lang, context):
    """WHISPER_HOTWORDS = names from «زمینه» («A = B» pairs, capitalized names the lexicon knows). ASR_HOTWORDS=0: off."""
    os.environ.pop("WHISPER_HOTWORDS", None)
    if os.environ.get("ASR_HOTWORDS", "1") == "0" or not (context or "").strip():
        return []
    names = []
    try:
        import lexicon
        lx = lexicon.get(lang) if lang else None
        if lx is not None:
            names = lx.hotwords(context)
    except Exception as e:
        log("lexicon hotwords failed:", e)
    if not names:
        names = [a for a, _ in L.context_glossary(context) if re.search(r"[A-Za-zÀ-ÿĞğİıŞşÇçÖöÜü]", a)]
    names = list(dict.fromkeys(names))[:30]
    if names:
        os.environ["WHISPER_HOTWORDS"] = ", ".join(names)
        log("whisper hotwords:", os.environ["WHISPER_HOTWORDS"])
    return names

# ---------------------------------------------------------------- entry
LAST = {}   # after transcribe(dual=True): primary/secondary pieces and engines, for scripts/ensemble.py

def transcribe(src, lang=None, model=None, context="", workdir="out", dual=False, tiny_first=()):
    """Returns (cues, lang, engine, conf). cues have the raw word-based timing (cleanup is done by the caller).
    tiny_first: languages where TinyASR runs first even when whisper/Bitig is the usual primary (the «متن اصلی»
    transcribe-only mode for tr, Ali 2027-01-01); a TinyASR failure falls back to the usual engine (Bitig for tr).
    dual: also run the other engine (TinyASR when whisper was primary and TinyASR has a pack for the language, or
    whisper when TinyASR was primary) and keep both word streams in LAST. A failing second pass is ignored."""
    os.makedirs(workdir, exist_ok=True)
    LAST.clear()
    model = model or os.environ.get("WHISPER_MODEL") or "large-v3-turbo"
    beam = int(os.environ.get("WHISPER_BEAM", "5"))
    workers = int(os.environ.get("WHISPER_WORKERS", "1"))
    force = (os.environ.get("ASR_ENGINE") or "auto").lower()
    wav = os.path.join(workdir, "_audio.wav"); extract_wav(src, wav)
    f32 = None
    t0 = time.time()
    if force != "whisper" and tiny_bin():
        f32 = os.path.join(workdir, "_audio.f32"); wav_to_f32(wav, f32)
        if not lang:
            lang = tiny_lid(f32)
    elif force != "whisper":
        log("TinyASR binary not available; using whisper")
    if not lang and force != "tinyasr" and asr_engine("tr") == "bitig":
        # no TinyASR language ID: detect first, so Turkish is routed to Bitig
        from faster_whisper import WhisperModel
        lang = whisper_detect(WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4),
                              load_wav(wav))
    set_hotwords(lang, context)
    engine = "whisper"
    pieces = None
    if f32 and lang and (force == "tinyasr" or L.pick_engine(lang) == "tinyasr"
                         or (force == "auto" and lang in tiny_first and lang in L.TINY_PACK)):
        pieces = tiny_transcribe(f32, lang, context)
        if pieces:
            engine = "tinyasr"
        else:
            log("TinyASR did not produce text; falling back to", "Bitig" if asr_engine(lang) == "bitig" else "whisper")
    whisper_ok = lambda lg: not lg or lg not in ("ku", "or", "ky")     # languages whisper does not know
    if not pieces and asr_engine(lang) == "bitig":
        try:
            pieces = bitig_transcribe(wav, int(os.environ.get("BITIG_BEAM") or beam))
            engine = "whisper:bitig-large-v1.0"
        except Exception as e:
            log("Bitig failed; using whisper", model, repr(e)[:300]); pieces = None
    if not pieces:
        pieces, det = whisper_transcribe(wav, lang if whisper_ok(lang) else None, model, beam, workers)
        lang = lang or det
        engine = f"whisper:{model}"
    t1 = time.time()
    info = {}
    if dual and force == "auto" and pieces:
        sec, sec_engine = None, ""
        try:
            secs = os.path.getsize(wav) / 32000            # 16 kHz mono s16
            budget = float(os.environ.get("ENSEMBLE_WHISPER_BUDGET", "9000"))   # whisper ~0.6x realtime on the runner
            if engine == "tinyasr" and whisper_ok(lang) and secs * 0.65 > budget:
                log(f"second engine skipped: whisper on {secs / 60:.0f} min would exceed {budget:.0f}s")
            elif engine == "tinyasr" and whisper_ok(lang):
                sec, _ = whisper_transcribe(wav, lang, model, beam, workers); sec_engine = f"whisper:{model}"
            elif engine != "tinyasr" and lang in L.TINY_PACK and tiny_bin():
                if not f32:
                    f32 = os.path.join(workdir, "_audio.f32"); wav_to_f32(wav, f32)
                sec = tiny_transcribe(f32, lang, context); sec_engine = "tinyasr"
            else:
                log(f"second engine: none available for {lang}")
        except Exception as e:
            log("second engine failed (ignored):", repr(e)[:300]); sec = None
        if sec:
            LAST.update(primary=pieces, secondary=sec, primary_engine=engine, secondary_engine=sec_engine)
            info = {"secondary": sec_engine, "secondary_seconds": round(time.time() - t1)}
            log(f"second engine {sec_engine}: done in {time.time() - t1:.0f}s")
    # word timings of the primary engine: make_subs splits an over-long cue at a real pause between words
    LAST["words"] = sorted((w[0], w[1]) for p in pieces if not isinstance(p, tuple) for w in p if w[2].strip())
    cues, conf = L.words_to_cues(pieces, with_conf=True)
    log(f"ASR done: engine={engine} lang={lang} cues={len(cues)} in {time.time() - t0:.0f}s")
    with open(os.path.join(workdir, "asr.json"), "w") as f:
        json.dump({"engine": engine, "lang": lang, "seconds": round(time.time() - t0),
                   "primary_seconds": round(t1 - t0), "cues": len(cues), **info}, f)
    for p in (f32, wav + ".f32"):
        if p and os.path.exists(p): os.remove(p)
    return cues, (lang or "en"), engine, conf

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--chunk":
    whisper_chunk_cli(sys.argv[2:]); sys.exit(0)
if __name__ == "__main__":
    # usage: asr.py <media> [lang]   -> prints SRT (debug/benchmark)
    c, l, e, _ = transcribe(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] != "auto" else None)
    print(L.to_srt(c))
