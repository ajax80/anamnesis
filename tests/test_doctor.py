#!/usr/bin/env python3
# anamnesis doctor: observational diagnosis with stable exit codes
# (0 healthy, 1 degraded, 2 critical, 3 unknown) and a JSON report.
import os, sys, json, fcntl, hashlib, tempfile, subprocess

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "engine"))
import doctor


def git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def mem(path, name, desc, extra=""):
    with open(os.path.join(path, name + ".md"), "w") as f:
        f.write(f"---\nname: {name}\ndescription: {desc}\n{extra}metadata:\n  type: project\n---\n\nbody\n")


def brain(d, repo=True):
    """A small memory dir; with repo=True, a clone of a bare hub, synced once."""
    hub = os.path.join(d, "hub.git")
    node = os.path.join(d, "n")
    if repo:
        git(d, "init", "-q", "--bare", "-b", "main", hub)
        git(d, "clone", "-q", hub, node)
        git(node, "config", "user.name", "n"); git(node, "config", "user.email", "n@t")
    else:
        os.makedirs(node)
    open(os.path.join(node, "MEMORY.md"), "w").write("# core\n")
    open(os.path.join(node, "NOW.n.md"), "w").write("# now\n")
    mem(node, "alpha", "alpha memory description long enough", "source: user\n")
    mem(node, "beta", "beta memory description long enough")
    if repo:
        git(node, "add", "-A"); git(node, "commit", "-qm", "seed"); git(node, "push", "-q", "origin", "main")
    return hub, node


def doc(d, node, *args, hub=None):
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\n' + (f'ANAMNESIS_HUB_REMOTE="{hub}"\n' if hub else ""))
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d,
               ANAMNESIS_PYTHON=sys.executable, ANAMNESIS_EMBED_BACKEND="ollama",
               ANAMNESIS_OLLAMA_URL="http://127.0.0.1:9/none")
    p = subprocess.run([os.path.join(ROOT, "bin", "anamnesis"), "doctor", "--json", *args],
                       env=env, capture_output=True, text=True, timeout=120)
    rep = json.loads(p.stdout)
    assert rep["exit"] == p.returncode, (rep["exit"], p.returncode)
    return rep, {c["id"]: c for c in rep["checks"]}


def snapshot(path):
    out = {}
    for root, dirs, files in os.walk(path):
        for f in files:
            p = os.path.join(root, f)
            st = os.lstat(p)
            out[p] = (st.st_mtime_ns, st.st_size, hashlib.sha256(open(p, "rb").read()).hexdigest())
    return out


def sync(d, node, hub):
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\nANAMNESIS_HUB_REMOTE="{hub}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d)
    return subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync")], env=env, capture_output=True, text=True)


# --- tests ---------------------------------------------------------------

def test_healthy_offline_without_repo(d):
    _, node = brain(d, repo=False)
    rep, c = doc(d, node, "--offline")
    assert rep["overall"] == "HEALTHY" and rep["exit"] == 0, rep
    assert c["keyword"]["status"] == "PASS", c["keyword"]
    assert c["semantic"]["status"] == "SKIPPED" and c["reach"]["status"] == "SKIPPED"
    assert c["repo"]["status"] == "SKIPPED", c["repo"]


def test_never_writes_anything(d):
    hub, node = brain(d)
    assert sync(d, node, hub).returncode == 0
    before = snapshot(node)
    rep, _ = doc(d, node, hub=hub)
    assert snapshot(node) == before, "doctor modified the memory directory or its repo"
    assert not any(n.startswith("doctor_") for n in os.listdir(node)), "fixture leaked into the real brain"


def test_semantic_down_is_degraded_not_critical(d):
    hub, node = brain(d)
    assert sync(d, node, hub).returncode == 0
    rep, c = doc(d, node, hub=hub)
    assert c["semantic"]["status"] == "DEGRADED" and "keyword retrieval still works" in c["semantic"]["detail"]
    assert c["keyword"]["status"] == "PASS"
    assert rep["exit"] == 1, rep


def test_stuck_rebase_is_critical(d):
    # Crystal, 11-18 to 12-05: a conflict left mid-rebase; the old sync said nothing
    hub, node = brain(d)
    other = os.path.join(d, "o")
    git(d, "clone", "-q", hub, other)
    git(other, "config", "user.name", "o"); git(other, "config", "user.email", "o@t")
    open(os.path.join(other, "NOW.n.md"), "w").write("# theirs\n")
    git(other, "commit", "-qam", "theirs"); git(other, "push", "-q", "origin", "main")
    open(os.path.join(node, "NOW.n.md"), "w").write("# ours\n")
    git(node, "commit", "-qam", "ours")
    subprocess.run(["git", "pull", "--rebase", "-q", "origin", "main"], cwd=node, capture_output=True)
    rep, c = doc(d, node, "--offline", hub=hub)
    assert c["txn"]["status"] == "FAIL" and "rebase" in c["txn"]["detail"], c["txn"]
    assert rep["overall"] == "CRITICAL" and rep["exit"] == 2, rep


