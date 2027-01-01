"""Tests for the film-audio backup (best-effort: never raises, never blocks) and the film-vocabulary queue filter
(tools/film_vocab.py). No network; ffmpeg is used when present.
run: python tools/test_film.py"""
import json, os, shutil, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, HERE)
import film_backup as B, film_vocab as V

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

# --- 1) harvest filter, with a fake lexicon
class FakeLx:
    dic = {"gel", "geliyorum", "ev", "evde", "bilmiyorum", "tamam"}
    names = {"mehmet", "ayşe", "ali"}
    fa = {"ev": ("خانه", "wikt"), "tamam": ("باشه", "curated"), "evde": ("در خانه", "pivot-en")}
    def in_dictionary(self, w): return w in self.dic
    def is_name(self, w): return w in self.names
    def persian(self, w): return self.fa.get(w)
    def name_fa(self, w): return "علی" if w == "ali" else None

films = {"f1": {"geliyorum": 5, "bilmiyorum": 2, "ev": 9, "evde": 1, "mehmet": 3, "xqzt": 7, "ali": 4, "a": 50,
                "gel": 1, "2023": 3},
         "f2": {"bilmiyorum": 1, "tamam": 6, "ayşe": 2, "evde": 1}}
done = {("word", "gel"), ("name", "ayşe")}
q = V.queue(films, FakeLx(), done)
words = [r[0] for r in q]
check("queue: a form the dictionary does not know is queued last as kind form (three-model rule in the fill)",
      q[-1] == ("xqzt", 7, 1, "form"))
check("queue: one-letter and digit tokens dropped", "a" not in words and "2023" not in words)
check("queue: forms already in the lexicon (done_keys) dropped", "gel" not in words and "ayşe" not in words)
check("queue: forms with a direct Wiktionary/curated Persian dropped", "ev" not in words and "tamam" not in words)
check("queue: a rough pivot Persian is still queued", "evde" in words)
check("queue: names with a Persian spelling dropped, others kept as kind name",
      "ali" not in words and ("mehmet", 3, 1, "name") in q)
check("queue: ranked by films, then count", words[:3] == ["bilmiyorum", "evde", "geliyorum"])
check("queue: counts and film numbers summed", ("bilmiyorum", 3, 2, "word") in q)
check("queue: min_count", "evde" not in [r[0] for r in V.queue(films, FakeLx(), done, min_count=3)])

d = tempfile.mkdtemp()
os.makedirs(os.path.join(d, "counts", "tr"))
open(os.path.join(d, "counts", "tr", "f1.tsv"), "w").write("geliyorum\t5\nbad line\nev\t9\n")
check("read_counts: reads counts/<lang>/<id>.tsv", V.read_counts(d, "tr") == {"f1": {"geliyorum": 5, "ev": 9}})
check("read_counts: missing language -> empty", V.read_counts(d, "es") == {})
V.write_queue(q, os.path.join(d, "q", "tr.tsv"))
lines = open(os.path.join(d, "q", "tr.tsv"), encoding="utf-8").read().splitlines()
check("write_queue: header + one row per form, 4 columns", lines[0] == "word\tcount\tfilms\tkind"
      and len(lines) == len(q) + 1 and all(len(l.split("\t")) == 4 for l in lines))
shutil.rmtree(d)

# --- 2) word counts use the lexicon key (Turkish İ/I, apostrophe suffix cut), skip SRT numbers and times
c = B.word_counts("1\n00:00:01,000 --> 00:00:02,000\nİstanbul'da Ali'nin evi.\n\n2\n00:00:03,000 --> 00:00:04,000\n"
                  "ISTANBUL güzel, Ali!\n", "tr")
check("word_counts: keys and counts", c.get("istanbul") == 1 and c.get("ıstanbul") == 1 and c.get("ali") == 2
      and c.get("evi") == 1 and "00" not in c and "1" not in c)

