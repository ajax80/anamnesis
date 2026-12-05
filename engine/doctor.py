#!/usr/bin/env python3
# anamnesis doctor: an operational health check that exercises the system
# (a real search over a known fixture) instead of only checking that files
# and imports exist.
#
# Observational: it never writes to the memory directory or its repo, never
# syncs, resolves, rebuilds or fetches. Git runs with GIT_OPTIONAL_LOCKS=0 and
# never `git status` (which can rewrite the index); the retrieval fixture lives
# in a throwaway temp dir. Only stdlib at import time: a missing dependency is
# a finding to report, not a crash.
#
# Exit: 0 healthy, 1 degraded but operational, 2 critical functionality
# impaired, 3 the diagnostic itself could not establish health.
import os, sys, json, time, fcntl, shutil, sqlite3, tempfile, subprocess

PASS, DEGRADED, FAIL, SKIPPED, ERROR = "PASS", "DEGRADED", "FAIL", "SKIPPED", "ERROR"
ENGINE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(ENGINE)


class Ctx:
    def __init__(self, memdir, node, offline):
        self.memdir, self.node, self.offline = memdir, node, offline
        self.results = {}
        self.remote = self.branch = None

    def ok(self, cid):
        return self.results.get(cid, (None,))[0] == PASS


def git(ctx, *args, timeout=30):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    if not ctx.offline and "GIT_SSH_COMMAND" not in env:
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=8"
    return subprocess.run(["git", "-C", ctx.memdir, *args], capture_output=True, text=True,
                          timeout=timeout, env=env)


# rev-parse prints these relative to the memdir; no --path-format (git 2.31+)
def gitpath(ctx, flag):
    out = git(ctx, "rev-parse", flag).stdout.strip()
    return os.path.normpath(os.path.join(ctx.memdir, out)) if out else ""


# --- local memory -------------------------------------------------------------

def c_memdir(ctx):
    if not os.path.isdir(ctx.memdir):
        return FAIL, f"{ctx.memdir} does not exist"
    if not os.access(ctx.memdir, os.R_OK | os.X_OK):
        return FAIL, f"{ctx.memdir} is not readable"
    n = sum(1 for f in os.listdir(ctx.memdir) if f.endswith(".md"))
    return PASS, f"{ctx.memdir} readable, {n} .md files"


