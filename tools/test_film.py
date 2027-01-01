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
    def boom(p, dead): raise RuntimeError("every host failed")
    r = B.backup(wav, out, upload=boom, index=False)
    check("backup: every upload fails -> row kept with status no-audio and the job-transcript word counts",
          r is not None and r["status"] == "no-audio" and "audio" not in r and r["tokens"] == 2
          and r["counts_source"] == "asr" and "every host failed" in r["reason"])
    def slow(p, dead): time.sleep(30); return ("pico", "x")
    B.BUDGET = 2
    t0 = time.time(); r = B.backup(wav, out, upload=slow, index=False)
    check("backup: hard time cap stops a hanging upload, counts still kept (no-audio)",
          r is not None and r["status"] == "no-audio" and "TimeoutError" in r["reason"] and time.time() - t0 < 10)
    B.BUDGET = 1500
    got = []
    def fake(p, dead): got.append((os.path.basename(p), os.path.getsize(p))); return ("pico", "slug%d" % len(got))
    r = B.backup(wav, out, upload=fake, index=False)
    check("backup: opus + text zip uploaded, row filled",
          r is not None and r["lang"] == "tr" and r["audio"]["name"].endswith(".opus") and r["text"]["slug"] == "slug2"
          and r["audio"]["host"] == "pico" and r["audio"]["size"] < 40000 and r["tokens"] == 2 and r["status"] == "ok"
          and r["processed"] is False)
    # the real chain: Picofile fails once -> Pixeldrain gets both files, Picofile is not asked again
    calls = []
    def pico_bad(p): calls.append(("pico", os.path.basename(p))); raise RuntimeError("picofile timeout 600s")
    def pd_ok(p): calls.append(("pd", os.path.basename(p))); return "pd%d" % len(calls)
    B.HOSTS = [("pico", pico_bad), ("pixeldrain", pd_ok)]
    r = B.backup(wav, out, index=False)
    check("backup: Picofile fails once -> both files on Pixeldrain, Picofile tried only once",
          r is not None and r["status"] == "ok" and r["audio"]["host"] == "pixeldrain"
          and r["text"]["host"] == "pixeldrain" and [c[0] for c in calls] == ["pico", "pd", "pd"])
    B.HOSTS = [("pico", B.pico_upload), ("pixeldrain", B.pd_upload)]
    p = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "film_backup.py"), "backup", "/nonexistent"],
                       capture_output=True, text=True, cwd=out)
    check("backup CLI: exits 0 even when it cannot back up", p.returncode == 0)
else:
    print("skip ffmpeg tests (no ffmpeg)")
shutil.rmtree(out)

# --- 3b) host chain, failure reasons, Picofile one try with its own timeout
tmpf = tempfile.mktemp(); open(tmpf, "wb").write(b"x" * 1000)
seq = []
def h_fail(p): seq.append("a"); raise RuntimeError("down")
def h_ok(p): seq.append("b"); return "id1"
dead = set()
check("upload_any: first host fails -> second host used", B.upload_any(tmpf, dead, [("a", h_fail), ("b", h_ok)]) == ("b", "id1"))
check("upload_any: failed host is not asked again in the run",
      B.upload_any(tmpf, dead, [("a", h_fail), ("b", h_ok)]) == ("b", "id1") and seq == ["a", "b", "b"])
try:
    B.upload_any(tmpf, set(), [("a", h_fail), ("c", h_fail)]); ok = False
except RuntimeError as e:
    ok = "every host failed" in str(e) and "a: down" in str(e)
check("upload_any: all hosts fail -> RuntimeError with every reason", ok)
check("speed note: progress lines -> MB and MB/s", "MB/s" in B._speed_note(time.time() - 10, "  8/25 MB\n  16/25 MB\n", 25e6)
      and B._speed_note(time.time() - 10, "  8/25 MB\n  16/25 MB\n", 25e6).startswith("16/25 MB"))
k = os.environ.pop("PIXELDRAIN_KEY", None)
try:
    B.pd_upload(tmpf); ok = False
except RuntimeError as e:
    ok = "PIXELDRAIN_KEY" in str(e)
check("pixeldrain: no key -> clear reason, no request", ok)
if k is not None: os.environ["PIXELDRAIN_KEY"] = k
# Picofile: a hanging uploader is cut at the timeout and reported with the speed reached, not retried
fakedir = tempfile.mkdtemp(); fake_py = os.path.join(fakedir, "pico_upload.py")
open(fake_py, "w").write("import sys,time\nprint('  8/25 MB', file=sys.stderr, flush=True)\ntime.sleep(30)\n")
oldhere = B.HERE; B.HERE = fakedir
t0 = time.time()
try:
    B.pico_upload(tmpf, timeout=2); ok = False; msg = ""
except RuntimeError as e:
    ok, msg = True, str(e)
