#!/usr/bin/env python3
# Retrieval benchmark: does each ranking find the memory a question is about?
# Measures retrieval only, never answer quality (Charles: finding a memory is not
# interpreting it). Read-only on the memory dir; prompt recall gets a throwaway cache.
#
# Query file: JSON lines, one per question:
#   {"id": "h01", "set": "heldout", "query": "...", "relevant": ["stem", ...],
#    "stale": ["stem", ...], "note": "..."}
# relevant = [] marks a question memory cannot answer: a correct system finds nothing.
# stale = superseded or wrong-era memories that must not outrank the relevant ones.
# Labels come from reading the memories, never from this harness's output.
import os, sys, json, time, shutil, tempfile, subprocess, statistics
from mem_common import MEMORY_DIR, memory_files, parse_file, is_active
import search as S
import recall as R
from indexer import connect, reindex, EmbedUnavailable, DB_PATH
import embed as E
from embed import DISABLED, BACKEND

K = (3, 10)


def stem(p):
    return os.path.basename(p)[:-3]


def configs(memdir, con, cache, db, qvec):
    def keyword(q):
        return S.rankings(q, con, memdir=memdir, semantic=False)[2][0]

    def semantic(q):
        _, _, r = S.rankings(q, con, memdir=memdir)
        return r[1] if len(r) > 1 else None

    def hybrid(q):
        return [h[4] for h in S.search(q, top=max(K), con=con, memdir=memdir)]

    core = R.core_names(memdir)

    def recall(q):
        # what the hook injects on a session's first mention, floor and all: it skips what
        # CORE already shows, and reloads its corpus cache per prompt, so that is timed too
        files = R.load_corpus(memdir, cache)
        return [h[4] for h in R.recall_hits(q, files, core, db, qvec, floor=R._floor())]

    out = {"keyword": keyword, "hybrid": hybrid, "recall": recall}
    if not DISABLED:
        out["semantic"] = semantic
    return out


def score(ranked, relevant, stale):
    top = [stem(p) for p in ranked]
    first = next((i for i, s in enumerate(top) if s in relevant), None)
    m = {"mrr": 0.0 if first is None else 1 / (first + 1), "first_rank": None if first is None else first + 1}
    for k in K:
        hits = [s for s in top[:k] if s in relevant]
        m[f"hit@{k}"] = 1.0 if hits else 0.0
        m[f"recall@{k}"] = len(set(hits)) / len(relevant)
    m["p@3"] = sum(s in relevant for s in top[:3]) / 3
    # stale leak: a superseded fact ranked above the first right answer, or in the top 3 with none
    cut = first if first is not None else 3
    m["stale_leak"] = 1.0 if any(s in stale for s in top[:cut]) else 0.0
    return m


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else 0.0


