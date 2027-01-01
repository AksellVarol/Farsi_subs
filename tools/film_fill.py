"""Film-word fill -> PENDING review file (Ali 2027-01-01): the word forms of Ali's films that the lexicon does not have
(lexicon/film_queue/<lang>.tsv, tools/film_vocab.py) are translated by the AI chain, but NOTHING goes into the lexicon
here. Results go to lexicon/film_pending/<lang>.tsv (subtitles never read it) and to an xlsx for Ali. Only after Ali
approves the whole file does the separate, manual `import` step (film-import.yml) add the approved rows to
lexicon/reviewed/<lang>.tsv (source 'reviewed': beats llm, loses to curated).

Rules (same as the lexicon retry, lexicon_fill.py):
  - AI only (tr.ask): no Google Translate, no Argos. Models may answer '?' (not sure) or 'NOT' (not a word of the
    language); both count as no answer.
  - dictionary word (Hunspell knows it): confident = two different models agree (or one strong model answers and the
    others abstain, a third not contradicting); otherwise left empty (status uncertain).
  - a form the dictionary does not know (English/Spanish inside a Turkish film, slang, ASR noise; kind form, and words
    the dictionary does not know in any language): three different models must give the same meaning, which also means
    all three judged it a word of the language (none said NOT). A strong model alone never does.
  - names (kind name, or a word answered as 'NAME: x'): as the existing pipeline: a spelling only when two models agree,
    never when a name row exists, never from a form of <= 3 letters or a multi-spelling answer.
  - provider drop rules / cool-downs are subs_lib.Translator's (401/403/402 drop, quota drop, 429 cool).
  - a cap per run (--max-items, --seconds) so a film costs few tokens; the next film / run continues.
Pending TSV columns: kind, word, persian, count, films, agreed, note, status (pending|uncertain|imported), added (UTC).

usage:
  film_fill.py fill   [--langs tr,en,es] [--max-items 300] [--seconds 2400] [--workers 2] [--dry]
  film_fill.py export [--langs tr,en,es] [--out film-pending.xlsx]      (records the export time in exported.json)
  film_fill.py import --langs tr [--xlsx approved.xlsx] [--until ISO]   (rows added up to the last export only)"""
import argparse, json, os, re, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, HERE)
import lexicon as X
import lexicon_fill as F
from film_vocab import lexicon_done, HAVE_SRC

ROOT = X.ROOT
QDIR = os.path.join(ROOT, "film_queue")
PDIR = os.path.join(ROOT, "film_pending")
COLS = ["kind", "word", "persian", "count", "films", "agreed", "note", "status", "added"]
LOCK = threading.Lock()
log = lambda *a: print(*a, flush=True)
now = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def not_lang(lang):
    return (f"If the form is not a {F.LN[lang]} word (for example an English or Spanish word inside {F.LN[lang]} speech, "
            f"or a fragment / speech-recognition error), answer 'NOT' for it.")

# ---------------------------------------------------------------- files
def read_queue(lang, qdir=QDIR):
    rows = []
    for p in X._lines(os.path.join(qdir, f"{lang}.tsv")):
        if len(p) >= 4 and p[0] != "word" and p[1].isdigit():
            rows.append({"word": p[0], "count": int(p[1]), "films": int(p[2] or 0), "kind": p[3]})
    return rows

def read_pending(lang, pdir=PDIR):
    out = []
    for p in X._lines(os.path.join(pdir, f"{lang}.tsv")):
        if p and p[0] != "kind" and not p[0].startswith("#"):
            out.append(dict(zip(COLS, p + [""] * (len(COLS) - len(p)))))
    return out

def write_pending(lang, rows, pdir=PDIR):
    os.makedirs(pdir, exist_ok=True)
    with open(os.path.join(pdir, f"{lang}.tsv"), "w", encoding="utf-8") as f:
        f.write("\t".join(COLS) + "\n")
        for r in rows:
            f.write("\t".join(str(r.get(c, "")).replace("\t", " ").replace("\n", " ") for c in COLS) + "\n")

def pkey(lang, kind, word):
    return ("name" if kind == "name" else "word", X.key_of(word, lang))

