"""Make Persian subtitles for a film or an audio file.
1) If the file already has an English text subtitle track, use it (no speech recognition).
2) Otherwise speech to text (scripts/asr.py: TinyASR or faster-whisper, chosen per language).
3) Translate to Persian with the AI chain (story context, glossary), then Google, then offline Argos.
usage:
  make_subs.py <media> <model>                       film/audio -> out/subtitles.fa.srt/.txt, out/_fa.ass, out/state.json
  make_subs.py <media> <model> --srt fa.srt          re-burn mode: corrected Persian SRT/VTT, no translation
  make_subs.py none none --translate en.srt          translate-only (SRT or VTT), timecodes kept
  make_subs.py <media> <model> --transcribe-only     original-language subtitles only (out/subtitles.orig.*)
env: SUB_CONTEXT (story context), SUB_RULES ("1 3"), SUB_LANG (forced spoken language code),
     ASR_ENSEMBLE (1 = both speech engines + AI judge, scripts/ensemble.py; 0 = single engine),
     LEXICON (1 = tr/en/es lexicon: doubtful unknown words, names, idiom/slang glossary, scripts/lexicon.py; 0 = off)
"""
import json, os, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subs_lib as L

src = sys.argv[1]
model = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] not in ("", "none") else None
flag = sys.argv[3] if len(sys.argv) > 3 else ""
arg = sys.argv[4] if len(sys.argv) > 4 else ""
os.makedirs("out", exist_ok=True)
log = lambda *a: print(*a, flush=True)

RULES = [int(x) for x in L.to_ascii_digits(os.environ.get("SUB_RULES", "")).split() if x.isdigit()]
CONTEXT_RAW = (os.environ.get("SUB_CONTEXT") or "").strip()[:L.CONTEXT_MAX]
CONTEXT = L.full_context(CONTEXT_RAW, RULES)
FORCED = L.lang_code(os.environ.get("SUB_LANG", "")) if os.environ.get("SUB_LANG", "").strip() not in ("", "auto") else None
if CONTEXT: log("story context:", len(CONTEXT), "chars")

