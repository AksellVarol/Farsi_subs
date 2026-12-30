# Lexicon data sources and licences

The databases are derived from the sources below. Because Wiktionary and FrequencyWords are share-alike, the
lexicon data as a whole (`*.db.gz`, `llm/`, `curated/`) is distributed under **CC BY-SA 4.0**.

| source | used for | licence |
|---|---|---|
| [Wiktionary](https://en.wiktionary.org) via [kaikki.org](https://kaikki.org) / wiktextract (Turkish, English, Spanish and Persian entries of English Wiktionary) | inflected forms, Persian translations, glosses, idioms, proverbs, greetings, slang/vulgar tags, given names | CC BY-SA 4.0 (and GFDL) |
| [FrequencyWords](https://github.com/hermitdave/FrequencyWords) by Hermit Dave (OpenSubtitles 2018 frequency lists, tr/en/es full) | word frequency and rank, valid forms | content CC BY-SA 4.0 (code MIT) |
| [List of Dirty, Naughty, Obscene and Otherwise Bad Words](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words) (tr, en, es) | profanity list | CC BY 4.0 |
| Hunspell en_US (SCOWL-based, as shipped in the LibreOffice dictionaries) | English valid forms | SCOWL / BSD-style permissive licence |
| Hunspell es_ES (RLA-ES, as shipped in the LibreOffice dictionaries) | Spanish valid forms | GPL-3.0 / LGPL-3.0 / MPL-1.1 (tri-licence) |
| Hunspell tr_TR (numeric-flag Turkish dictionary, hunspell-tr) | Turkish stems and suffix rules | MIT (hunspell-tr) |
| `curated/*.tsv` | hand-written subtitle renderings | CC BY-SA 4.0 |
| `llm/*.tsv` | Persian written by the AI chain (Gemini, FreeModel, OrcaRouter, OpenRouter, Z.ai) | CC BY-SA 4.0 |

Attribution: Wiktionary contributors; Hermit Dave and the OpenSubtitles.org community; LDNOOBW contributors;
Kevin Atkinson (SCOWL) and the LibreOffice dictionary maintainers; the RLA-ES project; the hunspell-tr authors.
