"""Decides what the lexicon fill does next and publishes lexicon/chain_status.json (lexicon-fill.yml, lexicon-chain-watch.yml).
Ali 2026-12-31: every run starts the next one by itself; the chain stops only when the uncertain rows are done or every
model is out of quota, and then resumes on its own (lexicon-chain-watch.yml, hourly) once the quota is back.

Order: normal fill (rows with no Persian yet) -> retry of the .skip rows (passes, see lexicon_fill.retry_plan) -> done.
  - normal rows count as done when a normal run made no progress on them (normal_stuck, kept in the status file)
  - the retry is done when a full pass over every .skip row filled nothing (or lexicon_fill.MAX_PASSES passes ran)
  - quota_exhausted: in the run that just ended every language with work lost all its models (402 / quota / bad key, or no
    usable second model so nothing could be asked); the watch resumes it after COOLDOWN.
usage:
  lexicon_chain.py after --mode normal|retry --before N --fill success|failure|skipped [--result fill_result.json] [--run-id ID]
  lexicon_chain.py watch
  lexicon_chain.py stopped   (a run was cancelled by hand: state stopped, the watch starts nothing until a manual dispatch)
  both write chain_status.json (cwd) and print next=normal|retry|none and publish=1|0 for $GITHUB_OUTPUT;
  lexicon_chain.py prefer    (gate of a retry run: prints run=normal when rows with no Persian are still open, so the
                              retry run skips its fill and its next job starts the normal run; else run=retry)
  lexicon_chain.py publish   (puts chain_status.json on main as lexicon/chain_status.json via gh api, retried)"""
import argparse, base64, json, os, subprocess, sys, time

STATUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lexicon", "chain_status.json")
COOLDOWN = 2 * 3600          # seconds before the watch tries again after every model ran out of quota
LANGS = ("tr", "en", "es")


def decide(normal_left, normal_stuck, retry_pending, exhausted):
    """-> (next run: normal | retry | none, state: running | done | quota_exhausted)."""
    if exhausted:
        return "none", "quota_exhausted"
    if normal_left > 0 and (normal_stuck is None or normal_left > normal_stuck):
        return "normal", "running"
    if retry_pending > 0:
        return "retry", "running"
    return "none", "done"


def normal_first(normal_left, prev_stuck):
    """Ali 2027-01-01: new normal rows (e.g. the 25k -> 40k raise) are filled before any retry: the retry burns tokens on a
    three-model jury. Normal wins whenever it has rows above the stuck count (new rows always lift it above)."""
    return decide(normal_left, prev_stuck, 1, False)[0] == "normal"


def run_exhausted(result):
    """Every language that had rows to ask ended the run with no model left (or could not ask a single batch)."""
    work = [v for v in (result or {}).get("langs", {}).values() if v.get("todo", 0) > 0]
    return bool(work) and all(v.get("all_gone") or v.get("asked", 0) == 0 for v in work)


def new_stuck(mode, fill, result, before, normal_left, prev_stuck):
    """The normal-row count the normal fill cannot get below (None while it still makes progress)."""
    if normal_left == 0:
        return None
    if mode == "normal" and fill != "skipped" and result is not None and not run_exhausted(result) and normal_left >= before:
        return normal_left
    if prev_stuck is not None and normal_left > prev_stuck:
        return None          # new rows came in: the normal fill has work again
    return prev_stuck


def after(mode, before, fill, result, prev, normal_left, retry_pending, now):
    """The decision at the end of a fill run. -> (next, state, normal_stuck, exhausted)."""
    exhausted = result is not None and run_exhausted(result)
    stuck = new_stuck(mode, fill, result, before, normal_left, prev.get("normal_stuck"))
    nxt, state = decide(normal_left, stuck, retry_pending, exhausted)
    if fill == "skipped" and nxt == mode:
        nxt = "none"         # this mode had nothing at the start yet has now: a race; the watch looks again within the hour
    elif fill != "skipped" and result is None and nxt != "none":
        nxt = "none"         # the fill crashed / timed out before its summary: no instant loop, the watch restarts it hourly
    return nxt, state, stuck, exhausted


def watch(prev, normal_left, retry_pending, now):
    """The hourly safety net (only called when no fill run is queued or running). -> (next, state)."""
    if prev.get("state") == "stopped":
        return "none", "stopped"           # a run was cancelled by hand: only a manual dispatch starts it again
    if prev.get("state") == "quota_exhausted" and now - prev.get("ts", 0) < COOLDOWN:
        return "none", "quota_exhausted"
    return decide(normal_left, prev.get("normal_stuck"), retry_pending, False)


