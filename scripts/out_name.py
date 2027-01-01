"""Name of the delivered files = the original film's file name (Ali 2027-01-01): <stem>-fa.mp4 (burned film),
<stem>.fa.srt / <stem>.fa.txt (Persian subtitles), <stem>.orig.txt (audio mode transcript). Without a known name the
old names stay (film-fa.mp4, subtitles.fa.srt ...).
The stem comes from, in order: in/src.name (Telegram document/video file name written by tg.py download, or the
link's Content-Disposition / URL name written by fetch_url.sh), the file_name input (Bale), the URL's last path part
(only when it has a media extension), yt-dlp's title (in_title.txt).
Only characters that are illegal in file names (or break curl -F uploads) are replaced; Persian/Turkish letters stay.
usage: out_name.py [url]   -> prints the stem, or nothing"""
import os, re, sys, unicodedata, urllib.parse

MEDIA_EXT = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv", ".ts", ".mpg", ".mpeg", ".3gp",
             ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac", ".wma", ".amr", ".mka")
ILLEGAL = re.compile(r'[<>:"/\\|?*;\x00-\x1f\x7f]')
MAX_BYTES = 150

def stem(raw):
    """'Kış Uykusu (2014).mkv' -> 'Kış Uykusu (2014)'; '' when nothing usable is left."""
    n = unicodedata.normalize("NFC", str(raw or "")).strip()
    n = n.replace("\\", "/").rsplit("/", 1)[-1]
    b, e = os.path.splitext(n)
    if e.lower() in MEDIA_EXT or e.lower() in (".srt", ".vtt", ".zip", ".part"):
        n = b
    n = ILLEGAL.sub("_", n)
    n = "".join(c for c in n if unicodedata.category(c) not in ("Cc", "Cf") or c in "\u200c\u200d")   # keep ZWNJ
    n = " ".join(n.split()).strip(" .")
    while len(n.encode("utf-8")) > MAX_BYTES:
        n = n[:-1]
    n = n.strip(" .")
    if not n or set(n) <= set("_-. ") or n.lower() in ("src", "file", "video", "download"):
        return ""
    return n

def from_url(url):
    try:
        p = urllib.parse.urlparse(url or "")
        last = urllib.parse.unquote(p.path.rstrip("/").rsplit("/", 1)[-1])
    except Exception:
        return ""
    return stem(last) if os.path.splitext(last)[1].lower() in MEDIA_EXT else ""

def pick(url="", file_name="", src_name_file="in/src.name", title_file="in_title.txt"):
    for f in (src_name_file,):
        try:
            s = stem(open(f, encoding="utf-8", errors="ignore").read().strip().splitlines()[0])
            if s: return s
        except (OSError, IndexError):
            pass
    s = stem(file_name) or from_url(url)
    if s: return s
    try:
        return stem(open(title_file, encoding="utf-8", errors="ignore").read().strip().splitlines()[0])
    except (OSError, IndexError):
        return ""

if __name__ == "__main__":
    try:
        print(pick(sys.argv[1] if len(sys.argv) > 1 else "", os.environ.get("FILE_NAME", "")))
    except Exception:
        print("")
