"""Send the finished link(s) for the chosen server. usage: link_reply.py chat msg links.txt"""
import json, os, sys, urllib.request, urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
chat, msg, path = sys.argv[1:4]
links = [l.strip() for l in open(path) if l.strip()]
server = os.environ.get("LINK_SRV") or os.environ.get("SERVER") or "3"
fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
hours = {"1": 12, "2": 72, "3": 12, "4": 360}.get(server, 12)
now = datetime.now(ZoneInfo("Asia/Tehran")); exp = now + timedelta(hours=hours)
if exp.date() == now.date(): day = "امروز"
elif (exp.date() - now.date()).days == 1: day = "فردا"
else: day = exp.strftime("%Y-%m-%d").translate(fa)
valid = {"2": "۳ روز", "4": "۱۵ روز"}.get(server, "۱۲ ساعت")
footer = f"\n\n⏳ اعتبار: {valid}\n🕒 انقضا: {day} ساعت {exp.strftime('%H:%M').translate(fa)} (به وقت ایران)"
tag = {"5": "اولویت آخر اول", "6": "اولویت آخر دوم", "7": "سرور داخلی", "8": "سرور ۵"}.get(server, f"سرور {server.translate(fa)}")
# online play: only where the server really streams inline (Pixeldrain without ?download, S3 inline presign)
play = [l.strip() for l in open("play.txt")] if os.path.exists("play.txt") else []
play = [l for l in play if l.startswith("http")]
title = "🎵 فایل صوتی آماده‌ست" if os.environ.get("MODE") == "audio" else "✅ لینک دانلود آماده‌ست"
if server == "4": footer = "\n\nℹ️ این سرور حدود ۱ دقیقه صبر می‌خواد و سرعتش کمتره." + footer
if len(links) == 1:
    text = f"{title} ({tag}).\n\n⬇️ دانلود:\n" + links[0]
    kb = [[{"text": f"⬇️ دانلود از {tag}", "url": links[0]}]]
    if play:
        text += "\n\n▶️ پخش آنلاین:\n" + play[0]
        kb.append([{"text": "▶️ پخش آنلاین", "url": play[0]}])
    text += footer
else:
    text = (f"✅ لینک‌ها آماده‌ست ({tag}، {str(len(links)).translate(fa)} تیکه).\n"
            "همه تیکه‌ها رو دانلود کن و تیکه اول (.7z.001) رو با 7-Zip یا ZArchiver باز کن." + footer)
    kb = [[{"text": f"⬇️ تیکه {str(i).translate(fa)}", "url": l}] for i, l in enumerate(links, 1)]
data = urllib.parse.urlencode({"chat_id": chat, "reply_to_message_id": msg, "text": text,
    "reply_markup": json.dumps({"inline_keyboard": kb}), "disable_web_page_preview": "true"}).encode()
urllib.request.urlopen(f"https://api.telegram.org/bot{os.environ['TG_BOT_TOKEN']}/sendMessage", data=data, timeout=30)
