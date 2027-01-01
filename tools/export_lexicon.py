"""Export the lexicon for reading as one XLSX (sheets per language x category), with fill progress on the About sheet.
Used by .github/workflows/lexicon-export.yml (every 3 hours -> branch `exports`). Needs only openpyxl.
usage: python tools/export_lexicon.py [outdir]   (default: dist/)"""
import datetime, json, os, sys
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "dist")
WORDS = int(os.environ.get("LEXICON_WORDS", "25000"))   # same top-N as lexicon-fill.yml
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, os.path.join(REPO, "tools"))
import lexicon as X
import lexicon_fill as F   # only targets()/done-key reading; no AI calls
os.makedirs(OUT, exist_ok=True)
LN = {"tr": "TR", "en": "EN", "es": "ES"}
RTL = Alignment(horizontal="right", readingOrder=2, wrap_text=False)
HEAD = Font(bold=True, color="FFFFFF"); FILL = PatternFill("solid", fgColor="305496")

wb = Workbook(); wb.remove(wb.active)
counts = {}

def sheet(title, cols, rows, fa_cols, widths):
    ws = wb.create_sheet(title)
    ws.append(cols)
    for c in ws[1]:
        c.font = HEAD; c.fill = FILL
    n = 0
    for r in rows:
        ws.append(list(r)); n += 1
    for j in fa_cols:
        letter = get_column_letter(j + 1)
        for cell in ws[letter]:
            cell.alignment = RTL
    for j, w in enumerate(widths):
        ws.column_dimensions[get_column_letter(j + 1)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    return n

for lang in ("tr", "en", "es"):
    lx = X.Lexicon(lang)
    ov = lx.overlay
    L = LN[lang]
    # words: top 25k forms with the Persian the pipeline would use
    rows = []
    for w, rank, freq, lemma in lx.qa("SELECT w, rank, freq, lemma FROM forms WHERE rank IS NOT NULL AND rank <= 25000 ORDER BY rank"):
        p = lx.persian(w)
        rn = ov["name"].get(X.key_of(w, lang))
        if rn and rn["src"] == "reviewed" and w not in ov["word"] and (not p or p[1] != "curated"):
            p = (rn["fa"], "reviewed (name)")   # a skipped word form the reviewer settled as this name
        g = lx.q1("SELECT gloss FROM fa WHERE w=?", lemma or w)
        rows.append((rank, w, freq, lemma or "", p[0] if p else "", p[1] if p else "", (g[0] if g else "")[:120]))
    counts[f"{L} words"] = sheet(f"{L} words (top 25k)", ["rank", "word", "frequency", "lemma", "Persian", "source", "English gloss"],
                                 rows, [4], [7, 18, 11, 16, 34, 10, 50])
    counts[f"{L} words with Persian"] = sum(1 for r in rows if r[4])
    # idioms / greetings / proverbs
    ph = {}
    for w, k, fa, kind, gloss, src in lx.qa("SELECT w, key, fa, kind, gloss, src FROM phrases"):
        ph[k] = [kind, w, fa, src if fa else "", gloss or ""]
    for k, e in ov["phrase"].items():
        old = ph.get(k, [e["kind"], e["w"], "", "", ""])
        ph[k] = [e["kind"] if e["src"] == "curated" else old[0], e["w"], e["fa"], e["src"], old[4] or e.get("extra", "")]
    rows = sorted(ph.values(), key=lambda r: (r[3] != "curated", not r[2], r[0], r[1].lower()))
    counts[f"{L} idioms"] = sheet(f"{L} idioms+greetings", ["kind", "source text", "Persian", "source", "gloss / note"],
                                  rows, [2], [10, 36, 40, 10, 60])
    counts[f"{L} idioms with Persian"] = sum(1 for r in rows if r[2])
    # slang / profanity
    sl = {}
    for w, k, sev, fa, gloss, src in lx.qa("SELECT w, key, severity, fa, gloss, src FROM slang"):
        sl[k] = [sev, w, fa or "", src if fa else src, gloss or ""]
    for k, e in ov["slang"].items():
        try: sev = int(e["extra"] or 1)
        except ValueError: sev = 1
        old = sl.get(k, [sev, e["w"], "", "", ""])
        sl[k] = [sev if e["src"] == "curated" else old[0], e["w"], e["fa"], e["src"], old[4]]
    rows = sorted(sl.values(), key=lambda r: (-r[0], r[3] != "curated", not r[2], r[1].lower()))
    counts[f"{L} slang"] = sheet(f"{L} slang+profanity", ["severity (3 strong)", "source text", "Persian", "source", "gloss"],
                                 rows, [2], [9, 28, 34, 14, 60])
    counts[f"{L} slang with Persian"] = sum(1 for r in rows if r[2])
    # names
    nm = {}
    for w, k, fa, gender, kind, src in lx.qa("SELECT w, key, fa, gender, kind, src FROM names WHERE kind='given'"):
        nm[k] = [w, fa or "", gender or "", src if fa else ""]
    for k, e in ov["name"].items():
        old = nm.get(k, [e["w"], "", e.get("extra", ""), ""])
        nm[k] = [old[0] if k in nm else e["w"], e["fa"], e.get("extra") or old[2], e["src"]]
    rows = sorted(nm.values(), key=lambda r: r[0].lower())
    counts[f"{L} names"] = sheet(f"{L} names", ["name", "Persian", "gender", "source"], rows, [1], [20, 22, 8, 10])
    counts[f"{L} names with Persian"] = sum(1 for r in rows if r[1])

# fill progress per language: rows the AI chain filled (lexicon/llm/<lang>.tsv), rows it gave up on (.skip), rows still to fill
CATS = ("word", "phrase", "slang", "name")
def cat_of(kind):
    return "word" if kind == "word" else "name" if kind == "name" else "slang" if kind == "slang" else "phrase"
progress = {}
for lang in ("tr", "en", "es"):
    filled = dict.fromkeys(CATS, 0)
    rv = X.revoked(lang)         # taken back for a three-model recheck: not counted as filled
    seen = set()
    for kind, src, fa, extra in X._read_tsv(os.path.join(X.ROOT, "llm", f"{lang}.tsv")):
        if (cat_of(kind), X.key_of(src, lang)) not in rv:
            filled[cat_of(kind)] += 1; seen.add((cat_of(kind), X.key_of(src, lang)))
    for kind, src, fa, extra in X._read_tsv(os.path.join(X.ROOT, "reviewed", f"{lang}.tsv")):
        if (cat_of(kind), X.key_of(src, lang)) not in seen:     # reviewed AI answers (Muse, approved by Ali and the reviewer)
            filled[cat_of(kind)] += 1; seen.add((cat_of(kind), X.key_of(src, lang)))
    skipped = dict.fromkeys(CATS, 0)
    try:
        for line in open(os.path.join(X.ROOT, "llm", f"{lang}.skip"), encoding="utf-8"):
            p = line.rstrip("\n").split("\t")
            if len(p) == 2 and p[0] in skipped: skipped[p[0]] += 1
    except FileNotFoundError:
        pass
    left = {k: len(v) for k, v in F.targets(lang, WORDS).items()}
    progress[lang] = {"filled": filled, "skipped": skipped, "remaining": left}

try:
    from zoneinfo import ZoneInfo
    now = datetime.datetime.now(ZoneInfo("Asia/Tehran"))
except Exception:
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3, minutes=30)))
z = now.strftime("%z")
updated = now.strftime("%Y-%m-%d %H:%M") + f" Tehran (UTC{z[:3]}:{z[3:]})"