def c_deps(ctx):
    missing = []
    for mod in ("yaml", "numpy"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        return FAIL, f"{sys.executable} lacks {', '.join(missing)}: keyword search and indexing cannot run"
    # sync's heartbeat runs on the plain python3, which may not be this one
    py3 = shutil.which("python3")
    if py3 and os.path.realpath(py3) != os.path.realpath(sys.executable):
        r = subprocess.run([py3, "-c", "import yaml"], capture_output=True)
        if r.returncode:
            return DEGRADED, f"engine python OK; {py3} (used by sync heartbeats) lacks yaml"
    return PASS, f"yaml, numpy importable ({sys.executable})"


def c_core(ctx):
    missing = [f for f in ("MEMORY.md", f"NOW.{ctx.node}.md")
               if not os.access(os.path.join(ctx.memdir, f), os.R_OK)]
    if missing:
        return DEGRADED, f"missing or unreadable: {', '.join(missing)}"
    return PASS, f"MEMORY.md and NOW.{ctx.node}.md readable"


def c_corpus(ctx):
    import mem_common
    files = mem_common.memory_files(ctx.memdir)
    bad = []
    for p in files:
        try:
            mem_common.parse_file(p)
        except Exception:
            bad.append(os.path.basename(p))
    if bad:
        return DEGRADED, f"{len(bad)} of {len(files)} memories unparseable: {', '.join(bad[:3])}"
    return PASS, f"all {len(files)} memories parse"


FIXTURE = {
    "doctor_kestrel": "kestrel nesting box on the north barn, eggs counted in april",
    "doctor_pump": "pool pump capacitor swap, 15 microfarad, wiring notes",
    "doctor_bread": "sourdough starter feeding schedule, rye flour",
    "doctor_old": "kestrel nesting box old location notes",
}


def c_keyword(ctx):
    import mem_common, indexer, search, recall
    tmp = tempfile.mkdtemp(prefix="anamnesis-doctor-")
    try:
        for name, desc in FIXTURE.items():
            status = "status: superseded\nsuperseded_by: doctor_kestrel\n" if name == "doctor_old" else ""
            with open(os.path.join(tmp, name + ".md"), "w", encoding="utf-8") as f:
                f.write(f"---\nname: {name}\ndescription: {desc}\n{status}metadata:\n  type: project\n---\n\n{desc}\n")

        def no_embed(_):
            raise RuntimeError("doctor: keyword path only")
        con = indexer.connect(os.path.join(tmp, ".index", "doctor.db"))
        got = [r[1] for r in search.search("kestrel nesting box", con=con, embed_fn=no_embed, memdir=tmp)]
        con.close()
        if not got or got[0] != "doctor_kestrel":
            return FAIL, f"search returned {got[:3]} for a known fixture, expected doctor_kestrel first"
        if "doctor_old" in got:
            return FAIL, "search returned a superseded fixture memory"
        hits = recall.rank("kestrel nesting box eggs", recall.load_corpus(tmp, os.path.join(tmp, ".index", "c.json")),
                           floor=0.1)
        if not hits or hits[0][1] != "doctor_kestrel":
            return FAIL, f"prompt recall returned {[h[1] for h in hits]} for the fixture"
        return PASS, "search and prompt recall found a known fixture (temporary corpus)"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def c_semantic(ctx):
    if ctx.offline:
        return SKIPPED, "offline mode"
    import embed
    if embed.DISABLED:
        return SKIPPED, "disabled by configuration (ANAMNESIS_EMBED_BACKEND=none): keyword-only"
    if embed.BACKEND == "fastembed" and not os.path.isdir(embed.FASTEMBED_CACHE):
        return DEGRADED, f"fastembed model not cached at {embed.FASTEMBED_CACHE} (first use would download it); keyword retrieval still works"
    try:
        v = embed.embed("anamnesis doctor probe", timeout=5) if embed.BACKEND != "fastembed" \
            else embed.embed("anamnesis doctor probe")
    except Exception as e:
        return DEGRADED, f"{embed.BACKEND} backend unavailable ({type(e).__name__}); keyword retrieval still works"
    return PASS, f"{embed.BACKEND} returned a {len(v)}-dim embedding"


def c_index(ctx):
    if not ctx.ok("semantic"):
        return SKIPPED, "semantic retrieval not available here"
    import mem_common
    db = os.path.join(ctx.memdir, ".index", "mem.db")
    if not os.path.exists(db):
        return DEGRADED, "no embedding index yet (run anamnesis index)"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)    # read-only: never create or migrate
    try:
        have = dict(con.execute("SELECT path, sha FROM mem").fetchall())
    finally:
        con.close()
    files = mem_common.memory_files(ctx.memdir)
    stale = [p for p in files if have.get(p) != mem_common.sha256_file(p)]
    if stale:
        return DEGRADED, f"{len(stale)} of {len(files)} embeddings stale or missing (run anamnesis index)"
    return PASS, f"all {len(files)} embeddings current"


def c_supersession(ctx):
    import retire
    warns = retire.check(ctx.memdir)
    if warns:
        return DEGRADED, f"{len(warns)} problem(s): " + "; ".join(w[5:] for w in warns[:2])
    return PASS, "every superseded_by chain ends at an active memory"


def c_provenance(ctx):
    import mem_common
    bad, counts = [], {}
    for p in mem_common.memory_files(ctx.memdir):
        try:
            src = mem_common.parse_file(p)["source"]
        except Exception:
            continue
        counts[src or "unlabelled"] = counts.get(src or "unlabelled", 0) + 1
        if src and src not in mem_common.SOURCES:
            bad.append(f"{os.path.basename(p)} ({src})")
    summary = ", ".join(f"{n} {k}" for k, n in sorted(counts.items(), key=lambda kv: -kv[1]))
    if bad:
        return DEGRADED, f"{len(bad)} malformed (treated as external): {', '.join(bad[:3])}; {summary}"
    return PASS, summary or "no memories"


# --- repository and fleet -----------------------------------------------------