ASS_HEADER = """[Script Info]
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

def write_ass(cues, path="out/_fa.ass"):
    RLE, PDF = "\u202b", "\u202c"
    with open(path, "w", encoding="utf-8") as f:
        f.write(ASS_HEADER)
        for a, b, t in cues:
            lines = [l.strip() for l in t.strip().split("\n") if l.strip()]
            if lines:
                f.write(f"Dialogue: 0,{L.ass_time(a)},{L.ass_time(b)},Default,,0,0,0,,"
                        + "\\N".join(RLE + l + PDF for l in lines) + "\n")

def write_all(fa_cues, src_cues=None, lang="", mode="asr", engine="", low=(), asr_stats=None, lex_stats=None,
              sub_stats=None):
    open("out/subtitles.fa.srt", "w", encoding="utf-8").write(L.to_srt(fa_cues))
    open("out/subtitles.fa.txt", "w", encoding="utf-8").write(L.to_txt(fa_cues))
    write_ass(fa_cues)
    state = {"v": 1, "lang": lang, "mode": mode, "engine": engine, "context": CONTEXT_RAW, "rules": RULES,
             "locked": [], "hist": [], "low": list(low), **({"asr_stats": asr_stats} if asr_stats else {}),
             **({"lex_stats": lex_stats} if lex_stats else {}), **({"sub_stats": sub_stats} if sub_stats else {}),
             "cues": [[round(a, 3), round(b, 3), (src_cues[i][2] if src_cues else ""), t]
                      for i, (a, b, t) in enumerate(fa_cues)]}
    json.dump(state, open("out/state.json", "w", encoding="utf-8"), ensure_ascii=False)
    log("subtitles written:", len(fa_cues))

def write_orig(cues):
    open("out/subtitles.orig.srt", "w", encoding="utf-8").write(L.to_srt(cues))
    open("out/subtitles.orig.txt", "w", encoding="utf-8").write(L.to_txt(cues))

def existing_english():
    p = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-select_streams", "s", src],
                       capture_output=True, text=True)
    for s in json.loads(p.stdout or "{}").get("streams", []):
        lang = (s.get("tags", {}) or {}).get("language", "")
        if s.get("codec_name") in ("subrip", "ass", "ssa", "mov_text", "webvtt") and lang in ("eng", "en", ""):
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", f"0:{s['index']}", "out/_en.srt"], check=True)
            return L.parse_subs(L.read_text("out/_en.srt"))
    return None

# ---- re-burn mode: a corrected Persian SRT/VTT, no transcription, no translation
if flag == "--srt":
    segs = L.parse_subs(L.read_text(arg), keep_lines=True)
    if not segs:
        sys.exit("the SRT file has no readable lines")
    log("re-burn mode: using corrected subtitles with", len(segs), "lines")
    write_all(segs, None, mode="keep")
    sys.exit(0)

def lexicon_for(lang):
    """scripts/lexicon.py for tr/en/es (LEXICON=0 turns it off); None when missing or broken."""
    try:
        import lexicon, time as _t
        t0 = _t.time(); lx = lexicon.get(lang)
        if lx is not None:
            lx.known("a" * 3)      # unpack + open now, so the load time is measured once
            log(f"lexicon {lang}: ready in {_t.time() - t0:.1f}s")
        return lx
    except Exception as e:
        log("lexicon unavailable:", repr(e)[:200]); return None

def enforce_lex_names(tr, texts, lx, stats):
    """Name spellings: the user's «A = B» pairs > lexicon spellings of known given names > the AI analysis.
    Lexicon names found in the transcript join tr.names (the glossary and the weak-line name check use them)."""
    if lx is None or tr is None:
        return
    try:
        found = lx.names_in(texts)
    except Exception as e:
        log("lexicon names failed:", e); return
    mine = {a.lower() for a, _ in L.context_glossary(CONTEXT)}
    cur = list(getattr(tr, "names", []) or [])
    out, changed = [], 0
    for a, b in cur:
        if a.lower() not in mine:
            m = next((fb for fa_, fb in found if L._name_key(fa_) == L._name_key(a) or L.name_hits(a, [(fa_, fb)])), None)
            if m and m != b:
                b = m; changed += 1
        out.append((a, b))
    added = [(a, b) for a, b in found if a.lower() not in mine and not any(L._name_key(a) == L._name_key(x) for x, _ in out)]
    out += added
    tr.names = out
    tr.glossary = out + L.load_glossary()
    stats["names_enforced"] = changed + len(added)
    if changed or added:
        log(f"lexicon names: {changed} spellings changed, {len(added)} added: {(added + [])[:10]}")

# ---- source cues
engine, mode, conf = "", "asr", None
sub_stats = {}
lx, lex_stats = None, {}
tr, summary, names, analyzed, ens_stats = None, "", [], False, None
if flag == "--translate":
    segs = L.parse_subs(L.read_text(arg))
    if not segs:
        sys.exit("the subtitle file has no readable lines")
    log("translate-only mode:", len(segs), "lines")
    lang, mode, engine = FORCED or "en", "keep", "file"
else:
    segs = existing_english()
    if segs:
        log("using embedded subtitle"); lang, mode, engine = "en", "keep", "embedded"
    else:
        import asr
        dual = os.environ.get("ASR_ENSEMBLE", "1") == "1" and flag != "--transcribe-only"
        # «متن اصلی» (transcribe-only): Turkish = TinyASR alone (FLEURS tr WER 0.084, ~0.02x realtime), no Bitig,
        # no ensemble (Ali 2027-01-01 23:39); Bitig only when TinyASR fails. TRANSCRIBE_TINY_LANGS overrides ("" = off)
        tiny_first = set(os.environ.get("TRANSCRIBE_TINY_LANGS", "tr").replace(",", " ").split()) \
            if flag == "--transcribe-only" else set()
        segs, lang, engine, conf = asr.transcribe(src, FORCED, model, CONTEXT, dual=dual, tiny_first=tiny_first)
        if not segs:
            sys.exit("no speech found")
        if asr.LAST.get("secondary"):
            # both engines ran: agreeing lines stay, the AI decides the rest and fills what the primary missed
            try:
                import ensemble
                tr = L.Translator(CONTEXT, lang, log)
                lx = lexicon_for(lang); tr.lex = lx
                if tr.providers():
                    if os.environ.get("SUB_ANALYZE", "1") == "1":
                        summary, names = tr.analyze([" ".join(t.split()) for _, _, t in segs])
                        tr.add_analysis(summary, names); analyzed = True
                        enforce_lex_names(tr, [" ".join(t.split()) for _, _, t in segs], lx, lex_stats)
                    res = ensemble.run(asr.LAST["primary"], asr.LAST["secondary"], tr, lang,
                                       asr.LAST["primary_engine"], asr.LAST["secondary_engine"], log)
                    if res:
                        segs, conf, detail = res
                        ens_stats = detail["stats"]
                        if "lex_doubtful" in ens_stats:
                            lex_stats["doubtful_cues"] = ens_stats["lex_doubtful"]
                        json.dump(detail, open("out/ensemble.json", "w", encoding="utf-8"), ensure_ascii=False)
                        try:
                            a = json.load(open("out/asr.json")); a["ensemble"] = ens_stats
                            json.dump(a, open("out/asr.json", "w"))
                        except Exception:
                            pass
                        log(L.ensemble_line(ens_stats))
                else:
                    log("ensemble: no AI key -> single engine")
            except Exception as e:
                log("ensemble failed, single engine kept:", repr(e)[:300])
if mode == "asr" and segs:
    # whisper repetition loops left over (single engine, or the AI kept them): same line 3+ times within 30 s
    loops = set(L.repeat_loops([t for _, _, t in segs], [a for a, _, _ in segs]))
    if loops:
        log(f"repetition loops: {len(loops)} repeated lines removed")
        segs = [c for k, c in enumerate(segs) if k not in loops]
        if conf: conf = [c for k, c in enumerate(conf) if k not in loops]
        if ens_stats is not None: ens_stats["loops_removed"] = len(loops)
segs = L.fix_overlaps(segs)
if flag == "--transcribe-only":
    write_orig(L.cleanup(segs, mode))
    json.dump({"lang": lang, "engine": engine}, open("out/orig.json", "w"))
    log("transcribe-only: done", lang, engine)
    sys.exit(0)

texts = [" ".join(t.split()) for _, _, t in segs]
if lang == "fa":
    log("spoken language is Persian: no translation needed")
    fa = texts[:]
else:
    tr = tr or L.Translator(CONTEXT, lang, log)
    if tr.lex is None and lx is None:
        lx = lexicon_for(lang)
    tr.lex = tr.lex or lx
    lx = tr.lex
    # 1) read the whole file first: story summary + one Persian spelling per name (merged with the user's context)
    if not analyzed:
        summary, names = tr.analyze(texts) if os.environ.get("SUB_ANALYZE", "1") == "1" else ("", [])
        tr.add_analysis(summary, names)
    enforce_lex_names(tr, texts, lx, lex_stats)     # again on the final lines (the AI judge may have fixed names)
    # 2) translate in blocks of 20 with 4 lines before/after
    res = tr.translate(texts)
    fa = [res.get(i, texts[i]) for i in range(len(texts))]
    names = getattr(tr, "names", names) or names     # the user's «A = B» pairs + the analysis names (with variants)
    # 3) one more AI pass on weak lines (empty, untranslated, source words left, odd length, a name not spelled as
    #    decided) - started on another provider than the first pass
    weak = L.weak_lines(texts, fa, names, lang)
    if weak and tr.providers():
        log(f"re-translating {len(weak)} weak lines")
        tr.ROT = 1
        again = tr.translate(texts, weak)
        for i, t in again.items():
            if t and t.strip() and (not (fa[i] or "").strip() or len(L.latin_left(t)) <= len(L.latin_left(fa[i]))): fa[i] = t
        log(f"weak lines left: {len(L.weak_lines(texts, fa, names, lang))}")
    # 4) no line may stay blank, untranslated or with source words: another provider, then Google/Argos line by
    #    line, then known names put into Persian letters
    left = L.untranslated(texts, fa, lang)
    if left:
        log(f"untranslated lines: {len(left)} -> one more try")
        if tr.providers():
            tr.ROT = 2
            for i, t in tr.translate(texts, left).items():
                if t and t.strip() and (not (fa[i] or "").strip() or len(L.latin_left(t)) <= len(L.latin_left(fa[i]))): fa[i] = t
        for i in L.untranslated(texts, fa, lang):
            try:
                t = tr.plain(texts[i]).replace("\n", " ").strip()
                if t and (not fa[i] or len(L.latin_left(t)) <= len(L.latin_left(fa[i]))): fa[i] = t
            except Exception as e:
                log("fallback failed:", e)
        fa = [L.fix_latin_names(t, names) if t else t for t in fa]
        for i, t in enumerate(fa):
            if not (t or "").strip(): fa[i] = texts[i]     # only if every translator failed
        rest = L.untranslated(texts, fa, lang)
        log(f"untranslated lines left: {len(rest)}" + (f" {rest[:20]}" if rest else ""))
    # 5) completeness: a line much shorter than its source probably lost a clause -> AI check in batches of 25,
    #    which returns the full translation of the lines it finds incomplete (or in the wrong person)
    if os.environ.get("SUB_COMPLETE", "1") == "1":
        import time as _t
        t0 = _t.time()
        sus = L.incomplete_lines(texts, fa, lang)
        sub_stats.update(comp_flagged=len(sus), comp_fixed=0)
        if sus and tr.providers():
            tr.ROT = 0
            for i, t in tr.verify_complete(texts, fa, sus).items():
                old = fa[i] or ""
                if t and not L.latin_left(t) and L.chars(t) >= 0.9 * L.chars(old) and t != old:
                    fa[i] = t; sub_stats["comp_fixed"] += 1
        sub_stats["comp_left"] = len(set(L.incomplete_lines(texts, fa, lang)) & set(sus))
        log(f"completeness: {len(sus)} suspicious, {sub_stats['comp_fixed']} re-translated, "
            f"{sub_stats['comp_left']} still short ({_t.time() - t0:.0f}s)")
    fa = L.fix_name_confusions(texts, fa, lx, names, sub_stats, log)
    tr.ROT = 0
    fa = L.same_line_same_translation(texts, fa)
    if lx is not None:
        lex_stats.update({k: v for k, v in lx.report_stats().items() if k in ("phrases", "slang", "names", "words",
                                                                             "glossary_batches", "unknown", "tokens")})
        log("lexicon: " + json.dumps(lex_stats))
    json.dump({"summary": summary, "names": names, "weak": weak, "lexicon": lex_stats}, open("out/analysis.json", "w"),
              ensure_ascii=False)
# reading speed is measured on the Persian text: ASR cues get their ends extended into silence, files keep their times
# Too fast: the end is extended into the gap, then the cue is split in two at a clause boundary; nothing is cut.
words = None
if mode == "asr":
    try:
        import asr as _asr
        words = _asr.LAST.get("words")
    except Exception:
        words = None
info = {}
fa_cues = L.cleanup([(a, b, t) for (a, b, _), t in zip(segs, fa)], mode, words, info)
origin = info.get("origin") or list(range(len(fa_cues)))
sub_stats.update(info.get("stats", {}))
log("reading speed: " + json.dumps(info.get("stats", {})))
src_cues = [(a, b, texts[o]) for (a, b, _), o in zip(fa_cues, origin)]
# the original-language file keeps one cue per spoken cue (ends extended into the gap like the Persian, no split)
orig = L.fix_overlaps([(a, b, s) for (a, b, _), s in zip(segs, texts)])
write_orig([(a, b, L.wrap_text(s)) for a, b, s in (L.extend_for_reading(orig) if mode == "asr" else orig)])
json.dump({"lang": lang, "engine": engine}, open("out/orig.json", "w"))
low_src = {i for i, c in enumerate(conf or []) if c is not None and c < L.LOW_CONF}
low = [j for j, o in enumerate(origin) if o in low_src]
if low: log(f"low-confidence speech lines: {len(low)}")
write_all(fa_cues, src_cues, lang, mode, engine, low, ens_stats, lex_stats or None, sub_stats or None)
