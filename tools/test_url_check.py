"""Tests for scripts/url_check.py (link check of the Filmsubs bot) and scripts/fetch_url.sh, against a local HTTP server.
run: python tools/test_url_check.py      (no network needed)"""
import calendar, hashlib, http.server, os, subprocess, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
for _k in ("no_proxy", "NO_PROXY"):      # the local test server must not go through a proxy
    os.environ[_k] = "127.0.0.1,localhost"
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import url_check as U

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

# ---------------------------------------------------------------- pure functions
now = time.time()
def amz(sec_ago, expires):
    d = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now - sec_ago))
    return f"https://t3.storage.dev/b/k/film.mp4?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Date={d}&X-Amz-Expires={expires}&X-Amz-Signature=ab"
check("SigV4 expiry: 12 h link made 1 h ago has ~11 h left", 39500 < U.s3_expiry(amz(3600, 43200), now) <= 39600)
check("SigV4 expiry: expired link is negative", U.s3_expiry(amz(50000, 43200), now) < 0)
check("SigV2 Expires=epoch", abs(U.s3_expiry(f"https://x/y.mp4?Expires={int(now) + 600}&Signature=z", now) - 600) <= 1)
check("no signature -> None", U.s3_expiry("https://pixeldrain.com/api/file/abc?download") is None)
r = U.classify(200, {"Content-Type": "video/mp4", "Content-Length": "123456789"}, url="https://h/film.mp4")
check("200 video -> file with size and name", r["kind"] == "file" and r["size"] == 123456789 and r["name"] == "film.mp4")
r = U.classify(206, {"Content-Range": "bytes 0-0/987654321", "Content-Disposition": "attachment; filename*=UTF-8''%D9%81%DB%8C%D9%84%D9%85.mkv"}, url="https://h/x")
check("206 ranged GET -> total size + Persian file name", r["size"] == 987654321 and r["name"] == "فیلم.mkv")
check("403 with expired body -> expired", U.classify(403, {}, b"<Error><Code>AccessDenied</Code><Message>Request has expired</Message>", "https://h/a")["kind"] == "expired")
check("403 on an expired signature -> expired", U.classify(403, {}, b"", amz(50000, 43200))["kind"] == "expired")
check("403 otherwise -> denied", U.classify(403, {}, b"<Error>AccessDenied</Error>", "https://h/a.mp4")["kind"] == "denied")
check("404 -> notfound", U.classify(404, {}, b"", "https://h/a.mp4")["kind"] == "notfound")
check("HTML page -> page", U.classify(200, {"Content-Type": "text/html; charset=utf-8"}, b"<!DOCTYPE html><html>", "https://drive.example/view")["kind"] == "page")
check("too big -> toobig", U.classify(200, {"Content-Length": str(int(U.MAX_BYTES) + 1)}, url="https://h/a.mkv")["kind"] == "toobig")
ok, t = U.message({"kind": "file", "size": 1_500_000_000, "name": "film.mkv", "expires_in": 40000})
check("file reply: ok, size and name in Persian", ok and "۱٫۵ گیگ" in t and "film.mkv" in t)
ok, t = U.message({"kind": "file", "size": 10**8, "name": "a.mp4", "expires_in": 900})
check("short validity warning", ok and "۱۵ دقیقه" in t)
for k in ("expired", "notfound", "denied", "toobig", "error"):
    ok, t = U.message({"kind": k, "size": int(U.MAX_BYTES) * 2})
    check(f"{k}: stop with a Persian reason", not ok and len(t) > 20)
ok, t = U.message({"kind": "page", "url": "https://drive.example/view"})
check("HTML page of a cloud drive: stop", not ok and "صفحهٔ وب" in t)
ok, t = U.message({"kind": "page", "url": "https://www.youtube.com/watch?v=x"})
check("video site page: continue with yt-dlp", ok)
check("human sizes", U.human_size(1_500_000_000) == "۱٫۵ گیگ" and U.human_size(700_000_000) == "۷۰۰ مگ")