def run(qfile, memdir, sets=None):
    qs = [json.loads(l) for l in open(qfile, encoding="utf-8") if l.strip() and not l.startswith("#")]
    if sets:
        qs = [q for q in qs if q.get("set") in sets]
    known = {stem(p): is_active(parse_file(p)) for p in memory_files(memdir)}
    problems = [f"{q['id']}: unknown memory {s}" for q in qs for s in q.get("relevant", []) + q.get("stale", [])
                if s not in known]
    problems += [f"{q['id']}: relevant memory {s} is retired" for q in qs for s in q.get("relevant", [])
                 if known.get(s) is False]
    with tempfile.TemporaryDirectory() as tmp:
        # search reindexes before every query; bench does the same, but into a copy,
        # so it measures fresh embeddings without writing to the memory dir
        db = os.path.join(tmp, "mem.db")
        if os.path.exists(DB_PATH):
            shutil.copyfile(DB_PATH, db)
        con = connect(":memory:" if DISABLED else db)
        if not DISABLED:
            try:
                reindex(con, memdir, strict=True)
            except EmbedUnavailable as e:
                sys.exit(f"[anamnesis-bench] embed backend unavailable ({e}); not measuring")
        # the hook asks anamnesisd for the query vector; the same model in process gives
        # the same vector, so ranking is measured exactly (latency is not the hook's)
        qvec = None if DISABLED else (lambda t: E.embed(t))
        cfg = configs(memdir, con, os.path.join(tmp, "recall.json"), db, qvec or (lambda t: None))
        for f in cfg.values():          # warm-up: model load and caches stay out of the timings
            f("warm up the embedding model")
        # a dead backend would turn hybrid into keyword under hybrid's name: refuse instead
        if "semantic" in cfg and cfg["semantic"]("warm up the embedding model") is None:
            sys.exit("[anamnesis-bench] semantic backend gave no ranking; not measuring a silent keyword-only run")
        core = R.core_names(memdir)
        rows, lat = [], {c: [] for c in cfg}
        for q in qs:
            rel, stale = set(q.get("relevant", [])), set(q.get("stale", []))
            row = {"id": q["id"], "set": q.get("set", ""), "query": q["query"], "absent": not rel, "res": {}}
            for name, f in cfg.items():
                t = time.perf_counter()
                ranked = f(q["query"])
                lat[name].append((time.perf_counter() - t) * 1000)
                if ranked is None:
                    continue
                ranked = list(ranked)[:max(K)]
                leaked = [stem(p) for p in ranked if known.get(stem(p)) is False]
                r = score(ranked, rel, stale) if rel else {"returned": len(ranked)}
                if name == "recall" and rel:
                    # CORE's pointer lines are in context every session: the hook skips those
                    # memories on purpose, so "in context" = injected or linked from CORE
                    r["in_context"] = 1.0 if r["hit@3"] or rel & core else 0.0
                r["top"] = [stem(p) for p in ranked[:3]]
                r["retired_returned"] = leaked
                row["res"][name] = r
            rows.append(row)
    summary = {}
    for name in cfg:
        ans = [r["res"][name] for r in rows if not r["absent"] and name in r["res"]]
        absent = [r["res"][name] for r in rows if r["absent"] and name in r["res"]]
        s = {"n": len(ans)}
        for m in ("hit@3", "hit@10", "recall@3", "recall@10", "p@3", "mrr", "stale_leak"):
            s[m] = round(statistics.mean(a[m] for a in ans), 3) if ans else None
        if name == "recall":
            s["in_context"] = round(statistics.mean(a["in_context"] for a in ans), 3) if ans else None
        s["absent_n"] = len(absent)
        # for unanswerable questions only prompt recall can abstain; search always ranks something
        s["absent_answered"] = sum(a["returned"] > 0 for a in absent)
        s["retired_returned"] = sum(bool(r["res"][name]["retired_returned"]) for r in rows if name in r["res"])
        s["p50_ms"], s["p95_ms"] = round(pct(lat[name], .5), 1), round(pct(lat[name], .95), 1)
        summary[name] = s
    return {"engine": _git(os.path.dirname(os.path.abspath(__file__)), "describe", "--always", "--dirty"),
            "memdir_head": _git(memdir, "rev-parse", "--short", "HEAD"), "memories": len(known),
            "active": sum(known.values()), "backend": "none" if DISABLED else BACKEND,
            "recall_floor": R._floor(), "queries": len(qs), "sets": sorted({q.get("set", "") for q in qs}),
            "label_problems": problems, "summary": summary, "rows": rows}


def _git(d, *a):
    p = subprocess.run(["git", "-C", d, *a], capture_output=True, text=True)
    return p.stdout.strip() or "unknown"


def report(rep):
    out = [f"# Retrieval benchmark: engine {rep['engine']}, memory {rep['memdir_head']}",
           f"{rep['queries']} questions ({', '.join(rep['sets'])}); {rep['active']} active of "
           f"{rep['memories']} memories; backend {rep['backend']}; recall floor {rep['recall_floor']}", ""]
    if rep["label_problems"]:
        out += ["**Label problems (fix before trusting these numbers):**"] + [f"- {p}" for p in rep["label_problems"]] + [""]
    out += ["| config | n | hit@3 | hit@10 | recall@3 | recall@10 | P@3 | MRR | stale leak | absent answered | p50 ms | p95 ms |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in rep["summary"].items():
        out.append(f"| {name} | {s['n']} | {s['hit@3']}" + (f" (in context {s['in_context']})" if "in_context" in s else "") + f" | {s['hit@10']} | {s['recall@3']} | {s['recall@10']} | "
                   f"{s['p@3']} | {s['mrr']} | {s['stale_leak']} | {s['absent_answered']}/{s['absent_n']} | "
                   f"{s['p50_ms']} | {s['p95_ms']} |")
    out += ["", "## Per question (first right answer's rank; - = not in top 10; absent: results returned)", "",
            "| id | query | " + " | ".join(rep["summary"]) + " |", "|---|---|" + "---|" * len(rep["summary"])]
    for r in rep["rows"]:
        cells = []
        for name in rep["summary"]:
            x = r["res"].get(name)
            if x is None:
                cells.append("n/a")
            elif r["absent"]:
                cells.append(f"{x['returned']} returned" if x["returned"] else "abstain")
            else:
                cells.append(str(x["first_rank"] or "-"))
        out.append(f"| {r['id']} | {r['query']} | " + " | ".join(cells) + " |")
    return "\n".join(out)


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0].startswith("-"):
        sys.exit("usage: anamnesis bench QUERIES.jsonl [--set NAME[,NAME]] [--json]")
    sets = None
    if "--set" in args:
        i = args.index("--set") + 1
        if i >= len(args) or args[i].startswith("-"):
            sys.exit("usage: --set needs a name, e.g. --set heldout or --set failures,independent")
        sets = set(args[i].split(","))
    rep = run(args[0], MEMORY_DIR, sets)
    print(json.dumps(rep, indent=1) if "--json" in args else report(rep))
