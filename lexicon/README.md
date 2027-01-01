# Lexicon: Turkish / English / Spanish → Persian

Used by the subtitle pipeline (`scripts/lexicon.py`, switch off with `LEXICON=0`):

- **Speech check** (`scripts/ensemble.py`): a line both engines agree on but that contains a word that is neither a
  valid form (Turkish: Hunspell stem + suffix rule, Wiktionary inflections, frequency list) nor a known name
  (e.g. *Hamile* heard as *Amila*) is sent to the AI judge as doubtful.
- **Whisper hotwords** (`scripts/asr.py`): names from «زمینه» (`A = B` pairs and known names in it).
- **Translation** (`scripts/subs_lib.py`): every 20-line batch gets the matching idioms/greetings/proverbs, slang and
  swear words (with severity, so the Persian keeps the same strength), names and rarer words.
- **Names**: lexicon spellings of known given names (Cihan = جیهان, Aliye = عالیه, Enver = انور, Pakize = پاکیزه) win
  over the AI analysis; the user's own `A = B` pairs win over everything. Lines missing the spelling are re-translated.
- «گزارش» shows a 📚 line with what the lexicon contributed.

## Files

| file | content |
|---|---|
| `tr.db.gz`, `en.db.gz`, `es.db.gz` | SQLite (gzip, unpacked once to `~/.cache/farsi-subs-lexicon`): `forms` (all valid word forms, rank + frequency for the top 100,000 of the subtitle frequency list), `fa` (lemma → Persian), `phrases`, `slang` (severity 1 slang, 2 rude/derogatory, 3 vulgar/slur), `names`, Turkish `stems`/`sfx` (Hunspell rules) |
| `curated/<lang>.tsv` | hand-written entries (greetings, idioms, proverbs, swear words, names); win over everything; edit on GitHub |
| `llm/<lang>.tsv` | Persian filled by the bot's AI chain (Actions → **Lexicon fill (AI)**, `tools/lexicon_fill.py`); `source = llm` |
| `llm/<lang>.skip` | items the AI could not answer (not asked again) |

TSV format: `kind<TAB>source<TAB>Persian<TAB>extra` (kind = greeting / idiom / proverb / phrase / slang / name / word;
extra = severity for slang, m/f/u for names).

Persian sources inside the databases: `wikt` (direct Persian translation in English Wiktionary), `wikt-rev` (a Persian
Wiktionary entry glossed with the English word), `pivot-en` (Turkish/Spanish gloss → English → Persian; rough, the AI
fill redoes these for the top 40,000 forms).

## Rebuild

`tools/lexicon_build/build_lexicon.py <srcdir> lexicon/` with, in `<srcdir>`: `{tr,en,es}_full.txt` (FrequencyWords),
`tr_TR.aff/.dic`, `hs_en.txt`, `hs_es.txt` (Hunspell en_US / es_ES expanded with `unmunch.py`), `kc_{tr,en,es,fa}.jsonl`
(kaikki.org JSONL filtered with `kk_filter.py`), `ldnoobw_{tr,en,es}.txt`. The sources are not kept in the repo (~2 GB).

See `LICENSES.md`.