def c_repo(ctx):
    if not os.path.exists(os.path.join(ctx.memdir, ".git")):
        return SKIPPED, "not a git repository: fleet sync is off on this node"
    r = git(ctx, "rev-parse", "--verify", "-q", "HEAD")
    if r.returncode:
        if git(ctx, "symbolic-ref", "-q", "HEAD").returncode == 0:
            # a fresh install, not damage: maint or sync makes the first commit
            return PASS, "new repository, no commits yet (maint or sync makes the first)"
        return FAIL, "HEAD does not resolve: repository damaged"
    r = git(ctx, "fsck", "--connectivity-only", "--no-dangling", "--no-progress", timeout=120)
    if r.returncode:
        return FAIL, "git fsck: " + (r.stderr.strip().splitlines() or ["failed"])[-1]
    kind = "linked worktree (lock shared via the common git dir)" if os.path.isfile(
        os.path.join(ctx.memdir, ".git")) else "repository"
    return PASS, f"{kind} intact (fsck connectivity)"


def c_txn(ctx):
    if not ctx.ok("repo"):
        return SKIPPED, "no usable repository"
    gd = gitpath(ctx, "--git-dir")
    for marker, what in (("rebase-merge", "rebase"), ("rebase-apply", "rebase/am"), ("MERGE_HEAD", "merge"),
                         ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
        p = os.path.join(gd, marker)
        if os.path.exists(p):
            days = (time.time() - os.stat(p).st_mtime) / 86400
            return FAIL, f"interrupted {what} in progress for {days:.0f}d: sync cannot run until it is resolved"
    unmerged = sorted({l.split("\t", 1)[-1] for l in git(ctx, "ls-files", "-u").stdout.splitlines()})
    if unmerged:
        return FAIL, f"unmerged files: {', '.join(unmerged[:3])}"
    if git(ctx, "symbolic-ref", "-q", "HEAD").returncode:
        return DEGRADED, "detached HEAD with no operation in progress"
    return PASS, "no interrupted git operation"


def c_flock(ctx):
    if not ctx.ok("repo"):
        return SKIPPED, "no usable repository"
    if not shutil.which("flock"):
        return FAIL, "flock (util-linux) not installed: anamnesis sync refuses to run without it"
    lock = os.path.join(gitpath(ctx, "--git-common-dir"), "anamnesis-sync.lock")
    if not os.path.exists(lock):
        return PASS, "sync lock free (never taken)"
    if not os.access(lock, os.W_OK):
        return FAIL, f"{lock} is not writable by this user (left by a root run?): sync cannot take its lock"
    with open(lock) as f:                                     # read-only: never create it
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return DEGRADED, f"sync lock held: a sync is running now, or one is hung ({lock})"
        fcntl.flock(f, fcntl.LOCK_UN)
    return PASS, "sync lock free"


def c_hub(ctx):
    if not ctx.ok("repo"):
        return SKIPPED, "no usable repository"
    r = subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync"), "remote"],
                       capture_output=True, text=True, timeout=30)
    if r.returncode == 0 and r.stdout.strip():
        ctx.remote, _, ctx.branch = r.stdout.strip().partition(" ")
        ctx.branch = ctx.branch or "main"
        return PASS, f"hub resolves to one remote: {ctx.remote} ({ctx.branch})"
    msg = (r.stderr.strip().splitlines() or ["no hub configured"])[-1].replace("anamnesis-sync: ", "")
    if "no hub configured" in msg or (r.returncode == 0 and not r.stdout.strip()):
        return SKIPPED, "no hub configured: fleet sync is off"
    return FAIL, msg


def c_last_sync(ctx):
    if not ctx.remote:
        return SKIPPED, "no hub"
    import fleet
    warn, _ = fleet.check(ctx.memdir, ctx.node)
    others = [w for w in warn if "this node" not in w]
    # own stamp checked here, not by fleet.check: that skips it when .fleet/ is
    # absent (a single-machine install), but a hub is configured on this node
    try:
        age = time.time() - os.stat(fleet.ok_stamp_path()).st_mtime
        own = [f"this node's last good two-way sync was {fleet._age(int(age))} ago"] if age > fleet.SILENT else []
    except OSError:
        own = ["this node has never completed a two-way sync"]
    ahead = git(ctx, "rev-list", "--count", f"{ctx.remote}/{ctx.branch}..HEAD")
    pending = f"; {ahead.stdout.strip()} commit(s) not yet pushed" if ahead.returncode == 0 and \
        ahead.stdout.strip() not in ("", "0") else ""
    if own or others:
        return DEGRADED, "; ".join(w.replace("fleet: ", "") for w in own + others) + pending
    return PASS, "this node and every fleet heartbeat synced within 48h" + pending


