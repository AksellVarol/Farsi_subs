"""Direct film links (presigned S3/Tigris/Yeap, Pixeldrain, Linkulu, any http(s) file link) for the Filmsubs bot.

probe(url)  -> dict: kind = file | page | expired | notfound | denied | toobig | error, plus size, ctype, name,
               status, expires_in (seconds left on an S3-style signature, or None).
               HEAD first; a server that refuses HEAD (or a presigned GET-only URL: 403/405) gets a 1-byte range GET.
message(r)  -> the bot's Persian reply for that result.
usage (CI):  url_check.py <url>   -> prints the JSON result, exit 0 for file/page, 2 otherwise.
Standard library only; pure classify() for the unit tests (tools/test_url_check.py)."""
import calendar, json, re, sys, time, urllib.error, urllib.parse, urllib.request

import os
# the runner disk after subtitle.yml's cleanup must hold the film, its audio, the burned copy and the models:
# url-test.yml measured 112 GB free after the cleanup (145 GB root disk), so 45 GB films leave ~20 GB spare
MAX_BYTES = int(float(os.environ.get("SUB_MAX_BYTES") or 45e9))
# page links yt-dlp handles (a film page there is fine); any other HTML page is not a direct file link
VIDEO_SITES = ("youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "aparat.com", "instagram.com", "twitter.com",
               "x.com", "tiktok.com", "facebook.com", "fb.watch", "ok.ru", "vk.com", "archive.org", "twitch.tv",
               "soundcloud.com", "reddit.com", "bilibili.com", "rumble.com", "streamable.com", "telewebion.com")
UA = "Mozilla/5.0 (X11; Linux x86_64) filmsubs/1.0"
MEDIA_EXT = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts", ".m2ts", ".wmv", ".flv", ".mpg", ".mpeg",
             ".3gp", ".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".zip", ".7z", ".rar")
EXPIRED_HINTS = ("request has expired", "expiredtoken", "token expired", "signature expired", "link expired",
                 "url has expired", "expired")

def s3_expiry(url, now=None):
    """Seconds left on a presigned URL: SigV4 (X-Amz-Date + X-Amz-Expires), SigV2 (Expires=epoch), or 'expires'/'e'
    epoch query keys used by some hosts. None when the URL carries no expiry."""
    q = {k.lower(): v for k, v in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)}
    now = time.time() if now is None else now
    try:
        if "x-amz-date" in q and "x-amz-expires" in q:
            t0 = calendar.timegm(time.strptime(q["x-amz-date"], "%Y%m%dT%H%M%SZ"))
            return int(t0 + int(q["x-amz-expires"]) - now)
        for k in ("expires", "e", "exp"):
            if k in q and q[k].isdigit() and len(q[k]) >= 9:
                return int(int(q[k]) - now)
    except Exception:
        pass
    return None

def _name(url, headers):
    cd = headers.get("content-disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    if m:
        return urllib.parse.unquote(m.group(1)).strip()
    return urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])

def _size(headers):
    cr = headers.get("content-range", "")
    m = re.search(r"/(\d+)\s*$", cr)
    if m:
        return int(m.group(1))
    cl = headers.get("content-length", "")
    return int(cl) if cl.isdigit() else None

def video_site(url):
    h = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return any(h == d or h.endswith("." + d) for d in VIDEO_SITES)

def classify(status, headers, body_head=b"", url="", ranged=False):
    """status: final HTTP status (after redirects). headers: lower-case dict. body_head: first bytes of a body."""
    h = {k.lower(): v for k, v in (headers or {}).items()}
    body = (body_head or b"")[:4000].decode("utf-8", "replace").lower()
    exp = s3_expiry(url)
    out = {"status": status, "ctype": h.get("content-type", "").split(";")[0].strip().lower(), "size": None,
           "name": _name(url, h), "expires_in": exp}
    if status in (401, 403):
        if (exp is not None and exp <= 0) or any(x in body for x in EXPIRED_HINTS):
            return {**out, "kind": "expired"}
        return {**out, "kind": "denied"}
    if status == 400 and (any(x in body for x in EXPIRED_HINTS) or (exp is not None and exp <= 0)):
        return {**out, "kind": "expired"}
    if status in (404, 410):
        return {**out, "kind": "notfound"}
    if not (200 <= status < 300):
        return {**out, "kind": "error"}
    size = _size(h)
    out["size"] = size
    ct = out["ctype"]
    looks_html = ct in ("text/html", "application/xhtml+xml") or body.lstrip().startswith(("<!doctype html", "<html"))
    if looks_html and not out["name"].lower().endswith(MEDIA_EXT):
        return {**out, "kind": "page"}
    if size is not None and size > MAX_BYTES:
        return {**out, "kind": "toobig"}
    return {**out, "kind": "file"}

