# Persian hardsub + link bots

Two Telegram bots run as GitHub Actions long-poll workflows (free, CPU only).

## Filmsubs (subtitle bot) – `telegram-poll.yml` → `subtitle.yml`
- Send a film (≤2 GB), a direct link, an audio file / voice, or an `.srt` / `.vtt`.
- Language buttons: ترکی، انگلیسی، فارسی، اسپانیایی، تشخیص خودکار، زبان دیگه (دستی). Caption shortcut: `زبان: ترکی`.
- Story context in the caption: `زمینه: ...` (tone, names, `Arthur = آرتور`), max 1500 chars. Ready rules: `قواعد: 1 3`.
- Speech to text (`scripts/asr.py`): per language the more accurate engine on FLEURS – [TinyASR](https://github.com/dkaraush/tinyasr)
  (GPL-3.0, Telegram) for Persian and ~50 other languages, faster-whisper `large-v3-turbo` (int8, beam 5, VAD) for
  English, Spanish, Turkish, French, German …; falls back to whisper automatically.
- Translation (`scripts/subs_lib.py`): one pass over the whole transcript (summary + one Persian spelling per name),
  then 20-line blocks with 4 lines before/after, story context and glossary; weak lines are re-translated once.
  Gemini → FreeModel → OrcaRouter → OpenRouter → Z.ai → Google → Argos.
- Lexicon (`lexicon/`, `scripts/lexicon.py`, Turkish/English/Spanish → Persian, CC BY-SA): unknown words in agreeing
  speech lines go to the AI judge, names from «زمینه» become whisper hotwords, each batch gets matching idioms / slang
  (with severity) / names, known name spellings are enforced; 📚 line in «گزارش». AI fill: Actions → **Lexicon fill (AI)**.
- Timing: reading speed as on isega.ro (cps, 17 / 21 limits), ends extended into silence for ASR cues only, two lines of ≤42 chars,
  overlaps fixed. Translate-only files keep their timecodes.
- Output: film (burned) or a direct link, plus Persian `.srt` and `.txt`. Audio input: `.srt` + `.txt` + original transcript.
- Edit commands as a reply to the bot's SRT (`scripts/sub_edit.py`): جایگزین، بازترجمه، متن، ادغام، تقسیم، حذف، مدت، زمان،
  جابجایی، قفل/باز، گزارش، زمینه، قواعد، برگشت، vtt، بسوزون. Edit state is stored encrypted on branch `subs-state`.

## Directly link (link bot) – `link-poll.yml` → `link.yml`
- Menu: ⬇️ دانلود (server buttons), 🎵 فقط صدا (audio link), 📝 متن گفتار (original or Persian, txt + srt).
- Online play link where the host streams inline: Pixeldrain, Tigris/Yeap (inline presigned URL). Picofile serves
  files as attachments only, so it gets no play link.

## Benchmark
Actions → **ASR benchmark**: TinyASR vs whisper timing (English), Persian FLEURS WER, and a full make_subs run.
