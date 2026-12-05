#!/usr/bin/env python3
# Fleet sync-health: each node's two-way sync leaves a throttled heartbeat in
# the hub (.fleet/<node>); maint flags any node silent for 48h, and this node's
# own last good sync.
import os, sys, json, time, tempfile, subprocess

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "engine"))
import fleet

H = 3600


def test_heartbeat_written_then_throttled(d):
    assert fleet.heartbeat(d, "alpha", now=1000 * H, head="abc123")
    line = open(os.path.join(d, ".fleet", "alpha")).read()
    assert line.split()[0] == str(1000 * H) and "abc123" in line, line
    assert not fleet.heartbeat(d, "alpha", now=1000 * H + 5 * H), "rewrote inside 6h"
    assert fleet.heartbeat(d, "alpha", now=1000 * H + 7 * H)


def test_silent_node_warned(d):
    fleet.heartbeat(d, "alpha", now=1000 * H)
    fleet.heartbeat(d, "beta", now=1000 * H - 50 * H)
    warn, note = fleet.check(d, "alpha", now=1000 * H)
    assert any("beta" in w and "2d" in w for w in warn), warn
    assert not any("alpha" in w for w in warn), warn
    assert any("alpha" in n and "beta" in n for n in note), note


def test_own_sync_failing_warned(d):
    fleet.heartbeat(d, "alpha", now=1000 * H)
    ok = os.path.join(d, "ok")
    open(ok, "w").close()
    os.utime(ok, (1000 * H - 60 * H, 1000 * H - 60 * H))
    warn, _ = fleet.check(d, "alpha", now=1000 * H, ok_stamp=ok)
    assert any("this node" in w for w in warn), warn
    warn, _ = fleet.check(d, "alpha", now=1000 * H, ok_stamp=os.path.join(d, "never"))
    assert any("this node" in w and "never" in w for w in warn), warn


def test_no_fleet_dir_is_quiet(d):
    assert fleet.check(d, "alpha", now=1000 * H) == ([], [])


def test_heartbeat_not_a_memory(d):
    import mem_common
    fleet.heartbeat(d, "alpha", now=1000 * H)
    assert mem_common.memory_files(d) == []


def git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def test_sync_pushes_heartbeat_through_hub(d):
    hub = os.path.join(d, "hub.git")
    git(d, "init", "-q", "--bare", "-b", "main", hub)
    seed = os.path.join(d, "seed")
    git(d, "clone", "-q", hub, seed)
    open(os.path.join(seed, "a.md"), "w").write("---\nname: a\n---\nx\n")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "seed", "--allow-empty")
    git(seed, "add", "-A"); git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed2")
    git(seed, "push", "-q", "origin", "main")
    nodes = {}
    for n in ("alpha", "beta"):
        nodes[n] = os.path.join(d, n)
        git(d, "clone", "-q", hub, nodes[n])
        git(nodes[n], "config", "user.name", n); git(nodes[n], "config", "user.email", n + "@t")
    def sync(n):
        # config the way a real node has it: plain VAR= lines in an env file, run directly
        envf = os.path.join(d, n + ".env")
        with open(envf, "w") as f:
            f.write(f'ANAMNESIS_DIR="{nodes[n]}"\nANAMNESIS_NODE="{n}"\nANAMNESIS_HUB_REMOTE="{hub}"\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
        env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "state-" + n), HOME=d)
        p = subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync")], env=env, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return os.path.join(d, "state-" + n, "anamnesis", "sync-ok")
    ok = sync("alpha")
    assert os.path.exists(ok), "no local sync-ok stamp after a good sync"
    sync("beta")
    assert sorted(os.listdir(os.path.join(nodes["beta"], ".fleet"))) == ["alpha", "beta"]
    n_commits = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=nodes["beta"],
                               capture_output=True, text=True).stdout.strip()
    sync("beta")
    again = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=nodes["beta"],
                           capture_output=True, text=True).stdout.strip()
    assert n_commits == again, "a second sync inside 6h committed another heartbeat"


