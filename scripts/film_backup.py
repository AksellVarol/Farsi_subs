"""Film-audio backup for later accurate translation and film-vocabulary harvesting (Ali 2027-01-01).
After a film's subtitles are delivered, subtitle.yml runs `backup`: the film's audio as Opus mono 24 kbps (~11 MB per
hour) and the source-language transcript (out/subtitles.orig.srt, out/ensemble.json, out/asr.json, out/analysis.json)
in a zip are uploaded to Picofile (anonymous, scripts/pico_upload.py; the site says fileRetentionDays 30). Best-effort:
every failure is logged and the script always exits 0; it never sends anything to the user.

Index (public, on the orphan branch FILM_INDEX_BRANCH, default film-backups, so main and the 12 h link cleanup never
see it): index.jsonl, one JSON line per film (id = hash of the source file, lang, date, Picofile slugs, size, sha256,
duration, status ok/gone, processed flag) and counts/<lang>/<id>.tsv (word form<TAB>count; no sentences).
No film audio or transcript text is committed; no Picofile delete token is kept (the files simply expire).

  film_backup.py backup <media>          subtitle.yml, after delivery
  film_backup.py refresh                 daily (film-backup-refresh.yml): re-upload backups older than REFRESH_DAYS (20)
                                         that are not processed yet, so they never reach Picofile's 30 days; gone -> marked
  film_backup.py verify <id>             download a backup back and check its size and sha256
  film_backup.py open-index [dir]        check out the index branch into dir (default .film-index) for tools/film_vocab.py
Standard library + ffmpeg only."""
import hashlib, json, os, re, shutil, signal, subprocess, sys, tempfile, time, urllib.request, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = "https://www.picofile.com"
BRANCH = os.environ.get("FILM_INDEX_BRANCH", "film-backups")
IDX = ".film-index"
BUDGET = int(os.environ.get("FILM_BACKUP_SECONDS", "1200"))       # whole backup, hard cap
REFRESH_DAYS = float(os.environ.get("REFRESH_DAYS", "20"))
TEXT_FILES = ("subtitles.orig.srt", "ensemble.json", "asr.json", "analysis.json", "orig.json")
log = lambda *a: print("film-backup:", *a, flush=True)
WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")

# ---------------------------------------------------------------- small helpers
def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

def film_id(path):
    """Same film file -> same id: size + first and last 8 MB (fast on a 3 GB film)."""
    h = hashlib.sha256(); n = os.path.getsize(path); h.update(str(n).encode())
    with open(path, "rb") as f:
        h.update(f.read(8 << 20))
        if n > 16 << 20:
            f.seek(n - (8 << 20)); h.update(f.read())
    return h.hexdigest()[:16]

def duration(path):
    try:
        p = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=60)
        return round(float(p.stdout.strip()), 1)
    except Exception:
        return None

def encode_opus(src, dst, timeout=900):
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", src, "-map", "0:a:0", "-vn", "-ac", "1",
                    "-c:a", "libopus", "-b:a", "24k", "-application", "voip", dst],
                   check=True, timeout=timeout, capture_output=True)
    if not os.path.getsize(dst):
        raise RuntimeError("empty opus")

def word_counts(srt_text, lang):
    """word form -> count, with the lexicon's own key (Turkish İ/I, apostrophe suffix cut: Aliye'nin -> aliye)."""
    sys.path.insert(0, HERE)
    import lexicon as X
    out = {}
    for line in srt_text.splitlines():
        s = line.strip()
        if not s or s.isdigit() or "-->" in s:
            continue
        for t in WORD_RE.findall(s):
            k = X.key_of(t, lang).split("'")[0]
            if len(k) >= 2:
                out[k] = out.get(k, 0) + 1
    return out

def pico_upload(path, timeout=300):
    """scripts/pico_upload.py in a temp dir (its pico.txt with the delete token is thrown away) -> slug."""
    d = tempfile.mkdtemp()
    try:
        p = subprocess.run([sys.executable, os.path.join(HERE, "pico_upload.py"), os.path.abspath(path)], cwd=d,
                           capture_output=True, text=True, timeout=timeout)
        if p.returncode != 0:
            raise RuntimeError(f"pico_upload rc={p.returncode}: {(p.stderr or p.stdout)[-300:]}")
        return open(os.path.join(d, "pico.txt")).read().split()[1]
    finally:
        shutil.rmtree(d, ignore_errors=True)

class Gone(Exception):
    pass

