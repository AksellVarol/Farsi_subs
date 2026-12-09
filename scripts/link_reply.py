"""Send the finished tmp0 link(s) with download buttons. usage: link_reply.py chat msg links.txt"""
import json, os, sys, urllib.request, urllib.parse
chat, msg, path = sys.argv[1:4]
links = [l.strip() for l in open(path) if l.strip()]
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
now = datetime.now(ZoneInfo("Asia/Tehran")); exp = now + timedelta(hours=12)
fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
day = "امروز" if exp.date() == now.date() else "فردا"
footer = f"\n\n⏳ اعتبار: ۱۲ ساعت\n🕒 انقضا: {day} ساعت {exp.strftime('%H:%M').translate(fa)} (به وقت ایران)"
s1 = [l.strip() for l in open("links_s1.txt") if l.strip()] if os.path.exists("links_s1.txt") else []
if len(links) == 1 and s1:
    text = "✅ لینک دانلود آماده‌ست (۲ سرور).\n\n🔹 سرور ۱:\n" + s1[0] + "\n\n🔹 سرور ۲:\n" + links[0] + footer
    kb = [[{"text": "⬇️ سرور ۱", "url": s1[0]}, {"text": "⬇️ سرور ۲", "url": links[0]}]]
elif len(links) == 1:
    text = "✅ لینک دانلود آماده‌ست.\n\n" + links[0] + footer
    kb = [[{"text": "⬇️ دانلود", "url": links[0]}]]
else:
    text = (f"✅ لینک‌ها آماده‌ست ({len(links)} تیکه).\n"
            "همه تیکه‌ها رو دانلود کن و تیکه اول (.7z.001) رو با 7-Zip یا ZArchiver باز کن." + footer)
    kb = [[{"text": f"⬇️ تیکه {i}", "url": l}] for i, l in enumerate(links, 1)]
s3 = [l.strip() for l in open("links_s3.txt") if l.strip()] if os.path.exists("links_s3.txt") else []
if len(s3) == len(links):
    if len(links) == 1:
        kb.append([{"text": "⬇️ سرور ۳ (کندتر)", "url": s3[0]}])
    else:
        kb += [[{"text": f"⬇️ سرور ۳ - تیکه {i}", "url": l}] for i, l in enumerate(s3, 1)]
data = urllib.parse.urlencode({"chat_id": chat, "reply_to_message_id": msg, "text": text,
    "reply_markup": json.dumps({"inline_keyboard": kb}), "disable_web_page_preview": "true"}).encode()
urllib.request.urlopen(f"https://api.telegram.org/bot{os.environ['TG_BOT_TOKEN']}/sendMessage", data=data, timeout=30)
