"""Edit state of a Persian subtitle (cues with source text, locks, story context, undo history), kept between bot
commands. Stored encrypted on the repo branch 'subs-state' (the repo is public), key derived from the bot token.
usage: sub_state.py save <pid> <state.json> | load <pid> <out.json>"""
import base64, hashlib, hmac, json, lzma, os, sys, urllib.request, urllib.error

BRANCH = "subs-state"

def _key():
    tok = (os.environ.get("STATE_KEY") or os.environ.get("TG_BOT_TOKEN") or "").encode()
    if not tok:
        raise RuntimeError("no key for the state store")
    return hashlib.sha256(b"farsi-subs-state:" + tok).digest()

def _stream(key, nonce, n):
    out, c = bytearray(), 0
    while len(out) < n:
        out += hashlib.sha256(key + nonce + c.to_bytes(8, "big")).digest(); c += 1
    return bytes(out[:n])

def seal(obj):
    key = _key(); nonce = os.urandom(16)
    plain = lzma.compress(json.dumps(obj, ensure_ascii=False).encode())
    ct = bytes(a ^ b for a, b in zip(plain, _stream(key, nonce, len(plain))))
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
    return b"FS1" + nonce + tag + ct

def unseal(blob):
    if blob[:3] != b"FS1":
        raise ValueError("not a state file")
    key = _key(); nonce, tag, ct = blob[3:19], blob[19:35], blob[35:]
    if not hmac.compare_digest(tag, hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]):
        raise ValueError("state file does not match the key")
    return json.loads(lzma.decompress(bytes(a ^ b for a, b in zip(ct, _stream(key, nonce, len(ct))))))

def _gh(path, method="GET", body=None, accept="application/vnd.github+json"):
    repo = os.environ["GITHUB_REPOSITORY"]; tok = os.environ.get("GH_TOKEN") or os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {tok}", "Accept": accept, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()

def _ensure_branch():
    try:
        _gh(f"git/ref/heads/{BRANCH}"); return
    except urllib.error.HTTPError as e:
        if e.code != 404: raise
    blob = json.loads(_gh("git/blobs", "POST", {"content": "Encrypted edit state of the Filmsubs bot. Do not edit.\n", "encoding": "utf-8"}))["sha"]
    tree = json.loads(_gh("git/trees", "POST", {"tree": [{"path": "README.md", "mode": "100644", "type": "blob", "sha": blob}]}))["sha"]
    commit = json.loads(_gh("git/commits", "POST", {"message": "state store", "tree": tree, "parents": []}))["sha"]
    _gh("git/refs", "POST", {"ref": f"refs/heads/{BRANCH}", "sha": commit})

def _safe(pid):
    return "".join(c for c in str(pid) if c.isalnum() or c in "-_")[:80]

def load(pid):
    try:
        raw = _gh(f"contents/s/{_safe(pid)}.bin?ref={BRANCH}", accept="application/vnd.github.raw")
    except urllib.error.HTTPError as e:
        if e.code == 404: return None
        raise
    return unseal(base64.b64decode(raw.strip()))   # the file holds ASCII base64 (no raw binary on the wire)

def save(pid, obj):
    path = f"contents/s/{_safe(pid)}.bin"
    data = base64.b64encode(base64.b64encode(seal(obj))).decode()
    for attempt in range(4):
        sha = None
        try:
            sha = json.loads(_gh(f"{path}?ref={BRANCH}"))["sha"]
        except urllib.error.HTTPError as e:
            if e.code != 404: raise
        body = {"message": f"state {_safe(pid)}", "content": data, "branch": BRANCH}
        if sha: body["sha"] = sha
        try:
            _gh(path, "PUT", body); return True
        except urllib.error.HTTPError as e:
            if e.code in (404, 422) and attempt == 0:
                _ensure_branch(); continue
            if e.code == 409: continue
            raise
    return False

if __name__ == "__main__":
    cmd, pid, path = sys.argv[1:4]
    if cmd == "save":
        save(pid, json.load(open(path, encoding="utf-8"))); print("state saved", pid)
    else:
        s = load(pid)
        if s is None: sys.exit("no state")
        json.dump(s, open(path, "w", encoding="utf-8"), ensure_ascii=False); print("state loaded", pid)