def test_failed_commit_is_not_a_good_sync(d):
    hub = os.path.join(d, "hub.git")
    git(d, "init", "-q", "--bare", "-b", "main", hub)
    node = os.path.join(d, "n")
    git(d, "clone", "-q", hub, node)
    git(node, "config", "user.name", "n"); git(node, "config", "user.email", "n@t")
    git(node, "commit", "-q", "--allow-empty", "-m", "seed"); git(node, "push", "-q", "origin", "main")
    hooks = os.path.join(node, ".git", "hooks", "pre-commit")
    with open(hooks, "w") as f:
        f.write("#!/bin/sh\nexit 1\n")
    os.chmod(hooks, 0o755)
    open(os.path.join(node, "x.md"), "w").write("edit\n")
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\nANAMNESIS_HUB_REMOTE="{hub}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d)
    subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync")], env=env, capture_output=True)
    assert not os.path.exists(os.path.join(d, "st", "anamnesis", "sync-ok")), "sync-ok touched with edits stuck"


def node_with_hub(d, origin_is_hub=True):
    hub = os.path.join(d, "hub.git")
    git(d, "init", "-q", "--bare", "-b", "main", hub)
    node = os.path.join(d, "n")
    git(d, "clone", "-q", hub, node)
    git(node, "config", "user.name", "n"); git(node, "config", "user.email", "n@t")
    git(node, "commit", "-q", "--allow-empty", "-m", "seed"); git(node, "push", "-q", "origin", "main")
    if not origin_is_hub:
        decoy = os.path.join(d, "decoy.git")
        git(d, "clone", "-q", "--bare", hub, decoy)
        git(node, "remote", "rename", "origin", "hub")
        git(node, "remote", "add", "origin", decoy)
        git(node, "fetch", "-q", "origin")
    return hub, node


def run_sync(d, node, hub_setting):
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\nANAMNESIS_HUB_REMOTE="{hub_setting}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d)
    return subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync")], env=env, capture_output=True, text=True)


def hub_files(hub):
    return subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=hub,
                          capture_output=True, text=True).stdout.split()


KEY = "AKIA" + "ABCDEFGHIJKLMNOP"   # split so this file never trips a scanner


def test_configured_hub_wins_over_origin(d):
    # origin points at a decoy: memory must go only to the configured hub
    hub, node = node_with_hub(d, origin_is_hub=False)
    open(os.path.join(node, "a.md"), "w").write("x\n")
    p = run_sync(d, node, hub)
    assert p.returncode == 0, p.stderr
    assert "a.md" in hub_files(hub), hub_files(hub)
    assert "a.md" not in hub_files(os.path.join(d, "decoy.git")), "synced to origin, not the hub"


def test_hub_by_remote_name(d):
    hub, node = node_with_hub(d, origin_is_hub=False)
    open(os.path.join(node, "a.md"), "w").write("x\n")
    assert run_sync(d, node, "hub").returncode == 0
    assert "a.md" in hub_files(hub)


def test_unknown_hub_refused(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "a.md"), "w").write("x\n")
    p = run_sync(d, node, os.path.join(d, "elsewhere.git"))
    assert p.returncode == 1 and "no remote points at" in p.stderr, p.stderr
    assert "a.md" not in hub_files(hub)


def test_only_memories_and_tracked_files_sync(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "tracked.py"), "w").write("v1\n")
    git(node, "add", "tracked.py"); git(node, "commit", "-qm", "track"); git(node, "push", "-q", "origin", "main")
    open(os.path.join(node, "tracked.py"), "w").write("v2\n")
    open(os.path.join(node, "m.md"), "w").write("x\n")
    os.makedirs(os.path.join(node, "sub"))
    open(os.path.join(node, "sub", "deep.md"), "w").write("x\n")
    open(os.path.join(node, "dump.db"), "w").write("stray\n")
    open(os.path.join(node, "creds.txt"), "w").write("stray\n")
    p = run_sync(d, node, hub)
    assert p.returncode == 0, p.stderr
    files = hub_files(hub)
    assert {"m.md", "sub/deep.md", "tracked.py"} <= set(files), files
    assert "dump.db" not in files and "creds.txt" not in files, files
    show = subprocess.run(["git", "show", "main:tracked.py"], cwd=hub, capture_output=True, text=True).stdout
    assert show == "v2\n", "edit to a tracked file not synced"


def test_secret_refused(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "ok.md"), "w").write("fine\n")
    open(os.path.join(node, "leak.md"), "w").write(f"key {KEY}\n")
    p = run_sync(d, node, hub)
    assert p.returncode == 1 and "leak.md" in p.stderr, p.stderr
    assert "leak.md" not in hub_files(hub) and "ok.md" not in hub_files(hub)
    assert os.path.exists(os.path.join(node, "leak.md")), "the file itself must be left alone"


