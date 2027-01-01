"""Film vocabulary queue: the word forms spoken in Ali's films, ranked, for the next lexicon AI fill (film words first).
Reads the per-film word counts on the film-backups index branch (counts/<lang>/<film id>.tsv, written by
scripts/film_backup.py from the source-language transcript), adds them up per language and keeps a form only when
  - the language's spelling dictionary knows it (Lexicon.in_dictionary) -> kind word, or it is a known name -> kind name
    (everything else is mostly speech-recognition noise),
  - the lexicon does not have it yet (tools/lexicon_fill.done_keys, or a direct Wiktionary/curated/reviewed/AI Persian).
Ranked by the number of films it occurs in, then by total count (words used in every film first).
Writes lexicon/film_queue/<lang>.tsv: word<TAB>count<TAB>films<TAB>kind (word counts only, no sentences).
Nothing is sent to the AI here: the lexicon fill chain stays as it is (paused).
usage: film_vocab.py [--index .film-index] [--out lexicon/film_queue] [--langs tr,en,es] [--min-count 1]"""
import argparse, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, HERE)
import lexicon as X

HAVE_SRC = ("wikt", "curated", "reviewed", "llm")

def read_counts(index_dir, lang):
    """{film id: {form: count}} from counts/<lang>/*.tsv (films marked gone keep their counts)."""
    d = os.path.join(index_dir, "counts", lang)
    out = {}
    if not os.path.isdir(d):
        return out
    for n in sorted(os.listdir(d)):
        if n.endswith(".tsv"):
            c = {}
            for line in open(os.path.join(d, n), encoding="utf-8"):
                p = line.rstrip("\n").split("\t")
                if len(p) == 2 and p[1].isdigit():
                    c[p[0]] = c.get(p[0], 0) + int(p[1])
            out[n[:-4]] = c
    return out

def queue(films, lx, done, min_count=1):
    """films: {id: {form: count}} -> [(form, count, n_films, kind)] ranked; lx needs in_dictionary, is_name, persian,
    name_fa; done: set of (cat, key) as lexicon_fill.done_keys returns."""
    tot, nf = {}, {}
    for c in films.values():
        for k, n in c.items():
            tot[k] = tot.get(k, 0) + n; nf[k] = nf.get(k, 0) + 1
    out = []
    for k, n in tot.items():
        if n < min_count or len(k) < 2 or any(ch.isdigit() for ch in k):
            continue
        if lx.in_dictionary(k):
            kind = "word"
            if ("word", k) in done:
                continue
            p = lx.persian(k)
            if p and p[1] in HAVE_SRC:
                continue
        elif lx.is_name(k):
            kind = "name"
            if ("name", k) in done or lx.name_fa(k):
                continue
        else:
            continue
        out.append((k, n, nf[k], kind))
    out.sort(key=lambda x: (-x[2], -x[1], x[0]))
    return out

def write_queue(rows, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("word\tcount\tfilms\tkind\n")
        for k, n, m, kind in rows:
            f.write(f"{k}\t{n}\t{m}\t{kind}\n")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=".film-index")
    ap.add_argument("--out", default=os.path.join(X.ROOT, "film_queue"))
    ap.add_argument("--langs", default=",".join(X.LANGS))
    ap.add_argument("--min-count", type=int, default=1)
    a = ap.parse_args()
    import lexicon_fill as F
    for lang in a.langs.split(","):
        films = read_counts(a.index, lang)
        if not films or not X.available(lang):
            print(f"{lang}: no films"); continue
        rows = queue(films, X.Lexicon(lang), F.done_keys(lang), a.min_count)
        write_queue(rows, os.path.join(a.out, f"{lang}.tsv"))
        print(f"{lang}: {len(films)} films, {sum(len(c) for c in films.values())} forms -> {len(rows)} queued "
              f"({sum(1 for r in rows if r[3] == 'name')} names); top: {[r[0] for r in rows[:15]]}", flush=True)

if __name__ == "__main__":
    main()
