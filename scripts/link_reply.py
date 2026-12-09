"""Send the finished tmp0 link(s) with download buttons. usage: link_reply.py chat msg links.txt"""
import json, os, sys, urllib.request, urllib.parse
chat, msg, path = sys.argv[1:4]
links = [l.strip() for l in open(path) if l.strip()]
if len(links) == 1:
    text = "✅ لینک دانلود آماده‌ست.\n⏳ تا ۱۲ ساعت اعتبار داره.\n\n" + links[0]
    kb = [[{"text": "⬇️ دانلود", "url": links[0]}]]
else:
    text = (f"✅ لینک‌ها آماده‌ست ({len(links)} تیکه، ۱۲ ساعت اعتبار).\n"
            "همه تیکه‌ها رو دانلود کن و تیکه اول (.7z.001) رو با 7-Zip یا ZArchiver باز کن.")
    kb = [[{"text": f"⬇️ تیکه {i}", "url": l}] for i, l in enumerate(links, 1)]
data = urllib.parse.urlencode({"chat_id": chat, "reply_to_message_id": msg, "text": text,
    "reply_markup": json.dumps({"inline_keyboard": kb}), "disable_web_page_preview": "true"}).encode()
urllib.request.urlopen(f"https://api.telegram.org/bot{os.environ['TG_BOT_TOKEN']}/sendMessage", data=data, timeout=30)
