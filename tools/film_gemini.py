"""Gemini transcript of the backed-up film audio -> that film's word counts (Ali 2027-01-02: TinyASR's text is not
accurate enough for the film-word queue). Runs in film-vocab.yml before the queue is built, never in the delivery path.

For every index row (film-backups branch) with status ok whose counts_source is not "gemini" yet:
  download the Opus backup (Picofile or Pixeldrain, sha256 checked) -> split into GEMINI_CHUNK_S (1200 s) pieces (free tier: 20 requests per model per day, so a 2 h 19 min episode = 7 requests) with
  ffmpeg (stream copy) -> each piece to Gemini (audio inline, language from the row, plain verbatim transcript in that
  language, no translation, no timestamps) -> word counts with the same key as scripts/film_backup.word_counts ->
  counts/<lang>/<id>.tsv replaced, row gets counts_source "gemini" + a small "gemini" note (model, chunks, tokens).
If any chunk fails (every model refused, or the daily quota is gone) the film keeps its job-transcript counts
(counts_source "asr") and gets "gemini_error"; it is tried again in a later run (at most GEMINI_FILM_TRIES=3 failed
attempts; a quota stop does not count as an attempt). The transcript text itself is never committed.
429 rules (as in scripts/subs_lib.py): a daily/quota answer (or Retry-After > 1 h) drops that model for the run; when
every model is dropped the whole run stops; a plain 429/503 pauses (Retry-After or 20-60 s) and tries again (3x per
model and chunk). 401/403 = bad key: stop. 404 = model gone: drop it.
usage: film_gemini.py [--index .film-index] [--max-films 3]   (GEMINI_KEY in the environment; no key = nothing done)"""
import argparse, base64, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import film_backup as B

MODELS = [m for m in [os.environ.get("GEMINI_AUDIO_MODEL"), "gemini-3.5-flash", "gemini-3.8-flash",
                      "gemini-flash-latest", "gemini-3.5-flash-lite"] if m]
CHUNK_S = int(os.environ.get("GEMINI_CHUNK_S", "1200"))
FILM_TRIES = int(os.environ.get("GEMINI_FILM_TRIES", "3"))
LANG_NAMES = {"tr": "Turkish", "en": "English", "es": "Spanish", "de": "German", "fr": "French", "ar": "Arabic",
              "ru": "Russian", "it": "Italian", "pt": "Portuguese", "ko": "Korean", "ja": "Japanese"}
QUOTA_WORDS = ("per day", "perday", "per_day", "daily", "requests per day", "limit: 0", "quota exhausted",
               "quota has been exhausted", "free_tier_requests", "per month")
log = lambda *a: print("film-gemini:", *a, flush=True)

class StopRun(Exception):
    """Nothing more can be done with Gemini in this run (quota gone on every model, or a bad key)."""

class ChunkFailed(Exception):
    pass

def prompt(lang):
    name = LANG_NAMES.get(lang, lang)
    return (f"Transcribe this audio verbatim. The speech is in {name} (language code {lang}). Write exactly what is "
            f"said, in {name}, in its normal spelling with its own letters (for Turkish: ç ğ ı İ ö ş ü). Include "
            "slang, swear words, names and repetitions as spoken. Do NOT translate, summarise or correct anything. "
            "No timestamps, no speaker labels, no notes, no descriptions of music or sounds. One line per sentence. "
            "Speech in another language: write it as spoken in that language. If there is no speech, answer with "
            "nothing.")

def split_audio(src, d, seconds=None):
    """Opus file -> sorted chunk paths of about `seconds` each (stream copy, no re-encode)."""
    seconds = seconds or CHUNK_S
    os.makedirs(d, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", src, "-map", "0:a:0", "-c", "copy", "-f",
                    "segment", "-segment_time", str(seconds), "-reset_timestamps", "1",
                    os.path.join(d, "c%03d.ogg")], check=True, capture_output=True, timeout=600)
    return sorted(os.path.join(d, n) for n in os.listdir(d) if n.startswith("c") and n.endswith(".ogg"))

