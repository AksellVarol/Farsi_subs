"""Telegram helper for the hardsub workflow (MTProto via Pyrogram, so files up to 2 GB work).
usage:
  tg.py download <chat_id> <message_id> <out_path>
  tg.py upload   <chat_id> <reply_to> <file> <caption>
  tg.py send     <chat_id> <reply_to> <text>
"""
import os, sys, asyncio, time
from pyrogram import Client

# Without your own api_id/api_hash, fall back to Telegram Desktop's public app credentials.
API_ID = os.environ.get("TG_API_ID") or "2040"
API_HASH = os.environ.get("TG_API_HASH") or "b18441a1ff607e10a989891a5462e627"

def client():
    return Client("bot", api_id=int(API_ID), api_hash=API_HASH,
                  bot_token=os.environ["TG_BOT_TOKEN"], in_memory=True)

last = [0]
def progress(cur, tot):
    if time.time() - last[0] > 30:
        last[0] = time.time(); print(f"  {cur/1e6:.0f}/{tot/1e6:.0f} MB", flush=True)

async def main():
    cmd, chat = sys.argv[1], int(sys.argv[2])
    async with client() as app:
        if cmd == "download":
            msg = await app.get_messages(chat, int(sys.argv[3]))
            path = await app.download_media(msg, file_name=os.path.abspath(sys.argv[4]) + ("/" if sys.argv[4].endswith("/") else ""), progress=progress)
            print("saved", path)
            try:   # the original file name, for the delivered files' names (scripts/out_name.py)
                m = msg.document or msg.video or msg.audio or msg.animation
                if m and getattr(m, "file_name", None) and not sys.argv[4].endswith("/"):
                    open(os.path.abspath(sys.argv[4]) + ".name", "w", encoding="utf-8").write(m.file_name)
            except Exception as e:
                print("no file name:", e)
        elif cmd == "upload":
            await app.send_document(chat, sys.argv[4], caption=sys.argv[5],
                                    reply_to_message_id=int(sys.argv[3]) or None, progress=progress)
        elif cmd == "send":
            await app.send_message(chat, sys.argv[4], reply_to_message_id=int(sys.argv[3]) or None)

asyncio.run(main())