def test_secret_in_hand_made_commit_refused(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "k.md"), "w").write(KEY + "\n")
    git(node, "add", "k.md"); git(node, "commit", "-qm", "oops")
    open(os.path.join(node, "k.md"), "w").write("redacted\n")   # still in the unpushed history
    p = run_sync(d, node, hub)
    assert p.returncode == 1 and "unpushed commit" in p.stderr, p.stderr
    assert "k.md" not in hub_files(hub)


def test_removing_a_pushed_secret_is_allowed(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "k.md"), "w").write(KEY + "\n")
    git(node, "add", "k.md"); git(node, "commit", "-qm", "oops"); git(node, "push", "-q", "origin", "main")
    open(os.path.join(node, "k.md"), "w").write("redacted\n")
    p = run_sync(d, node, hub)
    assert p.returncode == 0, p.stderr


def test_failed_pull_is_reported(d):
    import shutil
    hub, node = node_with_hub(d)
    shutil.rmtree(hub)
    p = run_sync(d, node, "origin")
    assert p.returncode == 1 and "pull" in p.stderr, (p.returncode, p.stderr)


def test_secret_found_in_a_huge_diff(d):
    # an early grep -q exit SIGPIPEs the writer; under pipefail that read as "clean"
    hub, node = node_with_hub(d)
    with open(os.path.join(node, "big.md"), "w") as f:
        f.write(KEY + "\n" + "filler line\n" * 300000)
    p = run_sync(d, node, hub)
    assert p.returncode == 1 and "big.md" in p.stderr, (p.returncode, p.stderr)
    assert "big.md" not in hub_files(hub)


def test_new_memory_syncs_without_fleet_dir(d):
    # with heartbeat broken (no python yaml, say), .fleet never appears
    hub, node = node_with_hub(d)
    open(os.path.join(node, "a.md"), "w").write("x\n")
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\nANAMNESIS_HUB_REMOTE="{hub}"\n')
    binp = os.path.join(d, "bin"); os.makedirs(binp)
    with open(os.path.join(binp, "python3"), "w") as f:
        f.write("#!/bin/sh\nexit 1\n")
    os.chmod(os.path.join(binp, "python3"), 0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d,
               PATH=binp + os.pathsep + os.environ["PATH"])
    p = subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync")], env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "a.md" in hub_files(hub), hub_files(hub)


def test_hyphenated_words_are_not_keys(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "desk.md"), "w").write(
        "[[desk-setup-standing-desk-ergonomics-and-monitor-arm]] and task-runner-migration-notes-for-schema-v2\n")
    p = run_sync(d, node, hub)
    assert p.returncode == 0, p.stderr
    assert "desk.md" in hub_files(hub)


def test_api_key_still_caught(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "k.md"), "w").write("token: sk-" + "ant-" + "a1B2" * 10 + "\n")
    assert run_sync(d, node, hub).returncode == 1


def test_renamed_file_with_key_refused_before_commit(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "old.md"), "w").write("notes\n" * 20)
    git(node, "add", "old.md"); git(node, "commit", "-qm", "o"); git(node, "push", "-q", "origin", "main")
    git(node, "mv", "old.md", "new.md")
    with open(os.path.join(node, "new.md"), "a") as f:
        f.write(KEY + "\n")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=node, capture_output=True, text=True).stdout
    p = run_sync(d, node, hub)
    assert p.returncode == 1 and "new.md" in p.stderr, p.stderr
    after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=node, capture_output=True, text=True).stdout
    assert head == after, "the key was committed before being caught"


def test_first_node_seeds_an_empty_hub(d):
    hub = os.path.join(d, "hub.git")
    git(d, "init", "-q", "--bare", "-b", "main", hub)
    node = os.path.join(d, "n")
    git(d, "clone", "-q", hub, node)
    git(node, "config", "user.name", "n"); git(node, "config", "user.email", "n@t")
    open(os.path.join(node, "a.md"), "w").write("x\n")
    p = run_sync(d, node, hub)
    assert p.returncode == 0, p.stderr
    assert "a.md" in hub_files(hub), hub_files(hub)