def targets(lang, lx, cap, qdir=QDIR, pdir=PDIR, done=None):
    """Queue rows not asked yet (not in the pending file) and still missing from the lexicon: names, words, then forms."""
    asked = {pkey(lang, r["kind"], r["word"]) for r in read_pending(lang, pdir)}
    done = lexicon_done(lang) if done is None else done
    out = {"name": [], "word": [], "form": []}
    for q in read_queue(lang, qdir):
        kind = q["kind"] if q["kind"] in out else "form"
        k = pkey(lang, kind, q["word"])
        if k in asked or k in done:
            continue
        if kind != "name":
            p = lx.persian(q["word"])
            if p and p[1] in HAVE_SRC:
                continue
        elif lx.name_fa(q["word"]):
            continue
        out[kind].append(q)
    todo = out["name"] + out["word"] + out["form"]
    return todo[:cap]

# ---------------------------------------------------------------- deciding one item
def need_of(item, lx):
    """3 for every form the language's dictionary does not know (Ali: three models; it must be a word of the language)."""
    return 2 if item["kind"] == "name" or lx.in_dictionary(item["word"]) else 3

def said_not(answers):
    return sum(1 for _, a in answers if (a or "").strip().upper().rstrip(".") in ("NOT", "NOT A WORD"))

def judge(lang, item, answers, need, have_names):
    """-> pending row dict (status pending with Persian, or uncertain with a note)."""
    kind = "name" if item["kind"] == "name" else "word"
    k = X.key_of(item["word"], lang)
    row = {"kind": item["kind"], "word": item["word"], "persian": "", "count": item["count"], "films": item["films"],
           "agreed": "", "note": "", "status": "uncertain", "added": now()}
    d = F.decide(answers, kind, k, need=need)
    if d is None:
        n = said_not(answers)
        row["note"] = (f"{n} models: not {F.LN[lang]}" if n >= 2 else
                       "not confident (needs 3 agreeing models: not in the dictionary)" if need >= 3 else "not confident")
        return row
    fa, who = d
    if fa.startswith("NAME:"):
        fa = fa[5:].strip()
        if kind == "name":
            pass
        elif ("name", k) in have_names or len(k) <= F.SHORT or "/" in fa:
            row["note"] = "models say it is a name; no spelling taken (name row exists, short form or several spellings)"
            return row
        else:
            row["kind"] = "name"; row["word"] = item["word"][:1].replace("i", "İ").upper() + item["word"][1:] \
                if lang == "tr" else item["word"].capitalize()
            row["note"] = "answered as a name"
    if not F.persian_ok(fa):
        row["note"] = "answer not Persian"; return row
    row.update(persian=fa, agreed=", ".join(who), status="pending")
    if need >= 3 and not row["note"]:
        row["note"] = "not in the dictionary: 3 models agree"
    return row

