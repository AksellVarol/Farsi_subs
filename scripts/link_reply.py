"""Send the finished link(s) with download buttons. usage: link_reply.py chat msg links.txt"""
import json, os, sys, urllib.request, urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
chat, msg, path = sys.argv[1:4]
def read(p):
    return [l.strip() for l in open(p) if l.strip()] if os.path.exists(p) else []
links = read(path)            # filebin (always)
s1, es, s3 = read("links_s1.txt"), read("links_es.txt"), read("links_s3.txt")
now = datetime.now(ZoneInfo("Asia/Tehran")); exp = now + timedelta(hours=12)
fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
day = "امروز" if exp.date() == now.date() else "فردا"
footer = f"\n\n⏳ اعتبار: ۱۲ ساعت\n🕒 انقضا: {day} ساعت {exp.strftime('%H:%M').translate(fa)} (به وقت ایران)"
if len(links) == 1:
    servers = []
    if s1: servers.append((" (تا ۲۵۶ مگ)", s1[0]))
    if es: servers.append((" (تا ۱ گیگ)", es[0]))
    servers.append((" (بدون محدودیت)", links[0]))
    if len(s3) == 1: servers.append((" (بدون محدودیت، کندتر)", s3[0]))
    lines, btns = [], []
    for i, (tag, url) in enumerate(servers, 1):
        n = str(i).translate(fa)
        lines.append(f"🔹 سرور {n}{tag}:\n{url}")
        btns.append({"text": f"⬇️ سرور {n}{tag}", "url": url})
    head = "✅ لینک دانلود آماده‌ست" + (f" ({str(len(servers)).translate(fa)} سرور)." if len(servers) > 1 else ".")
    text = head + "\n\n" + "\n\n".join(lines) + footer
    kb = [[b] for b in btns]
else:
    text = (f"✅ لینک‌ها آماده‌ست ({len(links)} تیکه).\n"
            "همه تیکه‌ها رو دانلود کن و تیکه اول (.7z.001) رو با 7-Zip یا ZArchiver باز کن." + footer)
    kb = [[{"text": f"⬇️ تیکه {i} (بدون محدودیت)", "url": l}] for i, l in enumerate(links, 1)]
    if len(s3) == len(links):
        kb += [[{"text": f"⬇️ سرور ۲ - تیکه {i} (کندتر)", "url": l}] for i, l in enumerate(s3, 1)]
data = urllib.parse.urlencode({"chat_id": chat, "reply_to_message_id": msg, "text": text,
    "reply_markup": json.dumps({"inline_keyboard": kb}), "disable_web_page_preview": "true"}).encode()
urllib.request.urlopen(f"https://api.telegram.org/bot{os.environ['TG_BOT_TOKEN']}/sendMessage", data=data, timeout=30)