def test_missing_memdir_is_critical(d):
    rep, c = doc(d, os.path.join(d, "nowhere"), "--offline")
    assert c["memdir"]["status"] == "FAIL" and rep["exit"] == 2, rep
    assert all(x["status"] == "SKIPPED" for x in rep["checks"][1:]), rep


def test_ambiguous_hub_is_critical(d):
    hub, node = brain(d)
    git(node, "remote", "add", "second", hub)
    rep, c = doc(d, node, "--offline", hub=hub)
    assert c["hub"]["status"] == "FAIL" and "several remotes" in c["hub"]["detail"], c["hub"]
    assert rep["exit"] == 2


def test_held_lock_is_degraded(d):
    hub, node = brain(d)
    assert sync(d, node, hub).returncode == 0
    with open(os.path.join(node, ".git", "anamnesis-sync.lock")) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        rep, c = doc(d, node, "--offline", hub=hub)
    assert c["flock"]["status"] == "DEGRADED" and "held" in c["flock"]["detail"], c["flock"]


def test_graph_and_provenance_problems_are_degraded(d):
    hub, node = brain(d, repo=False)
    mem(node, "gamma", "gamma memory description long enough", "status: superseded\nsuperseded_by: gone\n")
    mem(node, "delta", "delta memory description long enough", "source: web\n")
    rep, c = doc(d, node, "--offline")
    assert c["supersession"]["status"] == "DEGRADED" and "gone" in c["supersession"]["detail"]
    assert c["provenance"]["status"] == "DEGRADED" and "delta.md" in c["provenance"]["detail"]
    assert rep["exit"] == 1


def test_stale_sync_is_degraded(d):
    hub, node = brain(d)
    rep, c = doc(d, node, "--offline", hub=hub)      # never synced through anamnesis
    assert c["last_sync"]["status"] == "DEGRADED" and "never" in c["last_sync"]["detail"], c["last_sync"]


def test_missing_dependency_is_critical(d):
    _, node = brain(d, repo=False)
    saved = sys.modules.get("numpy")
    sys.modules["numpy"] = None                        # import numpy now raises ImportError
    try:
        rep = doctor.run(node, "n", offline=True)
    finally:
        if saved is None:
            del sys.modules["numpy"]
        else:
            sys.modules["numpy"] = saved
    c = {x["id"]: x for x in rep["checks"]}
    assert c["deps"]["status"] == "FAIL" and "numpy" in c["deps"]["detail"], c["deps"]
    assert c["keyword"]["status"] == "SKIPPED" and rep["exit"] == 2, rep


def test_crashed_check_is_unknown_unless_something_failed(d):
    _, node = brain(d, repo=False)
    saved = doctor.CHECKS[:]
    def boom(ctx):
        raise RuntimeError("probe")
    doctor.CHECKS[doctor.CHECKS.index(next(x for x in saved if x[0] == "provenance"))] = ("provenance", "Provenance", boom)
    try:
        rep = doctor.run(node, "n", offline=True)
        assert rep["overall"] == "UNKNOWN" and rep["exit"] == 3, rep
        rep = doctor.run(os.path.join(d, "nowhere"), "n", offline=True)
        assert rep["exit"] == 2, "a proven failure must outrank an unknown"
    finally:
        doctor.CHECKS[:] = saved


def test_text_report(d):
    _, node = brain(d, repo=False)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=os.path.join(d, "none.env"), ANAMNESIS_DIR=node, ANAMNESIS_NODE="n", HOME=d,
               ANAMNESIS_PYTHON=sys.executable)
    p = subprocess.run([os.path.join(ROOT, "bin", "anamnesis"), "doctor", "--offline"],
                       env=env, capture_output=True, text=True)
    assert "Keyword retrieval" in p.stdout and "Overall: HEALTHY (exit 0)" in p.stdout, p.stdout