def test_key_added_then_removed_in_unpushed_history_refused(d):
    # net diff is clean, but the push would publish commit A with the key in it
    hub, node = node_with_hub(d)
    open(os.path.join(node, "k.md"), "w").write(KEY + "\n")
    git(node, "add", "k.md"); git(node, "commit", "-qm", "A: oops")
    open(os.path.join(node, "k.md"), "w").write("clean\n")
    git(node, "commit", "-qam", "B: remove it")
    p = run_sync(d, node, hub)
    assert p.returncode == 1 and "unpushed commit" in p.stderr, p.stderr
    assert "k.md" not in hub_files(hub)


def failing_git(d, when):
    # a git that fails only for the scan's own command
    real = subprocess.run(["sh", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    binp = os.path.join(d, "fakebin"); os.makedirs(binp, exist_ok=True)
    with open(os.path.join(binp, "git"), "w") as f:
        f.write(f'#!/bin/sh\ncase "$*" in {when}) exit 1 ;; esac\nexec {real} "$@"\n')
    os.chmod(os.path.join(binp, "git"), 0o755)
    return binp


def run_sync_env(d, node, hub, **extra):
    envf = os.path.join(d, "n.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node}"\nANAMNESIS_NODE="n"\nANAMNESIS_HUB_REMOTE="{hub}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d, **extra)
    return subprocess.run([os.path.join(ROOT, "bin", "anamnesis-sync")], env=env, capture_output=True, text=True)


def test_failed_staged_scan_is_not_clean(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "a.md"), "w").write("fine\n")
    binp = failing_git(d, '"diff --cached -U0 "*')
    p = run_sync_env(d, node, hub, PATH=binp + os.pathsep + os.environ["PATH"])
    assert p.returncode == 1 and "scan failed" in p.stderr, p.stderr
    assert "a.md" not in hub_files(hub)


def test_failed_history_scan_is_not_clean(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "a.md"), "w").write("fine\n")
    git(node, "add", "a.md"); git(node, "commit", "-qm", "hand-made")
    binp = failing_git(d, '"log -p "*')
    p = run_sync_env(d, node, hub, PATH=binp + os.pathsep + os.environ["PATH"])
    assert p.returncode == 1 and "scan" in p.stderr and "failed" in p.stderr, p.stderr
    assert "a.md" not in hub_files(hub)


def test_concurrent_sync_waits_then_reports(d):
    hub, node = node_with_hub(d)
    lock = os.path.join(node, ".git", "anamnesis-sync.lock")
    holder = subprocess.Popen(["flock", "-o", lock, "sleep", "30"])   # -o: sleep doesn't hold it
    try:
        time.sleep(0.3)
        p = run_sync_env(d, node, hub, ANAMNESIS_SYNC_LOCK_WAIT="1")
        assert p.returncode == 1 and "another sync" in p.stderr, p.stderr
    finally:
        holder.kill(); holder.wait()
    t = time.time()
    assert run_sync_env(d, node, hub, ANAMNESIS_SYNC_LOCK_WAIT="2").returncode == 0
    assert time.time() - t < 2, "lock still held after its holder died"


def test_lock_not_leaked_to_long_lived_children(d):
    # a git hook that leaves a daemon behind stands in for ssh ControlPersist / gc --auto
    hub, node = node_with_hub(d)
    hook = os.path.join(node, ".git", "hooks", "post-commit")
    with open(hook, "w") as f:
        f.write(f"#!/bin/sh\nsleep 30 >/dev/null 2>&1 &\necho $! >>{os.path.join(d, 'daemons')}\n")
    os.chmod(hook, 0o755)
    open(os.path.join(node, "a.md"), "w").write("x\n")
    try:
        assert run_sync_env(d, node, hub).returncode == 0
        open(os.path.join(node, "b.md"), "w").write("y\n")
        p = run_sync_env(d, node, hub, ANAMNESIS_SYNC_LOCK_WAIT="2")
        assert p.returncode == 0, "lock held by a child that outlived the sync: " + p.stderr
    finally:
        # by pid, never pkill -f: a pattern also matches whatever shell ran the tests
        for pid in open(os.path.join(d, "daemons")).read().split():
            try:
                os.kill(int(pid), 9)
            except ProcessLookupError:
                pass


def test_bad_lock_wait_is_not_reported_as_contention(d):
    hub, node = node_with_hub(d)
    p = run_sync_env(d, node, hub, ANAMNESIS_SYNC_LOCK_WAIT="abc")
    assert p.returncode == 1 and "flock failed" in p.stderr and "another sync" not in p.stderr, p.stderr


def test_secret_in_non_ascii_filename_refused_before_commit(d):
    hub, node = node_with_hub(d)
    open(os.path.join(node, "café.md"), "w").write(KEY + "\n")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=node, capture_output=True, text=True).stdout
    p = run_sync_env(d, node, hub)
    assert p.returncode == 1 and "refusing to commit" in p.stderr, p.stderr
    after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=node, capture_output=True, text=True).stdout
    assert head == after, "key committed locally before being caught"