def pico_link(slug):
    r = urllib.request.Request(f"{SITE}/api/f/{slug}/generate-link", method="POST", data=b"",
                               headers={"Content-Length": "0", "Origin": SITE, "Referer": SITE + "/",
                                        "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return json.loads(resp.read())["url"]
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            raise Gone(f"{slug}: HTTP {e.code}")
        raise

def pico_download(slug, dst, timeout=900):
    t0 = time.time()
    with urllib.request.urlopen(urllib.request.Request(pico_link(slug), headers={"User-Agent": "Mozilla/5.0"}),
                                timeout=120) as resp, open(dst, "wb") as f:
        while True:
            b = resp.read(1 << 20)
            if not b:
                break
            f.write(b)
            if time.time() - t0 > timeout:
                raise TimeoutError("download too slow")
    dt = time.time() - t0
    log(f"downloaded {slug}: {os.path.getsize(dst)/1e6:.1f} MB in {dt:.1f}s")
    return dst

# ---------------------------------------------------------------- index branch
def _git(*a, cwd=None, check=True):
    return subprocess.run(["git", "-c", "user.name=film-backup", "-c", "user.email=film-backup@users.noreply.github.com",
                           *a], cwd=cwd, capture_output=True, text=True, check=check, timeout=180)

def open_index(d=IDX):
    """The index branch checked out (detached) in d; a new empty tree when the branch does not exist yet."""
    if os.path.isdir(d):
        _git("worktree", "remove", "--force", d, check=False); shutil.rmtree(d, ignore_errors=True)
    _git("worktree", "prune", check=False)
    have = _git("fetch", "-q", "--depth", "50", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}",
                check=False).returncode == 0
    if have:
        _git("worktree", "add", "-f", "--detach", d, f"origin/{BRANCH}")
    else:
        _git("worktree", "add", "-f", "--detach", d, "HEAD")
        _git("checkout", "-q", "--orphan", f"new-{BRANCH}-{os.getpid()}", cwd=d)
        _git("rm", "-rfq", ".", cwd=d, check=False)
        for x in os.listdir(d):
            if x != ".git":
                p = os.path.join(d, x); shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    return d

def read_index(d=IDX):
    p = os.path.join(d, "index.jsonl")
    if not os.path.exists(p):
        return []
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]

