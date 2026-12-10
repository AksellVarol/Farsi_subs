"""Upload one file to Picofile (anonymous TUS) and print a direct download link.
usage: pico_upload.py <file>   (appends "<epoch> <slug> <deleteToken>" to pico.txt for cleanup)"""
import base64, json, os, sys, time, zipfile, urllib.request

SITE = "https://www.picofile.com"
UA = {"Tus-Resumable": "1.0.0", "Origin": SITE, "Referer": SITE + "/", "User-Agent": "Mozilla/5.0"}
CHUNK = int(os.environ.get("PICO_CHUNK", str(8 * 1024 * 1024)))

def req(method, url, headers=None, data=None, tries=6):
    for i in range(tries):
        try:
            r = urllib.request.Request(url, method=method, data=data, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(r, timeout=600) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code not in (409, 423, 429): raise
            err = e
        except Exception as e:
            err = e
        print("retry", method, i, err, file=sys.stderr, flush=True); time.sleep(3 * (i + 1))
    raise err

# allowed extensions come from the site's own upload config
html = req("GET", SITE + "/")[2].decode("utf-8", "ignore").replace('\\"', '"')
try:
    cfg = html[html.index('"maxFileSizeBytes"'):]
    allowed = json.loads("{" + cfg[:cfg.index("]") + 1] + "}")["allowedExtensions"]
except Exception:
    allowed = [".mp4", ".mkv", ".zip", ".7z", ".rar"]

f = sys.argv[1]
name = os.path.basename(f)
if os.path.splitext(name)[1].lower() not in allowed:   # wrap unsupported types in a store-only zip
    z = f + ".zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED, allowZip64=True) as zf: zf.write(f, name)
    f, name = z, name + ".zip"
size = os.path.getsize(f)
ctype = "video/mp4" if name.lower().endswith(".mp4") else "application/octet-stream"
meta = "filename " + base64.b64encode(name.encode()).decode() + ",filetype " + base64.b64encode(ctype.encode()).decode()
st, h, _ = req("POST", SITE + "/uploads", {"Upload-Length": str(size), "Upload-Metadata": meta, "Content-Length": "0"}, b"")
h = {k.lower(): v for k, v in h.items()}
url = h["location"] if h["location"].startswith("http") else SITE + h["location"]
off = 0
with open(f, "rb") as fh:
    while off < size:
        fh.seek(off); chunk = fh.read(CHUNK)
        try:
            st, h, _ = req("PATCH", url, {"Upload-Offset": str(off), "Content-Type": "application/offset+octet-stream"}, chunk)
        except Exception:
            # find out where the server is and resume from there
            st, h, _ = req("HEAD", url)
        h = {k.lower(): v for k, v in h.items()}
        off = int(h.get("upload-offset", off))
        print(f"  {off/1e6:.0f}/{size/1e6:.0f} MB", file=sys.stderr, flush=True)
if h.get("storage-result") != "stored":
    sys.exit(f"picofile refused the file: {h.get('storage-result')}")
slug, tok = h["storage-slug"], h.get("storage-deletetoken", "")
link = json.loads(req("POST", f"{SITE}/api/f/{slug}/generate-link", {"Content-Length": "0"}, b"")[2])["url"]
with open("pico.txt", "a") as t: t.write(f"{int(time.time())} {slug} {tok}\n")
print(link)
