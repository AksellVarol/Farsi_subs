"""Make Persian ASS subtitles for a video.
1) If the file already has an English text subtitle track, use it.
2) Otherwise transcribe with faster-whisper on CPU.
3) Translate to Persian: Gemini with context (if GEMINI_KEY), else free Google endpoint, offline Argos fallback.
"""
import json, os, re, subprocess, sys, time

src, model = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "medium")
os.makedirs("out", exist_ok=True)

def ts(s):
    h, r = divmod(s, 3600); m, r = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{r:05.2f}"

def srt_time(s):
    h, r = divmod(s, 3600); m, r = divmod(r, 60); ms = int(round((r - int(r)) * 1000))
    return f"{int(h):02d}:{int(m):02d}:{int(r):02d},{ms:03d}"

def existing_english():
    p = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-select_streams", "s", src],
                       capture_output=True, text=True)
    streams = json.loads(p.stdout or "{}").get("streams", [])
    for s in streams:
        lang = (s.get("tags", {}) or {}).get("language", "")
        if s.get("codec_name") in ("subrip", "ass", "ssa", "mov_text", "webvtt") and lang in ("eng", "en", ""):
            out = "out/_en.srt"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", f"0:{s['index']}", out], check=True)
            return parse_srt(open(out, encoding="utf-8", errors="ignore").read())
    return None

def parse_srt(text):
    segs = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        tl = next((l for l in lines if "-->" in l), None)
        if not tl:
            continue
        a, b = [x.strip().replace(",", ".") for x in tl.split("-->")]
        def sec(t):
            h, m, s = t.split(":"); return int(h) * 3600 + int(m) * 60 + float(s.split()[0])
        body = " ".join(lines[lines.index(tl) + 1:])
        body = re.sub(r"<[^>]+>|\{[^}]+\}", "", body).strip()
        if body:
            segs.append((sec(a), sec(b), body))
    return segs

def write_out(segs, fa):
    """Write out/subtitles.fa.srt (to keep and fix) and out/_fa.ass (to burn)."""
    RLE, PDF = "\u202b", "\u202c"
    with open("out/subtitles.fa.srt", "w", encoding="utf-8") as f:
        for n, ((a, b, _), t) in enumerate(zip(segs, fa), 1):
            f.write(f"{n}\n{srt_time(a)} --> {srt_time(b)}\n{t.strip()}\n\n")

    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Vazirmatn,84,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4.5,2,2,80,80,55,178

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    with open("out/_fa.ass", "w", encoding="utf-8") as f:
        f.write(header)
        for (a, b, _), t in zip(segs, fa):
            t = t.strip().replace("\n", " ")
            if t:
                f.write(f"Dialogue: 0,{ts(a)},{ts(b)},Default,,0,0,0,,{RLE}{t}{PDF}\n")
    print("subtitles written:", len(segs))


def read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1256"):
        try:
            t = raw.decode(enc)
            if enc != "utf-16" or raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                return t.replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="ignore")

# Re-burn mode: a corrected Persian SRT is given, so skip transcription and translation.
if len(sys.argv) > 3 and sys.argv[3] == "--srt":
    segs = parse_srt(read_text(sys.argv[4]))
    if not segs:
        sys.exit("the SRT file has no readable lines")
    print("re-burn mode: using corrected SRT with", len(segs), "lines", flush=True)
    write_out(segs, [t for _, _, t in segs])
    sys.exit(0)

SRC_LANG = "en"

def transcribe():
    from faster_whisper import WhisperModel
    m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    wav = "out/_audio.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", "0:a:0", "-ac", "1", "-ar", "16000", wav], check=True)
    import numpy as np, wave
    with wave.open(wav) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    it, info = m.transcribe(audio, vad_filter=True, beam_size=1, word_timestamps=True)
    print("language:", info.language, "duration:", info.duration, flush=True)
    global SRC_LANG
    SRC_LANG = info.language or "en"
    segs = []
    # Build cues from word timings (more accurate than segment timings) and keep each cue short:
    # cut at sentence ends, or when a cue passes ~6 s / ~80 characters, or at a pause of 0.8 s+.
    for s in it:
        words = [w for w in (s.words or []) if w.word.strip()]
        if not words:
            segs.append((s.start, s.end, s.text.strip()))
            continue
        cur = []
        for w in words:
            if cur:
                txt = "".join(x.word for x in cur).strip()
                gap = w.start - cur[-1].end
                if (gap >= 0.8 or w.start - cur[0].start > 6 or len(txt) > 80
                        or (txt[-1:] in ".?!" and w.start - cur[0].start > 1.2)):
                    segs.append((cur[0].start, cur[-1].end, txt)); cur = []
            cur.append(w)
        if cur:
            segs.append((cur[0].start, cur[-1].end, "".join(x.word for x in cur).strip()))
        if len(segs) % 100 == 0:
            print(f"  {ts(s.end)} / {ts(info.duration)}", flush=True)
    # keep each cue on screen long enough to read, without running into the next one
    fixed = []
    for k, (a, b, t) in enumerate(segs):
        nxt = segs[k + 1][0] if k + 1 < len(segs) else b + 2
        b = min(max(b, a + 1.0), max(b, nxt - 0.05))
        fixed.append((a, b, t))
    print("cues:", len(fixed), flush=True)
    segs = fixed
    return segs