def test_linked_worktree_shares_the_lock_and_syncs(d):
    hub, node = node_with_hub(d)
    wt = os.path.join(d, "wt")
    git(node, "worktree", "add", "-q", "-b", "side", wt)
    lock = os.path.join(node, ".git", "anamnesis-sync.lock")    # the common dir's lock
    holder = subprocess.Popen(["flock", "-o", lock, "sleep", "30"])
    try:
        time.sleep(0.3)
        p = run_sync_env(d, wt, hub, ANAMNESIS_SYNC_LOCK_WAIT="1", ANAMNESIS_HUB_BRANCH="main")
        assert p.returncode == 1 and "another sync" in p.stderr, "worktree took its own lock: " + p.stderr
    finally:
        holder.kill(); holder.wait()
    p = run_sync_env(d, node, hub)
    assert p.returncode == 0, p.stderr


def stub_embedder():
    import http.server, threading
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"embedding": [0.1] * 8}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def run_maint(d, node_dir, url):
    envf = os.path.join(d, "m.env")
    with open(envf, "w") as f:
        f.write(f'ANAMNESIS_DIR="{node_dir}"\nANAMNESIS_NODE="beta"\nANAMNESIS_INDEX_NODE="alpha"\n'
                f'ANAMNESIS_EMBED_BACKEND="ollama"\nANAMNESIS_OLLAMA_URL="{url}"\n'
                f'ANAMNESIS_OLLAMA_GEN_URL="http://127.0.0.1:9/none"\nANAMNESIS_PYTHON="{sys.executable}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV=envf, XDG_STATE_HOME=os.path.join(d, "st"), HOME=d)
    p = subprocess.run([os.path.join(ROOT, "bin", "anamnesis-maint")], env=env, capture_output=True,
                       text=True, timeout=120)
    report = os.path.join(node_dir, "_maint.md")
    assert p.returncode == 0 and os.path.exists(report), (p.returncode, p.stderr)
    return open(report).read()


def test_every_node_reembeds_but_only_index_node_writes_index(d):
    import sqlite3
    node_dir = os.path.join(d, "beta"); os.makedirs(node_dir)
    for n in ("one", "two"):
        with open(os.path.join(node_dir, n + ".md"), "w") as f:
            f.write(f"---\nname: {n}\ndescription: memory {n} description long enough\nmetadata:\n  type: project\n---\nbody\n")
    srv = stub_embedder()
    try:
        run_maint(d, node_dir, f"http://127.0.0.1:{srv.server_port}/api/embeddings")
    finally:
        srv.shutdown()
    con = sqlite3.connect(os.path.join(node_dir, ".index", "mem.db"))
    assert con.execute("SELECT count(*) FROM mem").fetchone()[0] == 2, "non-index node did not re-embed"
    assert not os.path.exists(os.path.join(node_dir, "INDEX.md")), "non-index node wrote the committed INDEX.md"


def test_dead_backend_says_so(d):
    node_dir = os.path.join(d, "beta"); os.makedirs(node_dir)
    with open(os.path.join(node_dir, "one.md"), "w") as f:
        f.write("---\nname: one\ndescription: memory one description long enough\nmetadata:\n  type: project\n---\nbody\n")
    report = run_maint(d, node_dir, "http://127.0.0.1:9/none")
    assert "embeddings not refreshed" in report and "URLError" in report, report


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        with tempfile.TemporaryDirectory() as d:
            try:
                t(d)
                print(f"  PASS {t.__name__}")
                passed += 1
            except Exception as e:
                print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{passed}/{len(tests)} passed")
    sys.exit(0 if passed == len(tests) else 1)


if __name__ == "__main__":
    main()
