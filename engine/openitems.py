# Open items that may already be done. Memory files are mostly appended to:
# when a follow-up lands, the landing is logged as a new line and the original
# "follow-up:" line stays, so a later reader offers finished work as next work.
# This flags such lines; it never edits them (the fix is to strike the line at
# its source: ~~item~~ DONE #nnn). Matching is on strong tokens only, so it is
# a NOTE, not a WARN, and a line with no strong token is never flagged.
import os, re, subprocess, sys
from mem_common import MEMORY_DIR, memory_files, parse_file, is_active

# the marker needs a colon or a spaced dash: "open-source" and "next-day" are not items
MARKER_RE = re.compile(
    r"\b(?:open|next|todo|remaining|follow-?ups?|pending|deferred|leftovers?)\b(?::|\s+[—-]\s)", re.I)
BARE_RE = re.compile(r"\bTODO\b|\bnot (?:yet )?(?:done|built|fixed|merged|deployed|committed)\b", re.I)
DONE_RE = re.compile(r"\b(?i:merged|landed|shipped)\b|\b(?:DONE|FIXED|CLOSED|RESOLVED)\b")
NEGATED_RE = re.compile(r"\b(?:not|never|isn't|wasn't|aren't|no longer)\s+(?:yet\s+|been\s+)?$", re.I)
NOT_EVIDENCE = re.compile(r"^(?:revert|wip\b|fixup!|squash!)", re.I)
# a struck item and its "DONE #nnn" note: the note is not a new open item
STRUCK_RE = re.compile(r"~~.*?~~(?:\s*(?:DONE|FIXED|MERGED|CLOSED)\b[^,.;]*)?")
PR_RE = re.compile(r"(?<![\w&])#(\d{2,6})\b")
# Strong tokens only. Backticked words (`add`, `.svc`), product names
# (GitHub, NetworkManager) and plain words matched too much in real memory.
SNAKE_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*[A-Za-z0-9]\b")
CAMEL3_RE = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+){2,}\b")
SENT_RE = re.compile(r"(?<=[.!?;])\s+|\s—\s|\s\|\s")
GIT_SINCE = os.environ.get("ANAMNESIS_OPENITEMS_SINCE", "120 days ago")


def says_done(text):
    # "Not merged", "never merged", "isn't DONE" are not evidence
    return any(not NEGATED_RE.search(text[max(0, m.start() - 16):m.start()])
               for m in DONE_RE.finditer(text))


def open_clause(line):
    # only what follows the marker is open; the rest of the line may be news
    line = STRUCK_RE.sub("", line)
    m = MARKER_RE.search(line)
    if m:
        clause = line[m.end():]
    else:
        m = BARE_RE.search(line)
        if not m:
            return None
        clause = line[m.start():]
    clause = re.split(r"(?<=[.!?])\s|\s—\s|\s→\s", clause, maxsplit=1)[0]
    return None if says_done(clause) else clause


def strong_tokens(clause):
    return {"#" + n for n in PR_RE.findall(clause)} | set(SNAKE_RE.findall(clause)) | set(CAMEL3_RE.findall(clause))


def git_token(tok):
    # commit subjects are full of CamelCase API names; only refs and snake_case
    return tok.startswith("#") or "_" in tok


def reports_done(line, tok):
    # the token and the done word in one sentence, not just on one long line
    return any(says_done(x) and _has(x, tok) for x in SENT_RE.split(STRUCK_RE.sub("", line)))


def _has(text, tok):
    return re.search(r"(?<![\w#])" + re.escape(tok) + r"(?!\w)", text) is not None


def done_lines(lines):
    return [(i, l) for i, l in enumerate(lines, 1)
            if says_done(STRUCK_RE.sub("", l)) and not open_clause(l)]


def git_subjects(repos):
    out = []
    for r in repos:
        try:
            p = subprocess.run(["git", "-C", r, "log", f"--since={GIT_SINCE}", "--format=%h %s"],
                               capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode == 0:
            name = os.path.basename(os.path.normpath(r))
            # a revert or a work-in-progress commit is not the work landing
            out += [(name, s) for s in p.stdout.splitlines() if not NOT_EVIDENCE.match(s.split(" ", 1)[-1])]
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


def _norm(x):
    return re.sub(r"[^a-z0-9]", "", x.lower())


def commit_matches(repo, subject, tok, scope):
    if tok.startswith("#"):
        # PR numbers collide across repos: with several configured, the line or
        # its file must name the repo. Squash merges end the subject with (#n).
        if scope is not None and re.split(r"[-_.]", repo.lower())[0] not in scope:
            return False
        return subject.rstrip().endswith(f"({tok})")
    return _has(subject.split(" ", 1)[-1], tok)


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
    many = len({os.path.basename(os.path.normpath(x)) for x in repos}) > 1
    notes = []
    for p, lines in text.items():
        mine = done_lines(lines)
        for i, line in enumerate(lines, 1):
            clause = open_clause(line)
            if not clause:
                continue
            toks = strong_tokens(clause)
            scope = _norm(os.path.basename(p) + " " + line) if many else None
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
                c = next(((r, s) for r, s in commits if git_token(tok) and commit_matches(r, s, tok, scope)), None)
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
