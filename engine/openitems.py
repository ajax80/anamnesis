# Open items that may already be done. Memory files are mostly appended to:
# when a follow-up lands, the landing is logged as a new line and the original
# "follow-up:" line stays, so a later reader offers finished work as next work.
# This flags such lines; it never edits them (the fix is to strike the line at
# its source: ~~item~~ DONE #nnn). Matching is on strong tokens only, so it is
# a NOTE, not a WARN, and a line with no strong token is never flagged.
import os, re, subprocess, sys
from mem_common import MEMORY_DIR, memory_files, parse_file, is_active

OPEN_RE = re.compile(
    r"\b(?:open|next|todo|remaining|follow-?ups?|pending|deferred|leftovers?)\b\s*[:—-]"
    r"|\bTODO\b|\bnot (?:yet )?(?:done|built|fixed|merged|deployed|committed)\b", re.I)
# A done word, not negated ("not merged", "not yet merged").
DONE_RE = re.compile(r"(?<!not )(?<!not yet )\b(?i:merged|landed|shipped)\b|\b(?:DONE|FIXED|CLOSED|RESOLVED)\b")
# a struck item and its "DONE #nnn" note: the note is not a new open item
STRUCK_RE = re.compile(r"~~.*?~~(?:\s*(?:DONE|FIXED|MERGED|CLOSED)\b[^,.;]*)?")
PR_RE = re.compile(r"(?<![\w&])#(\d{2,6})\b")
# Strong tokens only. Backticked words (`add`, `.svc`), product names
# (GitHub, NetworkManager) and plain words matched too much in real memory.
SNAKE_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*[A-Za-z0-9]\b")
CAMEL3_RE = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+){2,}\b")
SENT_RE = re.compile(r"(?<=[.!?;])\s+|\s—\s|\s\|\s")
GIT_SINCE = os.environ.get("ANAMNESIS_OPENITEMS_SINCE", "120 days ago")


def open_clause(line):
    # only what follows the marker is open; the rest of the line may be news
    line = STRUCK_RE.sub("", line)
    m = OPEN_RE.search(line)
    if not m:
        return None
    clause = line[m.end():] if m.group(0).rstrip().endswith((":", "—", "-")) else line[m.start():]
    clause = re.split(r"(?<=[.!?])\s|\s—\s|\s→\s", clause, maxsplit=1)[0]
    return None if DONE_RE.search(clause) else clause


def strong_tokens(clause):
    return {"#" + n for n in PR_RE.findall(clause)} | set(SNAKE_RE.findall(clause)) | set(CAMEL3_RE.findall(clause))


def git_token(tok):
    # commit subjects are full of CamelCase API names; only refs and snake_case
    return tok.startswith("#") or "_" in tok


def reports_done(line, tok):
    # the token and the done word in one sentence, not just on one long line
    return any(DONE_RE.search(x) and _has(x, tok) for x in SENT_RE.split(STRUCK_RE.sub("", line)))


def _has(text, tok):
    return re.search(r"(?<![\w#])" + re.escape(tok) + r"(?!\w)", text) is not None


def done_lines(lines):
    return [(i, l) for i, l in enumerate(lines, 1)
            if DONE_RE.search(STRUCK_RE.sub("", l)) and not open_clause(l)]


def git_subjects(repos):
    out = []
    for r in repos:
        try:
            p = subprocess.run(["git", "-C", r, "log", f"--since={GIT_SINCE}", "--format=%h %s"],
                               capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode == 0:
            out += [(os.path.basename(os.path.normpath(r)), s) for s in p.stdout.splitlines()]
    return out


def _sources(memdir, node):
    srcs = []
    for p in memory_files(memdir):
        try:
            if is_active(parse_file(p)):
                srcs.append(p)
        except Exception:
            continue
    now = os.path.join(memdir, f"NOW.{node}.md") if node else None
    return srcs, (now if now and os.path.isfile(now) else None)


def check(memdir=MEMORY_DIR, node=None, repos=()):
    topics, now = _sources(memdir, node)
    text = {}
    for p in topics + ([now] if now else []):
        try:
            text[p] = open(p, encoding="utf-8").read().splitlines()
        except OSError:
            continue
    topic_done = [(p, i, l) for p in topics if p in text for i, l in done_lines(text[p])]
    commits = git_subjects(repos) if repos else []
    notes = []
    for p, lines in text.items():
        mine = done_lines(lines)
        for i, line in enumerate(lines, 1):
            clause = open_clause(line)
            if not clause:
                continue
            toks = strong_tokens(clause)
            hit = None
            for tok in sorted(toks):
                # same file: only a later line can report it done
                ev = next((l for j, l in mine if j > i and reports_done(l, tok)), None)
                if ev:
                    hit = (tok, f"later line: {ev.strip()[:90]}")
                    break
                # NOW points at the topic files, which hold the detail
                if p == now:
                    ev = next(((q, l) for q, _, l in topic_done if reports_done(l, tok)), None)
                    if ev:
                        hit = (tok, f"{os.path.basename(ev[0])}: {ev[1].strip()[:90]}")
                        break
                c = next(((r, s) for r, s in commits if git_token(tok)
                          and ((tok.startswith("#") and f"({tok})" in s) or (not tok.startswith("#") and _has(s, tok)))), None)
                if c:
                    hit = (tok, f"{c[0]} commit {c[1][:90]}")
                    break
            if hit:
                notes.append(f"{os.path.basename(p)}:{i}: open item may be done — `{hit[0]}`, {hit[1]} | item: {clause.strip()[:80]}")
    return notes


def repos_from_env():
    return [r for r in os.environ.get("ANAMNESIS_REPOS", "").split(":") if r]


if __name__ == "__main__":
    for n in check(node=sys.argv[1] if len(sys.argv) > 1 else None, repos=repos_from_env()):
        print("NOTE " + n)
