"""Tests for the film-word fill (tools/film_fill.py): results go to the pending file only, never the lexicon; three models
for forms the dictionary does not know; 'NOT' (not a word of the language) is no answer; names; export + import only
after the export, into lexicon/reviewed. No network (fake AI, fake lexicon).
run: python tools/test_film_fill.py"""
import json, os, shutil, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, HERE)
import lexicon as X
import film_fill as FF

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

class FakeLx:
    dic = {"geliyorum", "bilmiyorum", "kapı"}
    def __init__(self, lang): pass
    def in_dictionary(self, w): return w in self.dic
    def is_name(self, w): return w == "mehmet"
    def persian(self, w): return None
    def name_fa(self, w): return None

# three different model families; each answers by the word
ANS = {
    "m1": {"geliyorum": "دارم میام", "bilmiyorum": "نمی‌دونم", "kapı": "در", "street": "NOT", "okey": "باشه",
           "xqzt": "?", "mehmet": "محمد", "nün": "برهنه"},
    "m2": {"geliyorum": "دارم میام / میام", "bilmiyorum": "نمیدونم", "kapı": "?", "street": "NOT", "okey": "باشه",
           "xqzt": "?", "mehmet": "محمد", "nün": "?"},
    "m3": {"geliyorum": "میام", "bilmiyorum": "نمی‌دانم", "kapı": "?", "street": "خیابون", "okey": "باشه",
           "xqzt": "NOT", "mehmet": "محمد", "nün": "NOT"},
}
class FakeTr:
    GONE = set()
    def __init__(self):
        self.calls = []
    def candidates(self): return [("p", "m1"), ("p", "m2"), ("p", "m3")]
    def providers(self): return self.candidates()
    def all_gone(self): return False
    def restore_cooled(self): pass
    def ask(self, prompt, parse, what="", exclude=(), with_model=False):
        self.calls.append(prompt)
        assert "Google" not in what
        for pm in self.candidates():
            if pm in exclude:
                continue
            items = json.loads(prompt.split("Items:\n", 1)[1].split("\n\n", 1)[0])
            out = json.dumps({it["id"]: ANS[pm[1]].get(it["src"], "?") for it in items}, ensure_ascii=False)
            return (parse(out), pm)
        raise RuntimeError("no model")

d = tempfile.mkdtemp()
q, p = os.path.join(d, "q"), os.path.join(d, "p")
os.makedirs(q)
open(os.path.join(q, "tr.tsv"), "w", encoding="utf-8").write(
    "word\tcount\tfilms\tkind\ngeliyorum\t5\t2\tword\nbilmiyorum\t3\t1\tword\nkapı\t2\t1\tword\nmehmet\t4\t1\tname\n"
    "street\t2\t1\tform\nokey\t6\t2\tform\nxqzt\t1\t1\tform\nnün\t1\t1\tform\nzaten\t9\t3\tword\n")
orig = (X.Lexicon, X.available, FF.lexicon_done)
X.Lexicon = FakeLx; X.available = lambda l: True
FF.lexicon_done = lambda lang: {("word", "zaten")}          # already in the lexicon -> not asked
lex_before = {f: open(f, encoding="utf-8").read() for f in
              [os.path.join(X.ROOT, s, "tr.tsv") for s in ("llm", "reviewed", "curated")]}
tr = FakeTr()
s = FF.fill(["tr"], 300, 600, 1, tr_factory=lambda lang: tr, pdir=p, qdir=q)
rows = {r["word"]: r for r in FF.read_pending("tr", p)}
check("fill: every queued word not in the lexicon asked once (zaten skipped)", set(rows) ==
      {"geliyorum", "bilmiyorum", "kapı", "mehmet", "street", "okey", "xqzt", "nün"})
check("fill: dictionary word, two models agree -> pending with Persian", rows["geliyorum"]["status"] == "pending"
      and "میام" in rows["geliyorum"]["persian"] and rows["bilmiyorum"]["status"] == "pending")
check("fill: dictionary word with one weak answer -> uncertain", rows["kapı"]["status"] == "uncertain"
      and rows["kapı"]["persian"] == "")