# ---------------------------------------------------------------- local server
BODY = os.urandom(300_000)
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, headers, body=b""):
        self.send_response(code)
        for k, v in headers.items(): self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and body: self.wfile.write(body)
    def do_HEAD(self): self.do_GET()
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/film.mp4" or (p == "/signed.mp4" and self.command == "GET"):
            rng = self.headers.get("Range")
            if rng:
                a, b = rng.split("=")[1].split("-"); a = int(a); b = int(b) if b else len(BODY) - 1
                return self._send(206, {"Content-Type": "video/mp4", "Content-Range": f"bytes {a}-{b}/{len(BODY)}",
                                        "Content-Length": str(b - a + 1), "Accept-Ranges": "bytes"}, BODY[a:b + 1])
            return self._send(200, {"Content-Type": "video/mp4", "Content-Length": str(len(BODY)), "Accept-Ranges": "bytes"}, BODY)
        if p == "/signed.mp4":                     # presigned GET-only: HEAD is refused
            return self._send(403, {"Content-Type": "application/xml"}, b"<Error>SignatureDoesNotMatch</Error>")
        if p == "/expired.mp4":
            return self._send(403, {"Content-Type": "application/xml"}, b"<Error><Code>AccessDenied</Code><Message>Request has expired</Message></Error>")
        if p == "/page":
            return self._send(200, {"Content-Type": "text/html"}, b"<!doctype html><html><body>download</body></html>")
        if p == "/redirect":
            return self._send(302, {"Location": "/film.mp4"})
        if p == "/huge.mkv":
            return self._send(200, {"Content-Type": "video/x-matroska", "Content-Length": str(int(U.MAX_BYTES) * 3)})
        return self._send(404, {"Content-Type": "text/plain"}, b"not found")

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
cases = {"/film.mp4": "file", "/signed.mp4": "file", "/expired.mp4": "expired", "/page": "page", "/redirect": "file",
         "/missing.mp4": "notfound", "/huge.mkv": "toobig"}
for path, want in cases.items():
    r = U.probe(base + path, timeout=10)
    check(f"probe {path} -> {want} (got {r['kind']})", r["kind"] == want)
r = U.probe(base + "/signed.mp4", timeout=10)
check("HEAD refused -> ranged GET gives the size", r["size"] == len(BODY))
ok, t, r = U.check_link(base + "/film.mp4")
check("check_link ok with size", ok and r["size"] == len(BODY) and "film.mp4" in t)
ok, t, r = U.check_link("http://127.0.0.1:1/nothing.mp4", timeout=3)
check("unreachable -> stop", not ok and r["kind"] == "error")
ok, t, r = U.check_link("not a url")
check("not a URL -> stop", not ok)

# ---------------------------------------------------------------- fetch_url.sh
sh = os.path.join(HERE, "..", "scripts", "fetch_url.sh")
tmp = tempfile.mkdtemp()
def fetch(path):
    out = os.path.join(tmp, "src")
    for f in (out, out + ".why"):
        if os.path.exists(f): os.remove(f)
    p = subprocess.run(["bash", sh, base + path, out], capture_output=True, text=True, timeout=120)
    why = open(out + ".why", encoding="utf-8").read() if os.path.exists(out + ".why") else ""
    return p.returncode, out, why
rc, out, _ = fetch("/film.mp4")
check("fetch_url: file downloaded intact", rc == 0 and hashlib.sha1(open(out, "rb").read()).digest() == hashlib.sha1(BODY).digest())
rc, out, _ = fetch("/signed.mp4")
check("fetch_url: presigned GET-only link downloaded", rc == 0 and os.path.getsize(out) == len(BODY))
rc, _, why = fetch("/expired.mp4")
check("fetch_url: expired -> 4 + Persian reason", rc == 4 and "منقضی" in why)
rc, _, why = fetch("/missing.mp4")
check("fetch_url: 404 -> 4 + Persian reason", rc == 4 and "۴۰۴" in why)
rc, _, _ = fetch("/page")
check("fetch_url: HTML page -> 3 (yt-dlp)", rc == 3)
rc, _, why = fetch("/huge.mkv")
check("fetch_url: too big -> 4", rc == 4 and why)
srv.shutdown()
print("ALL PASSED" if not fails else f"FAILED {fails}")
sys.exit(1 if fails else 0)