# --- 3) backup is best-effort: no language, no media, a failing upload, a hanging step -> None, never an exception
out = tempfile.mkdtemp()
check("backup: no language known -> skipped", B.backup("/nonexistent", out, index=False) is None)
json.dump({"lang": "fa", "engine": "x"}, open(os.path.join(out, "orig.json"), "w"))
check("backup: Persian film -> skipped", B.backup("/nonexistent", out, index=False) is None)
json.dump({"lang": "tr", "engine": "tinyasr"}, open(os.path.join(out, "orig.json"), "w"))
check("backup: missing media -> skipped", B.backup("/nonexistent", out, index=False) is None)
have_ff = shutil.which("ffmpeg") is not None
if have_ff:
    wav = os.path.join(out, "t.wav")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                    "-ac", "2", wav], check=True)
    open(os.path.join(out, "subtitles.orig.srt"), "w", encoding="utf-8").write(
        "1\n00:00:00,000 --> 00:00:02,000\nBilmiyorum, Mehmet.\n")
    def boom(p): raise RuntimeError("picofile down")
    t0 = time.time()
    check("backup: upload failure -> None, no exception", B.backup(wav, out, upload=boom, index=False) is None)
    def slow(p): time.sleep(30); return "x"
    B.BUDGET = 2
    t0 = time.time(); r = B.backup(wav, out, upload=slow, index=False)
    check("backup: hard time cap stops a hanging upload", r is None and time.time() - t0 < 10)
    B.BUDGET = 1200
    got = []
    def fake(p): got.append((os.path.basename(p), os.path.getsize(p))); return "slug%d" % len(got)
    r = B.backup(wav, out, upload=fake, index=False)
    check("backup: opus + text zip uploaded, row filled",
          r is not None and r["lang"] == "tr" and r["audio"]["name"].endswith(".opus") and r["text"]["slug"] == "slug2"
          and r["audio"]["size"] < 40000 and r["tokens"] == 2 and r["status"] == "ok" and r["processed"] is False)
    p = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "film_backup.py"), "backup", "/nonexistent"],
                       capture_output=True, text=True, cwd=out)
    check("backup CLI: exits 0 even when it cannot back up", p.returncode == 0)
else:
    print("skip ffmpeg tests (no ffmpeg)")
shutil.rmtree(out)

# --- 4) refresh: due rows re-uploaded, gone rows marked (index in a local bare repo)
if shutil.which("git"):
    root = tempfile.mkdtemp(); bare = os.path.join(root, "o.git"); rep = os.path.join(root, "r")
    subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
    subprocess.run(["git", "init", "-q", rep], check=True)
    g = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=rep, check=True,
                                  capture_output=True)
    open(os.path.join(rep, "x"), "w").write("x"); g("add", "x"); g("commit", "-qm", "x")
    g("remote", "add", "origin", bare)
    cwd = os.getcwd(); os.chdir(rep)
    try:
        B.BRANCH = "film-backups-unit"
        B.open_index()
        data = os.path.join(root, "blob"); open(data, "wb").write(b"opus-bytes")
        info = {"size": 10, "sha256": B.sha256(data), "name": "a.opus"}
        old = int(time.time()) - 25 * 86400
        rows = [{"id": "due", "status": "ok", "processed": False, "uploaded": old,
                 "audio": {**info, "slug": "s1"}, "text": {**info, "slug": "s2", "name": "a.text.zip"}},
                {"id": "fresh", "status": "ok", "processed": False, "uploaded": int(time.time()),
                 "audio": {**info, "slug": "s3"}, "text": {**info, "slug": "s4"}},
                {"id": "done", "status": "ok", "processed": True, "uploaded": old,
                 "audio": {**info, "slug": "s5"}, "text": {**info, "slug": "s6"}},
                {"id": "lost", "status": "ok", "processed": False, "uploaded": old,
                 "audio": {**info, "slug": "gone1"}, "text": {**info, "slug": "s8"}}]
        check("index: first commit creates the orphan branch",
              B.commit_index(lambda d: B.write_index(rows, d), "t") and "x" not in os.listdir(B.IDX))
        def dl(slug, dst):
            if slug.startswith("gone"): raise B.Gone(slug)
            shutil.copy(data, dst)
        n = [0]
        def up(p): n[0] += 1; return "new%d" % n[0]
        res = B.refresh(upload=up, download=dl)
        B.open_index(); idx = {r["id"]: r for r in B.read_index()}
        check("refresh: old unprocessed row re-uploaded (new slugs, new date)",
              idx["due"]["audio"]["slug"].startswith("new") and idx["due"]["uploaded"] > old)
        check("refresh: fresh and processed rows left alone",
              idx["fresh"]["audio"]["slug"] == "s3" and idx["done"]["audio"]["slug"] == "s5")
        check("refresh: a vanished file is marked gone", idx["lost"]["status"] == "gone")
    finally:
        os.chdir(cwd); shutil.rmtree(root, ignore_errors=True)

print("FAILED" if fails else "all ok", fails)
sys.exit(1 if fails else 0)