B.HERE = oldhere
check("picofile: one try, cut at its timeout, reason has MB and speed",
      ok and "timeout 2s" in msg and "8/25 MB" in msg and time.time() - t0 < 10)
check("picofile: default timeout is 10 minutes", B.PICO_TIMEOUT == 600)
shutil.rmtree(fakedir); os.remove(tmpf)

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
        def dl(info, dst):
            if info["slug"].startswith("gone"): raise B.Gone(info["slug"])
            shutil.copy(data, dst)
        n = [0]
        def up(p, dead): n[0] += 1; return ("pixeldrain", "new%d" % n[0])
        res = B.refresh(upload=up, download=dl)
        B.open_index(); idx = {r["id"]: r for r in B.read_index()}
        check("refresh: old unprocessed row re-uploaded (new slugs, new date)",
              idx["due"]["audio"]["slug"].startswith("new") and idx["due"]["uploaded"] > old
              and idx["due"]["audio"]["host"] == "pixeldrain")
        check("refresh: fresh and processed rows left alone",
              idx["fresh"]["audio"]["slug"] == "s3" and idx["done"]["audio"]["slug"] == "s5")
        check("refresh: a vanished file is marked gone", idx["lost"]["status"] == "gone")
        if shutil.which("ffmpeg"):
            o2 = os.path.join(root, "out"); os.makedirs(o2)
            json.dump({"lang": "tr", "engine": "tinyasr"}, open(os.path.join(o2, "orig.json"), "w"))
            open(os.path.join(o2, "subtitles.orig.srt"), "w", encoding="utf-8").write(
                "1\n00:00:00,000 --> 00:00:02,000\nGeliyorum geliyorum.\n")
            w2 = os.path.join(root, "f.wav")
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=3",
                            w2], check=True)
            def allfail(p, dead): raise RuntimeError("every host failed: pico: timeout")
            r = B.backup(w2, o2, upload=allfail)
            B.open_index(); idx = {x["id"]: x for x in B.read_index()}
            cp = os.path.join(B.IDX, "counts", "tr", r["id"] + ".tsv") if r else ""
            check("backup: upload failure still commits the index row (no-audio) and counts/<lang>/<id>.tsv",
                  r is not None and idx[r["id"]]["status"] == "no-audio" and os.path.exists(cp)
                  and open(cp, encoding="utf-8").read() == "geliyorum\t2\n")
            check("film_vocab sees the no-audio film's counts", r["id"] in V.read_counts(B.IDX, "tr"))
            def ok2(p, dead): return ("pixeldrain", "pdx")
            r2 = B.backup(w2, o2, upload=ok2)
            B.open_index(); idx = {x["id"]: x for x in B.read_index()}
            check("backup: a no-audio film is backed up again on the next try (row becomes ok)",
                  r2 is not None and idx[r["id"]]["status"] == "ok" and idx[r["id"]]["audio"]["host"] == "pixeldrain")
    finally:
        os.chdir(cwd); shutil.rmtree(root, ignore_errors=True)

# --- 5) Gemini transcript of the backed-up audio (tools/film_gemini.py), API mocked
import film_gemini as G
check("gemini classify: plain 429 -> pause", G.classify(429, '{"error":{"status":"RESOURCE_EXHAUSTED","message":"rate"}}', 5) == "rate")
check("gemini classify: daily quota 429 -> drop model",
      G.classify(429, '{"error":{"message":"Quota exceeded for metric: generate_content_free_tier_requests, limit: 0"}}', None) == "model")