def write_index(rows, d=IDX):
    with open(os.path.join(d, "index.jsonl"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")

def commit_index(change, msg, d=IDX, tries=5):
    """change(d) edits the checkout; committed and pushed, re-applied on top when another run pushed first."""
    for i in range(tries):
        if i:
            open_index(d)
        change(d)
        _git("add", "-A", ".", cwd=d)
        if _git("diff", "--cached", "--quiet", cwd=d, check=False).returncode == 0:
            return True
        _git("commit", "-qm", msg, cwd=d)
        if _git("push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}", cwd=d, check=False).returncode == 0:
            return True
        log("index push refused, retrying"); time.sleep(3 + 4 * i)
    return False

# ---------------------------------------------------------------- backup
def _alarm(*_):
    raise TimeoutError(f"backup over {BUDGET}s")

def backup(media, out="out", upload=pico_upload, index=True):
    """Returns the index row, or None. Never raises."""
    old = signal.signal(signal.SIGALRM, _alarm) if hasattr(signal, "SIGALRM") else None
    if old is not None:
        signal.alarm(BUDGET)
    work = tempfile.mkdtemp(prefix="filmbk-")
    try:
        return _backup(media, out, upload, index, work)
    except BaseException as e:      # noqa: also a timeout; a backup never breaks anything
        log("failed (ignored):", repr(e)[:300]); return None
    finally:
        if old is not None:
            signal.alarm(0); signal.signal(signal.SIGALRM, old)
        shutil.rmtree(work, ignore_errors=True)

def _backup(media, out, upload, index, work):
    t0 = time.time()
    meta = {}
    for n in ("orig.json", "asr.json"):
        try:
            meta = {**json.load(open(os.path.join(out, n))), **meta}
        except Exception:
            pass
    lang = (meta.get("lang") or "").strip()
    if not lang or lang == "fa":
        log(f"skipped (language {lang or 'unknown'})"); return None
    if not media or not os.path.isfile(media):
        log("skipped (no media file)"); return None
    fid = film_id(media)
    if index:
        open_index()
        if any(r.get("id") == fid and r.get("status") == "ok" for r in read_index()):
            log(f"{fid} already backed up"); return None
    aud = os.path.join(work, f"{fid}.opus")
    encode_opus(media, aud)
    zp = os.path.join(work, f"{fid}.text.zip")
    srt = ""
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for n in TEXT_FILES:
            p = os.path.join(out, n)
            if os.path.isfile(p):
                z.write(p, n)
                if n == "subtitles.orig.srt":
                    srt = open(p, encoding="utf-8", errors="ignore").read()
    counts = word_counts(srt, lang) if srt else {}
    row = {"id": fid, "lang": lang, "engine": str(meta.get("engine", ""))[:60],
           "date": time.strftime("%Y-%m-%d", time.gmtime()), "uploaded": int(time.time()),
           "duration_s": duration(aud), "run": os.environ.get("GITHUB_RUN_ID", ""),
           "tokens": sum(counts.values()), "status": "ok", "processed": False}
    for part, p in (("audio", aud), ("text", zp)):
        row[part] = {"slug": upload(p), "size": os.path.getsize(p), "sha256": sha256(p), "name": os.path.basename(p)}
    if index:
        def change(d):
            rows = [r for r in read_index(d) if r.get("id") != fid] + [row]
            write_index(rows, d)
            if counts:
                cd = os.path.join(d, "counts", lang); os.makedirs(cd, exist_ok=True)
                with open(os.path.join(cd, f"{fid}.tsv"), "w", encoding="utf-8") as f:
                    for k, c in sorted(counts.items(), key=lambda x: (-x[1], x[0])):
                        f.write(f"{k}\t{c}\n")
        if not commit_index(change, f"backup {fid} {lang}"):
            log("index not saved"); return None
    log(f"{fid} {lang}: audio {row['audio']['size']/1e6:.1f} MB ({row['duration_s']}s), "
        f"text {row['text']['size']/1e3:.0f} kB, {len(counts)} word forms, {time.time() - t0:.0f}s")
    return row

# ---------------------------------------------------------------- refresh / verify
def refresh(now=None, days=REFRESH_DAYS, upload=pico_upload, download=pico_download):
    """Re-upload not-processed backups older than `days` (Picofile keeps anonymous files 30 days)."""
    now = now or time.time()
    open_index()
    todo = [r for r in read_index() if r.get("status") == "ok" and not r.get("processed")
            and now - r.get("uploaded", 0) >= days * 86400]
    log(f"refresh: {len(todo)} due")
    done = {}
    work = tempfile.mkdtemp(prefix="filmrf-")
    try:
        for r in todo:
            new = {"uploaded": int(time.time())}
            try:
                for part in ("audio", "text"):
                    info = r[part]; p = os.path.join(work, info["name"])
                    download(info["slug"], p)
                    if os.path.getsize(p) != info["size"] or sha256(p) != info["sha256"]:
                        raise RuntimeError(f"{part} changed on the server")
                    new[part] = {**info, "slug": upload(p)}
                    os.remove(p)
                done[r["id"]] = new; log(f"refreshed {r['id']}")
            except Gone as e:
                done[r["id"]] = {"status": "gone", "gone_at": time.strftime("%Y-%m-%d", time.gmtime())}
                log(f"GONE {r['id']}: {e}")
            except Exception as e:
                log(f"refresh {r['id']} failed (next run retries): {repr(e)[:200]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if done:
        def change(d):
            write_index([{**x, **done.get(x.get("id"), {})} for x in read_index(d)], d)
        commit_index(change, f"refresh {len(done)} backups")
    return done

def verify(fid):
    open_index()
    r = next(x for x in read_index() if x["id"] == fid)
    ok = True
    for part in ("audio", "text"):
        info = r[part]; p = tempfile.mktemp(suffix=info["name"])
        pico_download(info["slug"], p)
        same = os.path.getsize(p) == info["size"] and sha256(p) == info["sha256"]
        log(f"verify {part}: {os.path.getsize(p)} bytes, sha256 {'SAME' if same else 'DIFFERENT'}")
        ok &= same; os.remove(p)
    return ok

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "backup":
        backup(sys.argv[2] if len(sys.argv) > 2 else "")
        sys.exit(0)                 # always: the subtitle job must not fail because of this
    if cmd == "refresh":
        refresh(); sys.exit(0)
    if cmd == "verify":
        sys.exit(0 if verify(sys.argv[2]) else 1)
    if cmd == "open-index":
        print(open_index(sys.argv[2] if len(sys.argv) > 2 else IDX)); sys.exit(0)
    sys.exit(__doc__)
