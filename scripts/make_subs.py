"""Make Persian ASS subtitles for a video.
1) If the file already has an English text subtitle track, use it.
2) Otherwise transcribe with faster-whisper on CPU.
3) Translate to Persian: free Google endpoint, offline Argos fallback.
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

SRC_LANG = "en"

def transcribe():
    from faster_whisper import WhisperModel
    m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    wav = "out/_audio.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", "0:a:0", "-ac", "1", "-ar", "16000", wav], check=True)
    import numpy as np, wave
    with wave.open(wav) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    it, info = m.transcribe(audio, vad_filter=True, beam_size=1)
    print("language:", info.language, "duration:", info.duration, flush=True)
    global SRC_LANG
    SRC_LANG = info.language or "en"
    segs = []
    for s in it:
        segs.append((s.start, s.end, s.text.strip()))
        if len(segs) % 100 == 0:
            print(f"  {ts(s.end)} / {ts(info.duration)}", flush=True)
    return segs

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
fa, i = [], 0
while i < len(texts):
    batch, size = [], 0
    while i + len(batch) < len(texts) and size + len(texts[i + len(batch)]) < 3500:
        size += len(texts[i + len(batch)]) + 1
        batch.append(texts[i + len(batch)])
    parts = translate("\n".join(batch)).split("\n")
    if len(parts) != len(batch):
        parts = [translate(t).replace("\n", " ") for t in batch]
    fa.extend(parts)
    i += len(batch)
    time.sleep(1)
    print(f"translated {i}/{len(texts)}", flush=True)

# --- write SRT (to keep) and ASS (to burn) ---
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
Style: Default,Vazirmatn,64,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3.5,1.5,2,80,80,60,178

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