def c_reach(ctx):
    if ctx.offline:
        return SKIPPED, "offline mode"
    if not ctx.remote:
        return SKIPPED, "no hub"
    branch = ctx.branch
    try:
        r = git(ctx, "ls-remote", "--exit-code", ctx.remote, branch, timeout=20)
    except subprocess.TimeoutExpired:
        return DEGRADED, f"hub {ctx.remote} did not answer in 20s"
    if r.returncode == 0:
        return PASS, f"hub {ctx.remote} reachable, {branch} present"
    if r.returncode == 2:
        return DEGRADED, f"hub reachable but has no {branch} yet (the next sync seeds it)"
    return DEGRADED, f"hub {ctx.remote} unreachable: " + (r.stderr.strip().splitlines() or ["?"])[-1]


CHECKS = [
    ("memdir", "Memory directory", c_memdir),
    ("deps", "Python dependencies", c_deps),
    ("core", "CORE and live state", c_core),
    ("corpus", "Memory files parse", c_corpus),
    ("keyword", "Keyword retrieval", c_keyword),
    ("semantic", "Semantic retrieval", c_semantic),
    ("index", "Embedding index", c_index),
    ("supersession", "Supersession graph", c_supersession),
    ("provenance", "Provenance", c_provenance),
    ("repo", "Repository integrity", c_repo),
    ("txn", "Git transaction state", c_txn),
    ("flock", "Sync lock", c_flock),
    ("hub", "Hub configuration", c_hub),
    ("last_sync", "Last good sync", c_last_sync),
    ("reach", "Hub connectivity", c_reach),
]
NEEDS = {"core": "memdir", "corpus": "deps", "keyword": "deps", "index": "deps",
         "supersession": "deps", "provenance": "deps", "last_sync": "hub"}


def run(memdir, node, offline=False):
    ctx = Ctx(memdir, node, offline)
    out = []
    for cid, title, fn in CHECKS:
        dep = NEEDS.get(cid)
        if cid != "memdir" and not ctx.ok("memdir"):
            res = (SKIPPED, "memory directory unusable")
        elif dep and dep != "hub" and ctx.results[dep][0] in (FAIL, ERROR, SKIPPED):
            res = (SKIPPED, f"needs {dep}")
        else:
            try:
                res = fn(ctx)
            except Exception as e:
                res = (ERROR, f"check crashed: {type(e).__name__}: {e}")
        ctx.results[cid] = res
        out.append({"id": cid, "title": title, "status": res[0], "detail": res[1]})
    st = {c["status"] for c in out}
    # a proven impairment outranks an unknown; an unknown outranks "degraded"
    overall, code = (("CRITICAL", 2) if FAIL in st else ("UNKNOWN", 3) if ERROR in st
                     else ("DEGRADED", 1) if DEGRADED in st else ("HEALTHY", 0))
    try:
        version = open(os.path.join(ROOT, "VERSION")).read().strip()
    except OSError:
        version = "unknown"
    return {"version": version, "node": node, "memdir": memdir, "offline": offline, "overall": overall,
            "exit": code, "checks": out}


SUMMARY = {
    "HEALTHY": "everything checked works",
    "DEGRADED": "local memory operational; some functions need attention",
    "CRITICAL": "core functionality impaired; see FAIL lines",
    "UNKNOWN": "a check could not run, so health is not established",
}


def render(rep):
    lines = [f"anamnesis {rep['version']} doctor — node {rep['node']} — {rep['memdir']}" + (" (offline)" if rep["offline"] else ""), ""]
    w = max(len(c["title"]) for c in rep["checks"])
    for c in rep["checks"]:
        lines.append(f"  {c['status']:<8}  {c['title']:<{w}}  {c['detail']}")
    lines += ["", f"Overall: {rep['overall']} (exit {rep['exit']}) — {SUMMARY[rep['overall']]}"]
    return "\n".join(lines)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="anamnesis doctor")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    ap.add_argument("--offline", action="store_true", help="no network: skip semantic backend and hub checks")
    a = ap.parse_args(argv)
    memdir = os.environ.get("ANAMNESIS_DIR") or os.path.expanduser("~/.anamnesis")
    node = os.environ.get("ANAMNESIS_NODE") or os.uname().nodename
    rep = run(memdir, node, a.offline)
    print(json.dumps(rep, indent=2) if a.json else render(rep))
    return rep["exit"]


if __name__ == "__main__":
    sys.path.insert(0, ENGINE)
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except BaseException as e:
        print(f"anamnesis doctor: diagnostic failed: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(3)