def http_post(url, body, key, timeout=600):
    """-> (status, text, retry_after seconds or None)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "ignore"), None
    except urllib.error.HTTPError as e:
        ra = e.headers.get("Retry-After") if e.headers else None
        try:
            ra = float(ra) if ra else None
        except ValueError:
            ra = None
        return e.code, e.read().decode("utf-8", "ignore"), ra

def classify(code, body, retry_after):
    """'ok' | 'key' (stop the run) | 'model' (drop the model for the run) | 'rate' (pause, retry) | 'error'."""
    b = (body or "").lower()
    if code == 200:
        return "ok"
    if code in (401, 403) or "api key not valid" in b or "api_key_invalid" in b:
        return "key"
    if code == 404 or (code == 400 and "model" in b and ("not found" in b or "not supported" in b)):
        return "model"
    if code == 429 or "resource_exhausted" in b:
        m = re.search(r'"retrydelay"\s*:\s*"(\d+(?:\.\d+)?)s"', b)
        wait = max(retry_after or 0, float(m.group(1)) if m else 0)
        if any(w in b for w in QUOTA_WORDS) or wait > 3600:
            return "model"
        return "rate"
    if code in (500, 502, 503, 504):
        return "rate"
    return "error"

class Gemini:
    def __init__(self, key, models=None, post=http_post, sleep=time.sleep):
        self.key, self.models, self.post, self.sleep = key, list(models or MODELS), post, sleep
        self.dead = set()
        self.tokens_in = self.tokens_out = 0

    def alive(self):
        return [m for m in self.models if m not in self.dead]

    def transcribe(self, path, lang):
        data = base64.b64encode(open(path, "rb").read()).decode()
        body = {"contents": [{"parts": [{"text": prompt(lang)},
                                        {"inline_data": {"mime_type": "audio/ogg", "data": data}}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 32768}}
        last = ""
        for model in self.alive():
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            for attempt in range(3):
                code, text, ra = self.post(url, body, self.key)
                kind = classify(code, text, ra)
                if kind == "ok":
                    try:
                        js = json.loads(text)
                        cand = js["candidates"][0]
                        out = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
                        u = js.get("usageMetadata") or {}
                        self.tokens_in += int(u.get("promptTokenCount") or 0)
                        self.tokens_out += int(u.get("candidatesTokenCount") or 0) + int(u.get("thoughtsTokenCount") or 0)
                        if cand.get("finishReason") not in (None, "STOP", "MAX_TOKENS"):
                            raise ValueError("finishReason " + str(cand.get("finishReason")))
                        return model, out
                    except Exception as e:
                        last = f"{model}: bad answer {repr(e)[:150]}"; break
                last = f"{model}: HTTP {code} {text[:200]}"
                if kind == "key":
                    raise StopRun("Gemini key refused: " + last)
                if kind == "model":
                    self.dead.add(model); log(f"model dropped for this run: {last}"); break
                if kind == "rate":
                    wait = min(max(ra or 0, 20 * (attempt + 1)), 120)
                    log(f"rate limited ({model}), pausing {wait:.0f}s"); self.sleep(wait); continue
                break           # other error: next model
        if not self.alive():
            raise StopRun("every Gemini model is out of quota for today: " + last)
        raise ChunkFailed(last)

def transcribe_film(audio, lang, gem, work):
    """-> (text, note) or raises ChunkFailed / StopRun."""
    chunks = split_audio(audio, os.path.join(work, "chunks"))
    if not chunks:
        raise ChunkFailed("no audio chunks")
    texts, used, t0 = [], set(), time.time()
    tin, tout = gem.tokens_in, gem.tokens_out
    for i, c in enumerate(chunks):
        model, txt = gem.transcribe(c, lang)
        used.add(model); texts.append(txt.strip())
        log(f"chunk {i + 1}/{len(chunks)}: {model}, {len(txt.split())} words, {time.time() - t0:.0f}s so far")
    note = {"models": sorted(used), "chunks": len(chunks), "chunk_s": CHUNK_S, "seconds": round(time.time() - t0),
            "tokens_in": gem.tokens_in - tin, "tokens_out": gem.tokens_out - tout,
            "date": time.strftime("%Y-%m-%d", time.gmtime())}
    return "\n".join(texts), note

def due(rows, tries=FILM_TRIES):
    return [r for r in rows if r.get("status") == "ok" and r.get("counts_source") != "gemini"
            and int(r.get("gemini_tries", 0)) < tries and r.get("lang") and r.get("lang") != "fa"]

def run(index=B.IDX, max_films=3, key=None, gem=None, download=B.download, commit=True):
    key = key if key is not None else os.environ.get("GEMINI_KEY", "").strip()
    if not key and gem is None:
        log("GEMINI_KEY not set: films keep their job-transcript counts"); return {}
    gem = gem or Gemini(key)
    if commit:
        B.open_index(index)
    todo = due(B.read_index(index))[:max_films]
    log(f"{len(todo)} film(s) to transcribe")
    results = {}           # id -> (row changes, counts or None)
    for r in todo:
        fid, lang = r["id"], r["lang"]
        work = tempfile.mkdtemp(prefix="filmgem-")
        try:
            aud = os.path.join(work, r["audio"]["name"])
            download(r["audio"], aud)
            if os.path.getsize(aud) != r["audio"]["size"] or B.sha256(aud) != r["audio"]["sha256"]:
                raise ChunkFailed("audio changed on the server")
            text, note = transcribe_film(aud, lang, gem, work)
            counts = B.word_counts(text, lang)
            if not counts:
                raise ChunkFailed("Gemini gave no words")
            results[fid] = ({"counts_source": "gemini", "gemini": note, "tokens_asr": r.get("tokens"),
                             "tokens": sum(counts.values()), "gemini_error": None}, counts)
            log(f"{fid} {lang}: Gemini {sum(counts.values())} words / {len(counts)} forms "
                f"(job transcript had {r.get('tokens')}), {note['tokens_in']} in / {note['tokens_out']} out tokens")
        except StopRun as e:
            log(f"{fid}: stopped, {e}; it keeps its job-transcript counts and is tried next run")
            results[fid] = ({"gemini_error": str(e)[:300]}, None)
            break
        except B.Gone as e:
            results[fid] = ({"gemini_error": f"audio gone: {e}", "gemini_tries": FILM_TRIES}, None)
        except Exception as e:
            log(f"{fid}: Gemini transcript failed, keeping the job-transcript counts: {repr(e)[:300]}")
            results[fid] = ({"gemini_error": repr(e)[:300], "gemini_tries": int(r.get("gemini_tries", 0)) + 1}, None)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if results:
        def change(d):
            rows = B.read_index(d)
            for x in rows:
                if x.get("id") in results:
                    upd, counts = results[x["id"]]
                    x.update(upd)
                    if x.get("gemini_error") is None:
                        x.pop("gemini_error", None)
                    if counts:
                        B.save_counts(d, x["lang"], x["id"], counts)
            B.write_index(rows, d)
        if commit:
            ok = B.commit_index(change, f"gemini counts for {sum(1 for v in results.values() if v[1])} film(s)", d=index)
            log("index saved" if ok else "index NOT saved")
        else:
            change(index)
    return results

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=B.IDX)
    ap.add_argument("--max-films", type=int, default=int(os.environ.get("GEMINI_MAX_FILMS", "3")))
    a = ap.parse_args()
    try:
        run(a.index, a.max_films)
    except Exception as e:      # noqa: the queue step runs anyway with the counts already there
        log("failed (ignored):", repr(e)[:300])
    sys.exit(0)
