"""Small Telegram Bot API helpers shared by the pollers (stdlib only)."""
import json, os, uuid, urllib.request, urllib.parse

def _token(token=None):
    return token or os.environ.get("TG_BOT_TOKEN") or os.environ["LINK_BOT_TOKEN"]

def call(method, token=None, **params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{_token(token)}/{method}", data=data, timeout=70) as r:
        return json.loads(r.read())

def send_document(chat, filename, content, caption="", reply_to=None, token=None):
    """content: bytes or str. Returns the sent message (dict)."""
    if isinstance(content, str):
        content = content.encode("utf-8")
    b = "----fs" + uuid.uuid4().hex
    parts = []
    fields = {"chat_id": str(chat), "caption": caption[:1024]}
    if reply_to:
        fields["reply_to_message_id"] = str(reply_to)
        fields["allow_sending_without_reply"] = "true"
    for k, v in fields.items():
        parts.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    fn = urllib.parse.quote(filename)
    parts.append((f"--{b}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{fn}\"; "
                  f"filename*=UTF-8''{fn}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + content + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{_token(token)}/sendDocument", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["result"]

def download(file_id, token=None, limit=20_000_000):
    """Files up to 20 MB (Bot API limit), e.g. an SRT the bot sent."""
    fp = call("getFile", token, file_id=file_id)["result"]["file_path"]
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{_token(token)}/{fp}", timeout=120) as r:
        return r.read(limit)