ws = wb.create_sheet("About", 0)
ws.append(["Turkish / English / Spanish -> Persian lexicon of the Farsi_subs bot"])
ws.append(["updated", updated])
ws.append([])
ws.append(["AI fill progress", "filled words", "filled idioms", "filled slang", "filled names", "filled total",
           "remaining words", "remaining idioms", "remaining slang", "remaining names", "remaining total", "AI gave up on"])
for c in ws[ws.max_row]:
    c.font = HEAD; c.fill = FILL
for lang, p in progress.items():
    f, r = p["filled"], p["remaining"]
    ws.append([LN[lang]] + [f[k] for k in CATS] + [sum(f.values())] + [r[k] for k in CATS] + [sum(r.values()),
              sum(p["skipped"].values())])
ws.append([])
ws.append(["source: wikt = Wiktionary translation, wikt-rev = Persian Wiktionary entry, pivot-en = via English gloss (rough), "
           "curated = hand-written, llm = AI chain, reviewed = AI answers (Muse) approved by Ali and checked row by row"])
ws.append(["slang severity: 1 casual slang, 2 rude / derogatory, 3 vulgar / slur"])
ws.append(["licence: CC BY-SA 4.0 (Wiktionary, FrequencyWords), LDNOOBW CC BY 4.0, Hunspell licences; see lexicon/LICENSES.md"])
ws.append([])
ws.append(["sheet", "rows"])
for c in ws[ws.max_row]:
    c.font = Font(bold=True)
for k, v in counts.items():
    ws.append([k, v])
ws.column_dimensions["A"].width = 40
for j in range(2, 13):
    ws.column_dimensions[get_column_letter(j)].width = 15
xlsx = os.path.join(OUT, "farsi-subs-lexicon.xlsx")
wb.save(xlsx)
print("updated:", updated)
print(json.dumps(progress))
print(xlsx, os.path.getsize(xlsx))