check("fill: name -> pending spelling", rows["mehmet"]["status"] == "pending" and rows["mehmet"]["persian"] == "محمد")
check("fill: non-dictionary form, three models agree -> pending", rows["okey"]["status"] == "pending"
      and len(rows["okey"]["agreed"].split(", ")) == 3)
check("fill: English word two models call NOT -> uncertain, note says not Turkish",
      rows["street"]["status"] == "uncertain" and "not Turkish" in rows["street"]["note"])
check("fill: non-dictionary form with one answer -> uncertain", rows["nün"]["status"] == "uncertain")
check("fill: noise -> uncertain", rows["xqzt"]["status"] == "uncertain")
check("fill: prompt asks for '?' and 'NOT'", all("'?'" in c for c in tr.calls) and any("'NOT'" in c for c in tr.calls))
lex_after = {f: open(f, encoding="utf-8").read() for f in lex_before}
check("fill: the lexicon files are not touched", lex_before == lex_after)
n_calls = len(tr.calls)
FF.fill(["tr"], 300, 600, 1, tr_factory=lambda lang: tr, pdir=p, qdir=q)
check("fill: a second run asks nothing again", len(tr.calls) == n_calls)
check("fill: cap per run", len(FF.targets("tr", FakeLx("tr"), 2, q, os.path.join(d, "empty"), done=set())) == 2)

# import before any export refuses; export -> import of pending rows into reviewed (into a copy of ROOT)
root = os.path.join(d, "root"); os.makedirs(os.path.join(root, "reviewed")); os.makedirs(os.path.join(root, "curated"))
open(os.path.join(root, "reviewed", "tr.tsv"), "w").write("# reviewed\n")
open(os.path.join(root, "curated", "tr.tsv"), "w").write("name\tMehmet\tمحمد\t\n")      # curated wins
real_root = X.ROOT
X.ROOT = root; FF.ROOT = root
try:
    FF.do_import("tr", pdir=p); check("import: refused before an export", False)
except SystemExit:
    check("import: refused before an export", True)
xl = os.path.join(d, "f.xlsx")
info = FF.export(["tr"], xl, pdir=p)
check("export: xlsx written, exported.json recorded", os.path.exists(xl) and info["tr"]["pending"] == 4
      and "exported" in json.load(open(os.path.join(p, "exported.json")))["tr"])
from openpyxl import load_workbook
ws = load_workbook(xl)["tr"]
check("export: columns", [c.value for c in ws[1]][:6] == ["word", "Persian meaning", "count", "films", "models agreed", "note"])
# a row added after the export is not imported
r = FF.read_pending("tr", p); r.append({**r[0], "word": "late", "status": "pending", "persian": "دیر", "added": "2999-01-01T00:00:00Z"})
FF.write_pending("tr", r, p)
n = FF.do_import("tr", pdir=p)
rv = open(os.path.join(root, "reviewed", "tr.tsv"), encoding="utf-8").read()
check("import: pending rows with Persian imported into reviewed (curated name kept out)", n == 3
      and "geliyorum" in rv and "okey" in rv and "Mehmet" not in rv and "mehmet" not in rv and "street" not in rv)
check("import: rows added after the export are not imported", "late" not in rv)
st = {x["word"]: x["status"] for x in FF.read_pending("tr", p)}
check("import: imported rows marked, a second import adds nothing", st["geliyorum"] == "imported"
      and FF.do_import("tr", pdir=p) == 0)
# approved xlsx: Ali's edit wins, a blank Persian is not imported, an uncertain row Ali filled is imported
ws["B1"].value = "Persian meaning"
for row in ws.iter_rows(min_row=2):
    if row[0].value == "kapı":
        row[1].value = "در"
wb = ws.parent; wb.save(xl)
n = FF.do_import("tr", pdir=p, xlsx=xl)
rv = open(os.path.join(root, "reviewed", "tr.tsv"), encoding="utf-8").read()
check("import --xlsx: an uncertain row Ali gave a meaning is imported", n == 1 and "kapı\tدر" in rv)
X.ROOT = real_root; FF.ROOT = real_root
X.Lexicon, X.available, FF.lexicon_done = orig
shutil.rmtree(d)
print("all ok" if not fails else f"{fails} FAILED", fails)
sys.exit(1 if fails else 0)