# ---------------------------------------------------------------- fill
def fill(langs, max_items, seconds, workers, dry=False, tr_factory=None, pdir=PDIR, qdir=QDIR):
    deadline = time.time() + seconds
    summary = {}
    for lang in langs:
        if not X.available(lang) and tr_factory is None:
            summary[lang] = "no lexicon"; continue
        lx = X.Lexicon(lang)
        items = targets(lang, lx, max_items, qdir, pdir)
        summary[lang] = {"todo": len(items)}
        log(f"{lang}: {len(items)} film words to ask " + json.dumps({k: sum(1 for i in items if i['kind'] == k)
                                                                   for k in ('name', 'word', 'form')}))
        if dry or not items:
            continue
        if tr_factory:
            tr = tr_factory(lang)
        else:
            import subs_lib as L
            tr = L.Translator("", lang, log)
            tr.purpose = "lexicon"; tr.retry_opinions = True
            tr.use_google = False      # Ali: AI only, never Google Translate / Argos
            tr.google = tr.argos = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no Google/Argos in the film fill"))
        if not tr.providers():
            log("no AI provider keys"); summary[lang]["error"] = "no providers"; continue
        have_names = set()
        for path in [p for _, p in X.sources(lang)]:
            for kd, src, fa, extra in X._read_tsv(path):
                if kd == "name":
                    have_names.add(("name", X.key_of(src, lang)))
        st = {"pending": 0, "uncertain": 0, "failed_batches": 0}

        def ask_one(kind, batch, exclude):
            ed = getattr(__import__("subs_lib"), "EDGEONE_MAX_ITEMS", 12) if tr_factory is None else 12
            if len(batch) > ed:
                exclude = set(exclude) | {("edgeone", "*")}
            p = F.prompt(lang, "name" if kind == "name" else "word", [{"src": i["word"]} for i in batch]) \
                + "\n\n" + F.ABSTAIN + ("" if kind == "name" else " " + not_lang(lang))
            for attempt in range(4):
                if time.time() > deadline:
                    return None
                with F.WAIT:
                    if tr.all_gone():
                        log("  no AI model left (all dropped)"); return None
                    left = [x for x in tr.providers() if x not in exclude and (x[0], "*") not in exclude]
                    if not left:
                        usable = [x for x in tr.candidates() if x not in exclude and (x[0], "*") not in exclude
                                  and x not in tr.GONE and (x[0], "*") not in tr.GONE]
                        if not usable:
                            return None
                        log(f"  other models rate-limited; waiting {60 * (attempt + 1)}s")
                        time.sleep(60 * (attempt + 1)); tr.restore_cooled()
                try:
                    return tr.ask(p, lambda t: F.parse(t, len(batch)), what=f"{lang}:film {kind}", exclude=exclude,
                                  with_model=True)
                except Exception as e:
                    log(f"  {lang}:film {kind} attempt {attempt + 1} failed: {str(e)[:150]}")
                    time.sleep(10 * (attempt + 1))
            return None

        def excl(used):
            fams = {F.family(pm) for pm in used}
            return {pm for pm in tr.candidates() if F.family(pm) in fams}

        def one(job):
            kind, batch = job
            r1 = ask_one(kind, batch, set())
            if r1 is None:
                st["failed_batches"] += 1; return
            answers = {i: [(r1[1], r1[0].get(i, ""))] for i in range(len(batch))}
            used = [r1[1]]
            r2 = ask_one(kind, batch, excl(used))
            if r2 is None:
                st["failed_batches"] += 1; return      # no second opinion: nothing written, asked again next run
            used.append(r2[1])
            for i in range(len(batch)):
                answers[i].append((r2[1], r2[0].get(i, "")))
            nd = [need_of(it, lx) for it in batch]
            open_ = []
            for i, it in enumerate(batch):
                d = F.decide(answers[i], "name" if kind == "name" else "word", X.key_of(it["word"], lang))
                if nd[i] >= 3:
                    if d and len(d[1]) >= 2:
                        open_.append(i)
                elif (d is None and any(F.alts(a) is not None for _, a in answers[i])) or (d and len(d[1]) == 1):
                    open_.append(i)
            if open_:
                r3 = ask_one(kind, [batch[i] for i in open_], excl(used))
                if r3 is not None:
                    for j, i in enumerate(open_):
                        answers[i].append((r3[1], r3[0].get(j, "")))
            rows = []
            with LOCK:
                for i, it in enumerate(batch):
                    r = judge(lang, it, answers[i], nd[i], have_names)
                    if r["kind"] == "name" and r["status"] == "pending":
                        have_names.add(("name", X.key_of(r["word"], lang)))
                    rows.append(r)
                cur = read_pending(lang, pdir)
                write_pending(lang, cur + rows, pdir)
                for r in rows:
                    st[r["status"]] += 1
                    if r["status"] == "pending":
                        log("  pending " + json.dumps({k: r[k] for k in ("word", "persian", "agreed")}, ensure_ascii=False))
            log(f"  {lang}:film {kind} {sum(r['status'] == 'pending' for r in rows)}/{len(batch)} confident "
                f"(total pending {st['pending']}, uncertain {st['uncertain']})")

        jobs = []
        for kind in ("name", "word", "form"):
            its = [i for i in items if i["kind"] == kind]
            jobs += [(kind, its[k:k + 30]) for k in range(0, len(its), 30)]
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(one, jobs))
        summary[lang].update(st)
    return summary

