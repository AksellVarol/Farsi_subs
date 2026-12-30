"""Minimal Hunspell expander (FLAG UTF-8/char, SFX/PFX with cross product and suffix continuation classes).
usage: unmunch.py x.aff x.dic > words.txt"""
import re, sys
aff, dic = sys.argv[1], sys.argv[2]
rules = {}  # flag -> (kind, cross, [(strip, add, add_flags, cond_re)])
cur = None
for line in open(aff, encoding="utf-8", errors="ignore"):
    p = line.split()
    if len(p) >= 4 and p[0] in ("SFX", "PFX"):
        if len(p) == 4 and p[3].isdigit():
            rules[p[1]] = (p[0], p[2] == "Y", []); continue
        if p[1] not in rules: continue
        strip = "" if p[2] == "0" else p[2]
        add = p[3]; fl = ""
        if "/" in add: add, fl = add.split("/", 1)
        if add == "0": add = ""
        cond = p[4] if len(p) > 4 else "."
        rx = re.compile((cond + "$") if p[0] == "SFX" else ("^" + cond))
        rules[p[1]][2].append((strip, add, fl, rx))
def flags(s):
    return list(s)
def sfx(word, fl, depth=0):
    out = []
    for f in fl:
        r = rules.get(f)
        if not r or r[0] != "SFX": continue
        for strip, add, cfl, rx in r[2]:
            if rx.search(word) and (not strip or word.endswith(strip)):
                w = (word[:-len(strip)] if strip else word) + add
                out.append((w, r[1]))
                if cfl and depth < 1:
                    out += [(x, c and r[1]) for x, c in sfx(w, flags(cfl), depth + 1)]
    return out
def pfx(word, fl):
    out = []
    for f in fl:
        r = rules.get(f)
        if not r or r[0] != "PFX": continue
        for strip, add, cfl, rx in r[2]:
            if rx.search(word) and (not strip or word.startswith(strip)):
                out.append((add + word[len(strip):], r[1]))
    return out
seen = set()
it = iter(open(dic, encoding="utf-8", errors="ignore")); next(it)
for line in it:
    line = line.strip().split("\t")[0].split(" ")[0]
    if not line: continue
    w, fl = (line.split("/", 1) + [""])[:2]
    fl = flags(fl)
    forms = {w}
    ss = sfx(w, fl)
    forms |= {x for x, _ in ss}
    for x, cross in pfx(w, fl):
        forms.add(x)
        if cross:
            forms |= {y for y, c in sfx(x, fl) if c}
    for f in forms:
        if f and f not in seen:
            seen.add(f); print(f)