check("gemini classify: Retry-After > 1 h -> drop model", G.classify(429, "slow down", 7200) == "model")
check("gemini classify: 403 -> stop (key)", G.classify(403, "denied", None) == "key")
check("gemini classify: 404 -> drop model", G.classify(404, "not found", None) == "model")
ans = lambda t: (200, json.dumps({"candidates": [{"content": {"parts": [{"text": t}]}, "finishReason": "STOP"}],
                                  "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10}}), None)
tmpa = tempfile.mktemp(suffix=".ogg"); open(tmpa, "wb").write(b"OggS-fake")
seq = [(429, "rate limited", 1), ans("Merhaba dünya")]
slept = []
gm = G.Gemini("k", ["m1", "m2"], post=lambda u, b, k: seq.pop(0), sleep=slept.append)
check("gemini: plain 429 pauses then retries the same model", gm.transcribe(tmpa, "tr") == ("m1", "Merhaba dünya")
      and len(slept) == 1 and gm.tokens_in == 100)
seen = []
def post_q(u, b, k):
    seen.append(u.split("/models/")[1].split(":")[0])
    return (429, '{"error":{"message":"requests per day limit"}}', None) if "m1" in u else ans("Evet")
gm = G.Gemini("k", ["m1", "m2"], post=post_q, sleep=lambda s: None)
check("gemini: quota on one model -> next model, dropped model not asked again",
      gm.transcribe(tmpa, "tr") == ("m2", "Evet") and gm.transcribe(tmpa, "tr") == ("m2", "Evet") and seen == ["m1", "m2", "m2"])
gm = G.Gemini("k", ["m1"], post=lambda u, b, k: (429, "quota exhausted per day", None), sleep=lambda s: None)
try:
    gm.transcribe(tmpa, "tr"); ok = False
except G.StopRun:
    ok = True
check("gemini: every model out of quota -> StopRun (stop for the run)", ok)
body = {}
def post_b(u, b, k): body.update(b); return ans("x")
G.Gemini("k", ["m1"], post=post_b, sleep=lambda s: None).transcribe(tmpa, "tr")
pr = body["contents"][0]["parts"][0]["text"]
check("gemini: request has the audio inline and a verbatim Turkish, no-translation prompt",
      body["contents"][0]["parts"][1]["inline_data"]["mime_type"] == "audio/ogg" and "Turkish" in pr
      and "Do NOT translate" in pr)
os.remove(tmpa)
if shutil.which("ffmpeg"):
    d5 = tempfile.mkdtemp(); op = os.path.join(d5, "a.opus")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=25",
                    "-ac", "1", "-c:a", "libopus", "-b:a", "24k", op], check=True)
    ch = G.split_audio(op, os.path.join(d5, "c"), seconds=10)
    check("gemini: audio split into ~10 s chunks (3 for 25 s)", len(ch) == 3 and all(os.path.getsize(c) > 0 for c in ch))
    # run(): Gemini counts replace the job counts; a failure keeps them; quota stop does not count as a try
    idx5 = os.path.join(d5, "idx"); os.makedirs(os.path.join(idx5, "counts", "tr"))
    info = {"host": "pico", "slug": "s", "name": "a.opus", "size": os.path.getsize(op), "sha256": B.sha256(op)}
    rows = [{"id": "f1", "lang": "tr", "status": "ok", "audio": info, "tokens": 3, "counts_source": "asr"},
            {"id": "f2", "lang": "tr", "status": "ok", "audio": info, "tokens": 5, "counts_source": "asr"},
            {"id": "f3", "lang": "tr", "status": "no-audio", "tokens": 4, "counts_source": "asr"}]
    B.write_index(rows, idx5)
    for f in ("f1", "f2"):
        open(os.path.join(idx5, "counts", "tr", f + ".tsv"), "w").write("yanlis\t3\n")
    dl = lambda inf, dst: shutil.copy(op, dst)
    n = [0]
    def post_run(u, b, k):
        n[0] += 1
        return ans("Geliyorum abi.\nGeliyorum!") if n[0] <= 3 else (500, "boom", None)
    gm = G.Gemini("k", ["m1"], post=post_run, sleep=lambda s: None)
    G.CHUNK_S = 10
    res = G.run(idx5, max_films=5, gem=gm, download=dl, commit=False)
    x = {r["id"]: r for r in B.read_index(idx5)}
    c1 = open(os.path.join(idx5, "counts", "tr", "f1.tsv"), encoding="utf-8").read()
    check("gemini run: film counts replaced from Gemini text, source gemini, chunk/token note",
          x["f1"]["counts_source"] == "gemini" and c1 == "geliyorum\t6\nabi\t3\n" and x["f1"]["gemini"]["chunks"] == 3
          and x["f1"]["tokens_asr"] == 3 and x["f1"]["tokens"] == 9)
    check("gemini run: failure keeps the job-transcript counts, marks error and counts the try",
          x["f2"]["counts_source"] == "asr" and x["f2"]["gemini_tries"] == 1 and x["f2"].get("gemini_error")
          and open(os.path.join(idx5, "counts", "tr", "f2.tsv")).read() == "yanlis\t3\n")
    check("gemini run: no-audio films are not sent", "f3" not in res)
    gm = G.Gemini("k", ["m1"], post=lambda u, b, k: (429, "limit: 0 per day", None), sleep=lambda s: None)
    res = G.run(idx5, gem=gm, download=dl, commit=False)
    x = {r["id"]: r for r in B.read_index(idx5)}
    check("gemini run: quota stop keeps counts and does not use up a try",
          x["f2"]["gemini_tries"] == 1 and "quota" in x["f2"]["gemini_error"] and list(res) == ["f2"])
    check("gemini run: films with Gemini counts are not asked again", [r["id"] for r in G.due(B.read_index(idx5))] == ["f2"])
    check("gemini run: no key -> nothing done", G.run(idx5, key="", download=dl, commit=False) == {})
    G.CHUNK_S = 1200
    shutil.rmtree(d5)

print("FAILED" if fails else "all ok", fails)
sys.exit(1 if fails else 0)
