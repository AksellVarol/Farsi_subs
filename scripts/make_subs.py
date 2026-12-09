"""Make Persian ASS subtitles for a video.
1) If the file already has an English text subtitle track, use it.
2) Otherwise transcribe with faster-whisper on CPU.
3) Translate to Persian with Google Translate (free, via deep-translator).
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

def transcribe():
    from faster_whisper import WhisperModel
    m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    it, info = m.transcribe(src, vad_filter=True, beam_size=1)
    print("language:", info.language, "duration:", info.duration, flush=True)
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

# --- translate in batches (joined by newlines to keep calls few) ---
from deep_translator import GoogleTranslator
tr = GoogleTranslator(source="auto", target="fa")
texts = [t.replace("\n", " ") for _, _, t in segs]
fa = []
i = 0
while i < len(texts):
    batch, size = [], 0
    while i + len(batch) < len(texts) and size + len(texts[i + len(batch)]) < 4000:
        size += len(texts[i + len(batch)]) + 1
        batch.append(texts[i + len(batch)])
    for attempt in range(5):
        try:
            res = tr.translate("\n".join(batch)) or ""
            parts = res.split("\n")
            if len(parts) != len(batch):
                parts = [tr.translate(t) or t for t in batch]
            break
        except Exception as e:
            print("retry", e, flush=True); time.sleep(5 * (attempt + 1))
    else:
        parts = batch
    fa.extend(parts)
    i += len(batch)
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