# Translate-only mode: an English SRT is given without a film; translate it, keep its timecodes.
TR_SRT = sys.argv[4] if len(sys.argv) > 4 and sys.argv[3] == "--translate" else None
if TR_SRT:
    segs = parse_srt(read_text(TR_SRT))
    if not segs:
        sys.exit("the SRT file has no readable lines")
    print("translate-only mode:", len(segs), "lines", flush=True)
else:
    segs = existing_english()
    print("using embedded subtitle" if segs else "transcribing with whisper", flush=True)
if not segs:
    segs = transcribe()

# --- translate: Google (free web endpoint) first, offline Argos as fallback ---
import urllib.request, urllib.parse

def google(text):
    data = urllib.parse.urlencode({"q": text}).encode()
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=fa&dt=t"
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        js = json.loads(r.read().decode())
    return "".join(x[0] for x in js[0] if x and x[0])

_argos = None
def argos(text):
    global _argos
    if _argos is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "argostranslate"], check=True)
        import argostranslate.package as pk, argostranslate.translate as at
        pk.update_package_index()
        avail = pk.get_available_packages()
        pairs = [("en", "fa")] + ([(SRC_LANG, "en")] if SRC_LANG != "en" else [])
        for a, b in pairs:
            pkg = next((x for x in avail if x.from_code == a and x.to_code == b), None)
            if pkg: pk.install_from_path(pkg.download())
        _argos = at
    def one(t):
        if SRC_LANG != "en":
            t = _argos.translate(t, SRC_LANG, "en")  # pivot through English
        return _argos.translate(t, "en", "fa")
    return "\n".join(one(t) for t in text.split("\n"))

use_google = os.environ.get("TRANSLATOR", "google") == "google"
def translate(text):
    global use_google
    if use_google:
        for attempt in range(4):
            try:
                return google(text)
            except Exception as e:
                print("google retry", attempt, e, flush=True); time.sleep(10 * (attempt + 1))
        print("Google unavailable, switching to offline Argos", flush=True)
        use_google = False
    return argos(text)

texts = [t.replace("\n", " ") for _, _, t in segs]

# --- Gemini: context-aware translation, 20 lines per call, same line count kept ---
GEMINI_KEY = (os.environ.get("GEMINI_KEY") or "").strip()
GEMINI_MODELS = [m for m in [os.environ.get("GEMINI_MODEL", "").strip(), "gemini-3.5-flash", "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.5-flash-lite"] if m]

def load_glossary(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "glossary.tsv")):
    g = []
    try:
        for line in open(path, encoding="utf-8"):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#") or "\t" not in line:
                continue
            src, dst = line.split("\t", 1)
            if src.strip() and dst.strip():
                g.append((src.strip(), dst.strip()))
    except FileNotFoundError:
        pass
    return g
GLOSSARY = load_glossary()
print("glossary entries:", len(GLOSSARY), flush=True)

def glossary_for(lines):
    import re as _re
    low = " ".join(lines).lower().replace("’", "'")
    out = []
    for a, b in GLOSSARY:
        key = a.lower().strip("¿?¡! ")
        if _re.search(r"(?<!\w)" + _re.escape(key) + r"(?!\w)", low):
            out.append((a, b))
    return out