def test_configured_hub_branch_is_used(d):
    hub = os.path.join(d, "hub.git")
    git(d, "init", "-q", "--bare", "-b", "fleet", hub)
    node = os.path.join(d, "n")
    git(d, "clone", "-q", hub, node)
    git(node, "config", "user.name", "n"); git(node, "config", "user.email", "n@t")
    open(os.path.join(node, "MEMORY.md"), "w").write("# core\n")
    open(os.path.join(node, "NOW.n.md"), "w").write("# now\n")
    git(node, "checkout", "-q", "-b", "fleet")
    git(node, "add", "-A"); git(node, "commit", "-qm", "seed"); git(node, "push", "-q", "origin", "fleet")
    envf = os.path.join(d, "n.env")
    doc(d, node, hub=hub)                                     # writes the env file
    # now configure the branch and run doctor again
    with open(envf, "a") as f:
        f.write('ANAMNESIS_HUB_BRANCH="fleet"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d,
               ANAMNESIS_PYTHON=sys.executable, ANAMNESIS_OLLAMA_URL="http://127.0.0.1:9/none")
    p = subprocess.run([os.path.join(ROOT, "bin", "anamnesis"), "doctor", "--json"], env=env,
                       capture_output=True, text=True, timeout=120)
    c = {x["id"]: x for x in json.loads(p.stdout)["checks"]}
    assert c["reach"]["status"] == "PASS" and "fleet" in c["reach"]["detail"], c["reach"]
    assert "(fleet)" in c["hub"]["detail"], c["hub"]


def test_unborn_repo_is_not_critical(d):
    node = os.path.join(d, "n")
    git(d, "init", "-q", "-b", "main", node)
    open(os.path.join(node, "MEMORY.md"), "w").write("# core\n")
    open(os.path.join(node, "NOW.n.md"), "w").write("# now\n")
    rep, c = doc(d, node, "--offline")
    assert c["repo"]["status"] == "PASS" and "no commits yet" in c["repo"]["detail"], c["repo"]
    assert rep["exit"] == 0, rep


class Skip(Exception):
    pass


def test_unwritable_lock_is_a_diagnosis_not_a_crash(d):
    if os.geteuid() == 0:
        raise Skip("root can write any file: the state cannot exist")
    hub, node = brain(d)
    lock = os.path.join(node, ".git", "anamnesis-sync.lock")
    open(lock, "w").close()
    os.chmod(lock, 0o444)
    rep, c = doc(d, node, "--offline", hub=hub)
    assert c["flock"]["status"] == "FAIL" and "not writable" in c["flock"]["detail"], c["flock"]
    assert rep["exit"] == 2, rep


def test_no_git_2_31_only_flags(d):
    # --path-format=absolute needs git 2.31; fleet Pis on bullseye run 2.30
    for f in ("bin/anamnesis-sync", "bin/anamnesis-maint", "engine/doctor.py"):
        code = "\n".join(l for l in open(os.path.join(ROOT, f)).read().splitlines()
                         if not l.lstrip().startswith("#"))
        assert "--path-format" not in code, f


def test_keyword_only_by_choice_is_healthy_and_quiet(d):
    # ANAMNESIS_EMBED_BACKEND=none is a supported mode: no DEGRADED, no stderr noise
    hub, node = brain(d)
    assert sync(d, node, hub).returncode == 0
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\nANAMNESIS_HUB_REMOTE="{hub}"\n'
                'ANAMNESIS_EMBED_BACKEND="none"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d, ANAMNESIS_PYTHON=sys.executable)
    a = os.path.join(ROOT, "bin", "anamnesis")
    p = subprocess.run([a, "doctor", "--json"], env=env, capture_output=True, text=True, timeout=120)
    rep = json.loads(p.stdout)
    c = {x["id"]: x for x in rep["checks"]}
    assert c["semantic"]["status"] == "SKIPPED" and "keyword-only" in c["semantic"]["detail"], c["semantic"]
    assert rep["exit"] == 0, rep
    p = subprocess.run([a, "search", "alpha memory"], env=env, capture_output=True, text=True)
    assert "alpha" in p.stdout and p.stderr == "", (p.stdout, p.stderr)
    p = subprocess.run([a, "index"], env=env, capture_output=True, text=True)
    assert p.returncode == 0 and "keyword-only" in p.stdout, (p.returncode, p.stdout, p.stderr)
    assert not os.path.exists(os.path.join(node, ".index", "mem.db")), "keyword-only index created a db"
    envb = dict(env)
    with open(envf, "a") as f:
        f.write('ANAMNESIS_EMBED_BACKEND="None"\n')       # any case means the same
    rep = json.loads(subprocess.run([a, "doctor", "--json"], env=envb, capture_output=True, text=True).stdout)
    assert {x["id"]: x for x in rep["checks"]}["semantic"]["status"] == "SKIPPED", rep


# --- runner --------------------------------------------------------------

def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = skipped = 0
    for t in tests:
        with tempfile.TemporaryDirectory() as d:
            try:
                t(d)
                print(f"  PASS {t.__name__}")
                passed += 1
            except Skip as e:
                print(f"  SKIP {t.__name__}: {e}")
                skipped += 1
            except Exception as e:
                print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    # a skip is not a pass: it is reported apart and excluded from the passed count
    print(f"\n{passed}/{len(tests)} passed" + (f", {skipped} skipped" if skipped else ""))
    sys.exit(0 if passed + skipped == len(tests) else 1)


if __name__ == "__main__":
    main()
