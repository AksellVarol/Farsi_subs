"""Tests for scripts/out_name.py: delivered files keep the original film name (Ali 2027-01-01).
run: python tools/test_out_name.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import out_name as O

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

check("media extension dropped, Turkish letters kept", O.stem("Kış Uykusu (2014).mkv") == "Kış Uykusu (2014)")
check("Persian letters and ZWNJ kept", O.stem("می‌خواهم زنده بمانم.mp4") == "می‌خواهم زنده بمانم")
check("dots inside the name kept", O.stem("Ayla.2017.1080p.WEB-DL.mp4") == "Ayla.2017.1080p.WEB-DL")
check("illegal characters replaced only", O.stem('a:b?c*d"e|f<g>h;i.mkv') == "a_b_c_d_e_f_g_h_i")
check("a path keeps only the file name", O.stem("C:\\films\\Babam ve Oğlum.avi") == "Babam ve Oğlum")
check("non-media extension kept", O.stem("Dizi.Bolum.5") == "Dizi.Bolum.5")
check("empty / placeholder names -> no name", O.stem("") == "" and O.stem("src") == "" and O.stem(" ... ") == "")
check("very long names cut to 150 bytes", len(O.stem("ş" * 300 + ".mp4").encode()) <= 150)
check("URL: percent-decoded last part with a media extension",
      O.from_url("https://x.ir/dl/Kelebekler%20(2018).mkv?token=1") == "Kelebekler (2018)")
check("URL: no media extension -> no name", O.from_url("https://x.ir/download.php?id=5") == "")
d = tempfile.mkdtemp()
nf, tf = os.path.join(d, "src.name"), os.path.join(d, "title.txt")
check("nothing known -> '' (old names film-fa.mp4 / subtitles.fa.srt)",
      O.pick("https://x.ir/watch?v=1", "", nf, tf) == "")
open(tf, "w").write("Yt Title\n")
check("yt-dlp title is the last resort", O.pick("https://x.ir/watch", "", nf, tf) == "Yt Title")
check("Bale file_name beats the URL and the title", O.pick("https://x.ir/a.mp4", "Bale Film.mp4", nf, tf) == "Bale Film")
check("URL name beats the title", O.pick("https://x.ir/Url%20Film.mp4", "", nf, tf) == "Url Film")
open(nf, "w", encoding="utf-8").write("Telegram Filmi.mkv")
check("in/src.name (Telegram file / Content-Disposition) comes first",
      O.pick("https://x.ir/a.mp4", "Bale Film.mp4", nf, tf) == "Telegram Filmi")
print("FAILED" if fails else "all ok", fails)
sys.exit(1 if fails else 0)