def _req(url, method, rng=False, timeout=25):
    hdr = {"User-Agent": UA, "Accept": "*/*"}
    if rng:
        hdr["Range"] = "bytes=0-0"
    return urllib.request.Request(url, method=method, headers=hdr)

def probe(url, timeout=25):
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return {"kind": "error", "status": 0, "ctype": "", "size": None, "name": "", "expires_in": None}
    tries = [("HEAD", False), ("GET", True)]
    last = None
    for method, rng in tries:
        try:
            with urllib.request.urlopen(_req(url, method, rng), timeout=timeout) as r:
                body = r.read(4000) if method == "GET" else b""
                res = classify(r.status, dict(r.headers.items()), body, r.geturl() or url, rng)
                # a HEAD that says html may be a page that redirects by script: confirm with GET
                if method == "HEAD" and res["kind"] == "page":
                    last = res; continue
                return res
        except urllib.error.HTTPError as e:
            try: body = e.read(4000)
            except Exception: body = b""
            res = classify(e.code, dict(e.headers.items()) if e.headers else {}, body, url, rng)
            last = res
            # HEAD is often refused (405/403/400/501) on presigned GET URLs or CDNs: retry with a ranged GET
            if method == "HEAD":
                continue
            return res
        except Exception as e:
            last = {"kind": "error", "status": 0, "ctype": "", "size": None, "name": "", "expires_in": s3_expiry(url),
                    "error": str(e)[:200]}
    return last

def human_size(n):
    if not n:
        return ""
    for unit, d in (("گیگ", 1e9), ("مگ", 1e6), ("کیلوبایت", 1e3)):
        if n >= d:
            return f"{n / d:.1f}".rstrip("0").rstrip(".").translate(str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫")) + " " + unit
    return f"{n} بایت"

def human_left(sec):
    fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    if sec >= 3600:
        return f"{sec // 3600} ساعت".translate(fa)
    return f"{max(1, sec // 60)} دقیقه".translate(fa)

def message(r):
    """Persian reply to the link. ok=False -> the bot stops there."""
    k = r.get("kind")
    if k == "expired":
        return False, "⌛️ این لینک منقضی شده (یا امضاش دیگه معتبر نیست). یه لینک تازه بساز و همین‌جا بفرست."
    if k == "notfound":
        return False, "❌ فایلی پشت این لینک نیست (۴۰۴). لینک رو دوباره کپی کن؛ شاید فایل پاک شده."
    if k == "denied":
        return False, ("🔒 سرور اجازهٔ دانلود نداد (۴۰۳). لینک باید مستقیم و عمومی باشه، مثل لینک امضاشدهٔ S3 یا "
                       "Pixeldrain؛ لینکی که ورود به حساب می‌خواد کار نمی‌کنه.")
    if k == "toobig":
        return False, f"📦 فایل {human_size(r.get('size'))}ه؛ بیشتر از سقف {human_size(MAX_BYTES)} سرور پردازشه."
    if k == "error":
        return False, "⚠️ به این لینک نرسیدم (سرور جواب نداد). مطمئنی لینک مستقیم دانلوده؟ دوباره بفرستش."
    if k == "page" and video_site(r.get("url", "")):
        return True, "🌐 لینک صفحهٔ ویدیوئه؛ با yt-dlp دانلودش می‌کنم."
    if k == "page":
        return False, ("🌐 این لینک یه صفحهٔ وبه، نه فایل مستقیم. لینک مستقیم خود فایل رو بفرست (همونی که دانلود منیجر "
                       "می‌گیره؛ معمولاً با دکمهٔ «دانلود» توی همون صفحه ساخته می‌شه).")
    parts = ["🔗 لینک مستقیم رسید"]
    extra = [x for x in (human_size(r.get("size")), r.get("name") if r.get("name") and len(r["name"]) < 60 else "") if x]
    if extra:
        parts[0] += " (" + "، ".join(extra) + ")"
    exp = r.get("expires_in")
    if exp is not None and exp < 3600:
        parts.append(f"⏰ فقط {human_left(exp)} از اعتبار لینک مونده؛ زود انتخاب کن تا دانلود شروع بشه.")
    return True, "\n".join(parts) + "."

def check_link(url, timeout=25):
    """For the bot (scripts/poll.py): (ok, Persian text, result). A checker failure never blocks the job."""
    try:
        r = probe(url, timeout)
        r["url"] = url
        ok, text = message(r)
        return ok, text, r
    except Exception as e:
        return True, "", {"kind": "unchecked", "error": str(e)[:200]}

if __name__ == "__main__":
    res = probe(sys.argv[1])
    res["url"] = sys.argv[1]
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(0 if res.get("kind") in ("file", "page") else 2)
