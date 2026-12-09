# Persian hardsub

Give it a film link, get the film back with burned-in Persian subtitles.

Actions → **Persian hardsub** → Run workflow → paste the link.
The finished file appears under **Releases** (plus a `.srt` file).

Pipeline: embedded English subs if present, else faster-whisper → Google Translate (free) → ffmpeg + Vazirmatn font.