FREEMODEL_KEY = (os.environ.get("FREEMODEL_KEY") or "").strip()
FREEMODEL_MODELS = ["deepseek-v4.1-flash-1017", "claude-haiku-5.5", "glm-5.3-flash"]
ZAI_KEY = (os.environ.get("ZAI_KEY") or "").strip()
ZAI_MODELS = ["glm-4.5-flash"]      # oldest free GLM on z.ai (Ali, 2026-12-12)
ORCA_KEY = (os.environ.get("ORCA_KEY") or "").strip()
ORCA_MODELS = ["deepseek/deepseek-v4.1-flash-free", "z-ai/glm-5.3-flash-free"]   # 50 free req/day
OR_KEY = (os.environ.get("OPENROUTER_KEY") or "").strip()
OR_MODELS = ["nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-lightning:free"]   # 50 free req/day
DEAD = set()          # models out of quota / unavailable for this run
HITS = {}             # 429 count per model

def build_prompt(batch, before, after):
    hits = glossary_for(batch)
    gl = ""
    if hits:
        gl = ("Glossary (preferred equivalents, not mandatory): when one of these phrases is used with its normal idiomatic meaning, "
              "prefer this Persian equivalent so the series stays consistent. But if the context is a joke, wordplay, "
              "or uses the literal meaning (e.g. someone misunderstands the idiom), ignore the glossary and translate "
              "so the context and the joke survive.\n"
              + "\n".join(f"- {a} = {b}" for a, b in hits) + "\n\n")
    prompt = gl + (
        "You translate film/TV subtitles into natural, fluent spoken Persian (Farsi) as used in Iranian dubbing.\n"
        "Translate meaning, idioms, jokes and tone, not word by word. Keep names as names. Keep lines short.\n"
        "Rules: translate every part of each line (never drop half of a title or sentence); do not add interjections "
        "or words that are not in the source (no extra آها، اینم، خب); use 'چطوری' only for 'how are you', "
        "for 'how did/does ...' use 'چطور'; sound natural, not like a dictionary "
        "(e.g. 'feeling a little sick' = 'یه کم مریض بودن'); 'OK' = 'باشه'.\n"
        "Never transliterate an English word into Persian letters: keep only real personal or place names as names; "
        "a common word used as a character or capitalized (e.g. 'Day', 'Today', 'Rain') is translated "
        "('Day' = 'امروز', 'I am Day' = 'من امروز هستم'). "
        "'Come on' when calling or urging someone (e.g. 'Come on, Biscuit') = 'بیا' or 'زود باش', "
        "'بی‌خیال' only when dismissing something. "
        "If the video teaches an idiom and then shows a story where it comes true or is taken literally "
        "(e.g. a real cake after 'It's a piece of cake'), translate the idiom literally in that story part "
        "('یه تیکه کیکه!') so the joke is understood; use the idiomatic meaning only in the explanation.\n"
        f"Return ONLY a JSON array of exactly {len(batch)} strings: one Persian line per input line, same order. "
        "Never merge, split, drop or add lines.\n\n"
        "Earlier lines (context only, do not translate):\n" + json.dumps(before, ensure_ascii=False) +
        "\n\nLines to translate:\n" + json.dumps(batch, ensure_ascii=False) +
        "\n\nLater lines (context only, do not translate):\n" + json.dumps(after, ensure_ascii=False)
    )
    return prompt

def _parse(txt, n):
    txt = txt.strip()
    if txt.startswith("```"):
        txt = txt.strip("`")
        txt = txt[txt.find("["):]
    txt = txt[txt.find("["):txt.rfind("]") + 1]
    out = json.loads(txt)
    if isinstance(out, list) and len(out) == n:
        return [str(x).replace("\n", " ").strip() for x in out]
    raise ValueError("wrong line count")

def _call(provider, model, prompt):
    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"}}
        hdr = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY}
    elif provider == "zai":
        url = "https://api.z.ai/api/paas/v4/chat/completions"
        body = {"model": model, "temperature": 0.3, "thinking": {"type": "disabled"},
                "messages": [{"role": "user", "content": prompt}]}
        hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + ZAI_KEY}
    elif provider == "orca":
        url = "https://api.orcarouter.ai/v1/chat/completions"
        body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
        hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + ORCA_KEY}
    elif provider == "openrouter":
        url = "https://openrouter.ai/api/v1/chat/completions"
        body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
        hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + OR_KEY,
               "X-Title": "farsi-subs"}
    else:
        url = "https://freemodel.in/v1/chat/completions"
        body = {"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]}
        hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + FREEMODEL_KEY,
               "User-Agent": "farsi-subs/1.0"}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=hdr)
    with urllib.request.urlopen(req, timeout=180) as r:
        js = json.loads(r.read().decode())
    if provider == "gemini":
        return js["candidates"][0]["content"]["parts"][0]["text"]
    return js["choices"][0]["message"]["content"]