def counts(words=None):
    import lexicon_fill as F
    words = words or F.WORDS
    empty = {l: sum(len(v) for v in F.targets(l, words).values()) for l in LANGS}
    P, pending, roll = F.retry_plan(list(LANGS))
    skip = {l: F.skip_left(l) for l in LANGS}
    return empty, skip, pending, P, F.pass_filled(P) if not roll else 0, F.MAX_PASSES


def load_prev():
    try:
        return json.load(open(STATUS, encoding="utf-8"))
    except Exception:
        return {}


def status(state, nxt, empty, skip, pending, P, pfilled, maxp, stuck, run_id, mode, exhausted, now):
    return {"state": state, "next": nxt, "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "ts": int(now),
            "last_run": run_id, "last_mode": mode, "exhausted": exhausted,
            "empty": empty, "skip": skip, "retry_pending": pending, "pass": P, "pass_filled": pfilled, "max_passes": maxp,
            "normal_stuck": stuck}


def publish(path="chain_status.json", repo=None):
    repo = repo or os.environ.get("GITHUB_REPOSITORY", "AksellVarol/Farsi_subs")
    body = open(path, "rb").read(); st = json.loads(body)
    api = f"repos/{repo}/contents/lexicon/chain_status.json"
    for attempt in range(4):
        sha = subprocess.run(["gh", "api", f"{api}?ref=main", "--jq", ".sha"], capture_output=True, text=True).stdout.strip()
        args = ["gh", "api", "-X", "PUT", api, "-f", f"message=lexicon chain: {st['state']} (next {st['next']})",
                "-f", "content=" + base64.b64encode(body).decode(), "-f", "branch=main"] + (["-f", f"sha={sha}"] if sha else [])
        if subprocess.run(args, capture_output=True, text=True).returncode == 0:
            print("status published:", st["state"], st["next"]); return True
        time.sleep(5 * (attempt + 1))
    print("status publish failed"); return False


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["after", "watch", "stopped", "publish", "prefer"])
    ap.add_argument("--mode", default="normal"); ap.add_argument("--before", type=int, default=0)
    ap.add_argument("--fill", default="success"); ap.add_argument("--result", default="")
    ap.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "local"))
    a = ap.parse_args()
    if a.cmd == "publish":
        sys.exit(0 if publish() else 1)
    now = time.time(); prev = load_prev()
    if a.cmd == "prefer":
        import lexicon_fill as F
        left = sum(sum(len(v) for v in F.targets(l, F.WORDS).values()) for l in LANGS)
        run = "normal" if normal_first(left, prev.get("normal_stuck")) else "retry"
        print(f"normal rows left: {left}, normal_stuck: {prev.get('normal_stuck')}\nrun={run}")
        if os.environ.get("GITHUB_OUTPUT"):
            open(os.environ["GITHUB_OUTPUT"], "a").write(f"run={run}\n")
        sys.exit(0)
    empty, skip, pending, P, pfilled, maxp = counts()
    normal_left, retry_pending = sum(empty.values()), sum(pending.values())
    if a.cmd == "after":
        result = None
        if a.result and os.path.exists(a.result) and os.path.getsize(a.result):
            result = json.load(open(a.result))
        nxt, state, stuck, exhausted = after(a.mode, a.before, a.fill, result, prev, normal_left, retry_pending, now)
        mode, run_id, pub = a.mode, a.run_id, True
    elif a.cmd == "stopped":
        nxt, state, pub = "none", "stopped", True
        stuck, exhausted, mode, run_id = prev.get("normal_stuck"), False, a.mode, a.run_id
    else:
        nxt, state = watch(prev, normal_left, retry_pending, now)
        stuck, exhausted = prev.get("normal_stuck"), prev.get("exhausted", False)
        mode, run_id = prev.get("last_mode"), prev.get("last_run")
        pub = (state, nxt, empty, skip) != (prev.get("state"), prev.get("next"), prev.get("empty"), prev.get("skip"))
        if state == "quota_exhausted" and nxt == "none":
            pub = False                    # still waiting out the quota: keep the time it ran out
    st = status(state, nxt, empty, skip, pending, P, pfilled, maxp, stuck, run_id, mode, exhausted, now)
    if a.cmd == "watch" and not pub:
        st = prev or st
    json.dump(st, open("chain_status.json", "w"), indent=1)
    print(json.dumps(st))
    print(f"next={nxt}\nstate={state}\npublish={1 if pub else 0}")
    if os.environ.get("GITHUB_OUTPUT"):
        open(os.environ["GITHUB_OUTPUT"], "a").write(f"next={nxt}\nstate={state}\npublish={1 if pub else 0}\n")