# ---------------------------------------------------------------- export (xlsx for Ali)
def export(langs, out, pdir=PDIR):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook(); wb.remove(wb.active)
    stamp = now(); info = {}
    for lang in langs:
        rows = [r for r in read_pending(lang, pdir) if r["status"] in ("pending", "uncertain")]
        ws = wb.create_sheet(lang)
        ws.append(["word", "Persian meaning", "count", "films", "models agreed", "note", "kind", "status"])
        for c in ws[1]:
            c.font = Font(bold=True)
        grey = PatternFill("solid", fgColor="EEEEEE")
        for r in sorted(rows, key=lambda r: (r["status"] != "pending", -int(r["films"] or 0), -int(r["count"] or 0))):
            ws.append([r["word"], r["persian"], int(r["count"] or 0), int(r["films"] or 0), r["agreed"], r["note"],
                       r["kind"], r["status"]])
            if r["status"] != "pending":
                for c in ws[ws.max_row]:
                    c.fill = grey
        for col, w in zip("ABCDEFGH", (22, 34, 8, 7, 48, 44, 8, 10)):
            ws.column_dimensions[col].width = w
        ws.freeze_panes = "A2"
        info[lang] = {"until": max([r["added"] for r in rows] + [""]), "rows": len(rows),
                      "pending": sum(r["status"] == "pending" for r in rows)}
    wb.save(out)
    p = os.path.join(pdir, "exported.json")
    old = json.load(open(p)) if os.path.exists(p) else {}
    for lang, v in info.items():
        old[lang] = {**v, "exported": stamp}
    os.makedirs(pdir, exist_ok=True)
    json.dump(old, open(p, "w"), indent=1, sort_keys=True)
    return info

# ---------------------------------------------------------------- import (manual, after Ali approved the whole file)
def read_xlsx(path, lang):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True)
    if lang not in wb.sheetnames:
        return None
    out = {}
    for i, row in enumerate(wb[lang].iter_rows(values_only=True)):
        if i == 0 or not row or not row[0]:
            continue
        kind = (row[6] if len(row) > 6 else "") or "word"
        out[pkey(lang, kind, str(row[0]))] = str(row[1] or "").strip()
    return out

def do_import(lang, until=None, xlsx=None, pdir=PDIR):
    """Rows added up to `until` (default: the last export of this language) with a Persian meaning -> reviewed/<lang>.tsv.
    With xlsx (Ali's approved file): only rows in it, its Persian column wins (Ali's edits), a blank Persian = not imported
    (also lets Ali give a meaning to an uncertain row). Curated / reviewed rows are never overwritten."""
    if until is None:
        p = os.path.join(pdir, "exported.json")
        until = (json.load(open(p)).get(lang) or {}).get("exported") if os.path.exists(p) else None
        if not until:
            raise SystemExit(f"{lang}: never exported; export the file for Ali first")
    ax = read_xlsx(xlsx, lang) if xlsx else None
    if xlsx and ax is None:
        raise SystemExit(f"{lang}: sheet missing in {xlsx}")
    have = set()
    for name, path in X.sources(lang):
        if name in ("reviewed", "curated"):
            have |= {(X.cat_of(k), X.key_of(s, lang)) for k, s, _, _ in X._read_tsv(path)}
    rows = read_pending(lang, pdir)
    add = []
    for r in rows:
        if r["status"] not in ("pending", "uncertain") or r["added"] > until:
            continue
        k = pkey(lang, r["kind"], r["word"])
        fa = r["persian"] if ax is None else ax.get(k, "")
        if ax is None and r["status"] != "pending":
            continue
        if not fa or not F.persian_ok(fa) or k in have:
            continue
        kind = "name" if r["kind"] == "name" else "word"
        add.append((kind, r["word"], fa, "" if kind == "name" else "film"))
        r["status"] = "imported"; r["persian"] = fa; have.add(k)
    if add:
        path = os.path.join(ROOT, "reviewed", f"{lang}.tsv")
        with open(path, "a", encoding="utf-8") as f:
            for a in add:
                f.write("\t".join(a) + "\n")
        write_pending(lang, rows, pdir)
    return len(add)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("fill", "export", "import"))
    ap.add_argument("--langs", default="tr,en,es")
    ap.add_argument("--max-items", type=int, default=int(os.environ.get("FILM_FILL_MAX", "300")))
    ap.add_argument("--seconds", type=float, default=2400)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--out", default="film-pending.xlsx")
    ap.add_argument("--xlsx", default="")
    ap.add_argument("--until", default=None)
    a = ap.parse_args()
    langs = [l for l in a.langs.split(",") if l]
    if a.cmd == "fill":
        s = fill(langs, a.max_items, a.seconds, a.workers, a.dry)
        log("summary: " + json.dumps(s))
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            open(os.environ["GITHUB_STEP_SUMMARY"], "a").write("### film fill (pending, not imported)\n```\n"
                                                               + json.dumps(s, indent=1) + "\n```\n")
    elif a.cmd == "export":
        log("exported: " + json.dumps(export(langs, a.out)))
    else:
        for lang in langs:
            log(f"{lang}: imported {do_import(lang, a.until, a.xlsx or None)} rows into lexicon/reviewed/{lang}.tsv")
