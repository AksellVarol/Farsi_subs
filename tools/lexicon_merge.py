"""Row-level merge of the AI lexicon files (lexicon/llm/<lang>.tsv and .skip), so two copies never overwrite each other.
A .tsv row is keyed by (kind, key_of(source)); for one key the Persian (and the extra field) of the later version wins
when non-empty.
A .skip line is keyed by itself. The merge is a union: it never has fewer rows than any input.
usage:
  lexicon_merge.py --history [--since REV]   rebuild every lexicon/llm file as the union of all its committed versions
                                              (oldest first) and the working copy, written to the working tree
  as a module: merge_texts([older_text, ..., newest_text], path) -> merged text"""
import os, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import lexicon as X

HEADER = "# AI-filled Persian (lexicon-fill.yml, source = llm). kind<TAB>source<TAB>Persian<TAB>extra"

def _lang(path):
    return os.path.basename(path).split(".")[0]

def merge_texts(texts, path):
    """texts: versions of one file, oldest first. Returns the union, rows in first-seen order."""
    if path.endswith((".skip", ".retried", ".revoke", ".rechecked")):
        seen, out = set(), []
        for t in texts:
            for line in (t or "").splitlines():
                line = line.rstrip("\n")
                if line.strip() and line not in seen:
                    seen.add(line); out.append(line)
        return "".join(l + "\n" for l in out)
    lang = _lang(path)
    order, val = [], {}
    for t in texts:
        for line in (t or "").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split("\t")
            if len(p) < 2 or not p[1].strip():
                continue
            k = (p[0].strip(), X.key_of(p[1], lang))
            fa = p[2].strip() if len(p) > 2 else ""
            ex = p[3].strip() if len(p) > 3 else ""
            if k not in val:
                order.append(k); val[k] = [p[0].strip(), p[1].strip(), fa, ex]
            else:                          # field by field, the later non-empty value wins (a gender is not lost)
                if fa: val[k][1], val[k][2] = p[1].strip(), fa
                if ex: val[k][3] = ex
    return HEADER + "\n" + "".join("\t".join(val[k]) + "\n" for k in order)

def filled_cats(text, path):
    """(cat, key) of a merged .tsv, in the .skip categories (word / name / slang / phrase for every phrase kind)."""
    lang = _lang(path); out = set()
    for l in (text or "").splitlines():
        p = l.split("\t")
        if l.startswith("#") or len(p) < 3 or not p[1].strip() or not p[2].strip():
            continue
        k = p[0].strip()
        out.add((k if k in ("word", "name", "slang") else "phrase", X.key_of(p[1], lang)))
    return out

def drop_filled(skip_text, filled):
    """A .skip line whose row has Persian in the .tsv now was filled later (--retry-skips): it moved, not lost."""
    return "".join(l + "\n" for l in (skip_text or "").splitlines()
                   if l.strip() and tuple(l.split("\t")[:2]) not in filled)

def count(text, path):
    return sum(1 for l in (text or "").splitlines() if l.strip() and not l.startswith("#"))

def keys(text, path):
    if path.endswith((".skip", ".retried", ".revoke", ".rechecked")):
        return {l for l in (text or "").splitlines() if l.strip()}
    return {(l.split("\t")[0].strip(), X.key_of(l.split("\t")[1], _lang(path)))
            for l in (text or "").splitlines() if l.strip() and not l.startswith("#") and "\t" in l}

def git(*a, cwd=None):
    return subprocess.run(["git", *a], capture_output=True, text=True, cwd=cwd).stdout

if __name__ == "__main__":
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    if "--history" not in sys.argv:
        sys.exit(__doc__)
    files = sorted(set(git("log", "--name-only", "--format=", "--", "lexicon/llm", cwd=root).split()))
    for f in files:
        revs = git("log", "--reverse", "--format=%H", "--", f, cwd=root).split()
        texts = [subprocess.run(["git", "show", f"{r}:{f}"], capture_output=True, text=True, cwd=root).stdout for r in revs]
        p = os.path.join(root, f)
        if os.path.exists(p):
            texts.append(open(p, encoding="utf-8").read())
        merged = merge_texts(texts, f)
        moved = set()
        if f.endswith(".skip"):           # rows filled since (in the .tsv) are not put back into .skip
            t = os.path.join(root, f[:-5] + ".tsv")
            moved = filled_cats(open(t, encoding="utf-8").read() if os.path.exists(t) else "", t) | X.reviewed_resolved(_lang(f))
            merged = drop_filled(merged, moved)
        cur = texts[-1] if texts else ""
        mk = keys(merged, f)
        assert all({k for k in keys(t, f) if tuple(k.split("\t")[:2]) not in moved} <= mk for t in texts), f
        open(p, "w", encoding="utf-8").write(merged)
        print(f"{f}: {count(cur, f)} lines ({len(keys(cur, f))} keys) -> {count(merged, f)} (max ever {max(len(keys(t, f)) for t in texts)} keys, {len(revs)} versions)")
