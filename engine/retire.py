import os, re, sys, argparse
from mem_common import MEMORY_DIR, memory_files, parse_file, is_active

SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def fail(msg):
    sys.exit(f"[anamnesis-retire] {msg}")


# A slug names a regular file directly inside memdir, never a path: no
# separators, no '..', no symlink that would carry the write somewhere else.
def memory_path(memdir, slug):
    if not SLUG_RE.fullmatch(slug):
        fail(f"not a memory slug: {slug!r}")
    path = os.path.join(memdir, slug + ".md")
    if os.path.islink(path):
        fail(f"refusing a symlinked memory: {path}")
    if not os.path.isfile(path):
        fail(f"no such memory: {path}")
    return path


def retire(slug, by=None, status="superseded", memdir=MEMORY_DIR):
    path = memory_path(memdir, slug)
    if by:
        if by == slug:
            fail(f"{slug} cannot supersede itself")
        # the successor must be live, so every chain ends at an active memory
        if not is_active(parse_file(memory_path(memdir, by))):
            fail(f"successor {by} is not active: retire onto what replaced it")
    text = open(path, encoding="utf-8").read()
    if not text.startswith("---"):
        text = f"---\nname: {slug}\n---\n" + text
    head, sep, rest = text[3:].partition("\n---")
    lines = [l for l in head.split("\n") if not re.match(r"(status|superseded_by):", l)]
    lines.insert(1, f"status: {status}")
    if by:
        lines.insert(2, f"superseded_by: {by}")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("---" + "\n".join(lines) + sep + rest)
    os.replace(tmp, path)
    print(f"[anamnesis-retire] {slug} → {status}" + (f" (by {by})" if by else ""))


# Every superseded_by chain must end at an active memory. Hand edits and fleet
# merges can break that even though retire() never does.
def check(memdir=MEMORY_DIR):
    recs = {}
    for p in memory_files(memdir):
        try:
            recs[os.path.basename(p)[:-3]] = parse_file(p)
        except Exception:
            pass
    out = []
    for slug, rec in sorted(recs.items()):
        if not rec.get("superseded_by"):
            continue
        seen, cur = [slug], str(rec["superseded_by"]).strip("[]`\"' ")
        while True:
            if cur in seen:
                out.append(f"WARN {slug}.md: superseded_by cycle {' → '.join(seen + [cur])}")
                break
            nxt = recs.get(cur)
            if nxt is None:
                out.append(f"WARN {slug}.md: superseded_by '{cur}' but {cur}.md is missing.")
                break
            if is_active(nxt):
                break
            if not nxt.get("superseded_by"):
                out.append(f"WARN {slug}.md: superseded_by chain ends at {cur}, which is {nxt['status']}.")
                break
            seen.append(cur)
            cur = str(nxt["superseded_by"]).strip("[]`\"' ")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("slug", nargs="?"); ap.add_argument("--by")
    ap.add_argument("--archive", action="store_true", help="status: archived (no successor)")
    ap.add_argument("--check", action="store_true", help="audit every superseded_by chain")
    a = ap.parse_args()
    if a.check:
        for line in check():
            print(line)
    elif not a.slug:
        ap.error("slug required")
    else:
        retire(a.slug, a.by, "archived" if a.archive else "superseded")