def providers():
    out = []
    if GEMINI_KEY: out += [("gemini", m) for m in GEMINI_MODELS]
    if FREEMODEL_KEY: out += [("freemodel", m) for m in FREEMODEL_MODELS]
    if ORCA_KEY: out += [("orca", m) for m in ORCA_MODELS]
    if OR_KEY: out += [("openrouter", m) for m in OR_MODELS]
    if ZAI_KEY: out += [("zai", m) for m in ZAI_MODELS]
    return [x for x in out if x not in DEAD]

def gemini(batch, before, after):
    """Try every live model in order; on quota error move to the next model at once."""
    import urllib.error
    prompt = build_prompt(batch, before, after)
    last, count_err = "no model left", False
    for prov, model in providers():
        try:
            out = _parse(_call(prov, model, prompt), len(batch))
            print(f"  block ok via {prov}:{model}", flush=True)
            return out
        except urllib.error.HTTPError as e:
            last = f"{model}: HTTP {e.code}"
            if e.code in (401, 403):
                for x in providers():
                    if x[0] == prov: DEAD.add(x)      # bad key: drop this provider
            elif e.code == 404:
                DEAD.add((prov, model))
            elif e.code == 429:
                HITS[model] = HITS.get(model, 0) + 1
                if HITS[model] >= 2: DEAD.add((prov, model))   # daily quota gone
            print("  ", prov, last, flush=True)
        except ValueError as e:
            last, count_err = f"{model}: {e}", True
            print("  ", prov, last, flush=True)
        except Exception as e:
            last = f"{model}: {e}"
            print("  ", prov, last, flush=True)
    raise RuntimeError(("COUNT " if count_err else "") + last)

fa = [None] * len(texts)
use_gemini = bool(GEMINI_KEY or FREEMODEL_KEY or ORCA_KEY or OR_KEY or ZAI_KEY)

def do_block(i, n):
    """Translate texts[i:i+n]; split in half if models keep merging/dropping lines."""
    batch = texts[i:i + n]
    before, after = texts[max(0, i - 4):i], texts[i + n:i + n + 4]
    for attempt in range(2):
        if not providers():
            return False
        try:
            fa[i:i + n] = gemini(batch, before, after)
            return True
        except Exception as e:
            msg = str(e)
            print("block retry", attempt, msg, flush=True)
            if msg.startswith("COUNT") and n > 6:
                h = n // 2
                return do_block(i, h) & do_block(i + h, n - h)
            time.sleep(20)
    return False

if use_gemini:
    import urllib.error
    STEP, fails = 40, 0
    for i in range(0, len(texts), STEP):
        if not providers():
            print("all AI models used up, falling back to Google for the rest", flush=True)
            break
        if not do_block(i, min(STEP, len(texts) - i)):
            fails += 1
            if fails >= 3:
                print("AI translation unavailable, falling back to Google for the rest", flush=True)
                break
        print(f"ai translated {min(i + STEP, len(texts))}/{len(texts)}", flush=True)
        time.sleep(4)
    print("translator: AI for", sum(x is not None for x in fa), "of", len(texts), "lines", flush=True)

# --- whatever Gemini did not cover: Google, then Argos ---
todo = [k for k, x in enumerate(fa) if x is None]
i = 0
while i < len(todo):
    idx = []
    size = 0
    while i + len(idx) < len(todo) and size + len(texts[todo[i + len(idx)]]) < 3500:
        size += len(texts[todo[i + len(idx)]]) + 1
        idx.append(todo[i + len(idx)])
    batch = [texts[k] for k in idx]
    parts = translate("\n".join(batch)).split("\n")
    if len(parts) != len(batch):
        parts = [translate(t).replace("\n", " ") for t in batch]
    for k, t in zip(idx, parts):
        fa[k] = t
    i += len(idx)
    time.sleep(1)
    print(f"translated {i}/{len(todo)}", flush=True)

# same English line -> same Persian line everywhere (e.g. a sentence repeated at the start and the end)
first = {}
for k, t in enumerate(texts):
    key = re.sub(r"[^\w']+", " ", t.lower()).strip()
    if key and len(key) > 12:
        if key in first: fa[k] = fa[first[key]]
        else: first[key] = k
write_out(segs, fa)
