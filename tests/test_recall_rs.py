#!/usr/bin/env python3
# The Rust fast path must answer exactly as engine/recall.py, or step aside.
# Needs a build (anamnesis build-recall); without one the whole file is skipped.
import os, sys, json, time, socket, sqlite3, shutil, tempfile, subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_recall as T
import test_daemon as D

ROOT = D.ROOT
BIN = os.environ.get("ANAMNESIS_RECALL_BIN") or os.path.join(ROOT, "bin", "anamnesis-recall")
PY = [sys.executable, os.path.join(ROOT, "engine", "recall.py")]


def run(cmd, d, prompt, state, session="s1", **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_DIR=d, ANAMNESIS_RECALL_STATE=os.path.join(d, state), ANAMNESIS_RECALL_FLOOR="1",
               ANAMNESIS_EMBED_BACKEND="none", **extra)
    raw = prompt if isinstance(prompt, bytes) else json.dumps({"prompt": prompt, "session_id": session}).encode()
    p = subprocess.run(cmd, input=raw, capture_output=True, env=env, timeout=20)
    out = json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout.strip() else ""
    return p.returncode, out


def same(d, prompt, **extra):
    _, py = run(PY, d, prompt, "py", **extra)       # first: it writes the cache Rust reads
    rc, rs = run([BIN], d, prompt, "rs", **extra)
    assert rc == 0 and rs == py, f"{prompt!r}: rc={rc}\n--- python\n{py}\n--- rust\n{rs}"
    return py


def test_same_answers(d):
    T.corpus(d)
    T.write(d, "web_note", "pasted page about brake pedal fluid", body="brake brake fluid é ﬁ")
    with open(os.path.join(d, "web_note.md")) as f:
        text = f.read()
    with open(os.path.join(d, "web_note.md"), "w") as f:
        f.write(text.replace("metadata:", "source: external\nmetadata:"))
    with open(os.path.join(d, "MEMORY.md"), "w") as f:
        f.write("- [[garden]] and [[not a slug]]")
    assert "external source" in same(d, "brake pedal fluid on the minivan")
    for i, q in enumerate(["the minivan brake pedal master cylinder", "Biscuit?", "tomato garden watering", "ok do it",
                           "", "/done", "schema-udev RULES reload", "K\u212av\u0130 brake pedal", "brake " * 4000]):
        same(d, q, session=f"q{i}")


def test_not_offered_twice_until_edited(d):
    T.corpus(d)
    assert "van_brakes" in same(d, "minivan brake pedal")
    assert "van_brakes" not in same(d, "minivan brake pedal")
    T.write(d, "van_brakes", "2000 Minivan brake pedal: fixed, was the booster")
    assert "booster" in same(d, "minivan brake pedal")


def test_steps_aside_when_the_cache_is_not_current(d):
    T.corpus(d)
    q = "minivan brake pedal"
    assert run([BIN], d, q, "rs") == (3, ""), "no cache yet"
    run(PY, d, q, "py")
    assert run([BIN], d, q, "rs")[0] == 0
    T.write(d, "garden", "changed")
    assert run([BIN], d, q, "rs") == (3, ""), "a file changed"
    run(PY, d, q, "py")
    T.write(d, "extra", "a new one")
    assert run([BIN], d, q, "rs") == (3, ""), "a file appeared"
    run(PY, d, q, "py")
    os.unlink(os.path.join(d, "extra.md"))
    assert run([BIN], d, q, "rs") == (3, ""), "a file went away"
    run(PY, d, q, "py")
    cache = os.path.join(d, ".index", "recall-cache.json")
    with open(cache) as f:
        c = json.load(f)
    c["v"] += 1
    with open(cache, "w") as f:
        json.dump(c, f)
    assert run([BIN], d, q, "rs") == (3, ""), "another cache version"


def test_steps_aside_on_odd_input_and_ollama(d):
    T.corpus(d)
    run(PY, d, "x", "py")
    for raw in (b"", b"not json", b"[]", b'{"prompt": null}', b'{"prompt": "brake pedal", "session_id": 5}', b"\xff"):
        assert run([BIN], d, raw, "rs") == (3, ""), raw
    os.makedirs(os.path.join(d, ".index"), exist_ok=True)
    sqlite3.connect(os.path.join(d, ".index", "mem.db")).close()
    with_ollama = {**os.environ, "ANAMNESIS_DIR": d, "ANAMNESIS_EMBED_BACKEND": "ollama"}
    p = subprocess.run([BIN], input=b'{"prompt": "what about brakes?", "session_id": "o"}', env=with_ollama,
                       capture_output=True)
    assert p.returncode == 3 and not p.stdout


def test_core_links_read_as_python_reads_them(d):
    T.corpus(d)
    q = "minivan brake pedal"
    for i, (core, offered) in enumerate([("[[[van_brakes]]]", False), ("[[van_brakes]", True), ("x][[van_brakes]]]y", False),
                                         ("[[a b]] [[ [[van_brakes]]", False), ("[[]] [[van brakes]]", True)]):
        with open(os.path.join(d, "MEMORY.md"), "w") as f:
            f.write(core)
        assert ("van_brakes" in same(d, q, session=f"c{i}")) == offered, core
    with open(os.path.join(d, "MEMORY.md"), "wb") as f:
        f.write(b"[[van_brakes]] \xff")
    assert run(PY, d, q, "py", session="bad")[1] == ""
    assert run([BIN], d, q, "rs", session="bad") == (3, ""), "unreadable is not the same as empty"


def test_stuck_helper_does_not_block(d):
    R, m, db, files = D.corpus(d)
    env, rt = D.setup(d)
    env.update(ANAMNESIS_DIR=m, ANAMNESIS_RECALL_STATE=os.path.join(d, "seen"), ANAMNESIS_RECALL_FLOOR="0.1")
    os.makedirs(os.path.join(rt, "anamnesis"), mode=0o700)
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(os.path.join(rt, "anamnesis", "embed.sock"))
    srv.listen(0)                                       # never accepts
    clients = []
    for _ in range(3):
        c = socket.socket(socket.AF_UNIX)
        c.setblocking(False)
        try:
            c.connect(srv.getsockname())
        except BlockingIOError:
            pass
        clients.append(c)
    data = json.dumps({"prompt": "what about the gateway box login key", "session_id": "t"})
    subprocess.run(PY, input=data, text=True, env=dict(env, ANAMNESIS_RECALL_STATE=d), capture_output=True)
    t = time.time()
    p = subprocess.run([BIN], input=data, text=True, env=env, capture_output=True, timeout=10)
    assert p.returncode == 0 and "router_note" in p.stdout, "keyword hits lost"
    assert time.time() - t < 0.8, time.time() - t


def test_hook_gives_up_on_a_stdin_that_stays_open(d):
    p = subprocess.Popen([os.path.join(ROOT, "hooks", "prompt-recall.sh")], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, env=dict(os.environ, ANAMNESIS_ENV="/nonexistent", HOME=d))
    try:
        assert p.wait(timeout=6) == 0
    finally:
        p.kill()
        p.stdin.close()
        p.stdout.close()


def semantic_pair(d, prompt, **extra):
    R, m, db, files = D.corpus(d)
    env, _ = D.setup(d)
    env.update(ANAMNESIS_DIR=m, ANAMNESIS_RECALL_FLOOR="1000", ANAMNESIS_RECALL_SEM_FLOOR="0.5",
               ANAMNESIS_RECALL_SEM_TIMEOUT="5", **extra)
    p = D.start(env)
    try:
        out = []
        for cmd, st in ((PY, "py"), ([BIN], "rs")):
            r = subprocess.run(cmd, input=json.dumps({"prompt": prompt, "session_id": "t"}), text=True,
                               env=dict(env, ANAMNESIS_RECALL_STATE=os.path.join(d, st)), capture_output=True)
            assert r.returncode == 0, r.returncode
            out.append(r.stdout.strip() and json.loads(r.stdout))
        assert out[0] == out[1], out
        return json.dumps(out[0])
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_same_semantic_hit(d):
    assert "aunt_note" in semantic_pair(d, "who passed away last summer")


def test_same_semantic_hit_on_a_long_unicode_prompt(d):
    semantic_pair(d, "what " + "é" * 5000 + " summer" * 500)


def test_core_links_and_chat_get_no_semantic_hit(d):
    assert "core_note" not in semantic_pair(d, "what is linked from core so already in context")


def test_hook_uses_the_binary_only_when_newer_than_its_sources(d):
    T.corpus(d)
    # a copy of the tree, so file times can be set freely
    tree = os.path.join(d, "tree")
    for sub in ("engine", "hooks", "recall-rs/src"):
        shutil.copytree(os.path.join(ROOT, sub), os.path.join(tree, sub))
    sources = ["engine/recall.py", "engine/mem_common.py", "engine/anamnesisd.py", "engine/embed.py",
               "recall-rs/src/main.rs", "recall-rs/src/semantic.rs"]
    base = time.time() - 1000
    for f in sources:
        os.utime(os.path.join(tree, f), (base, base))
    fake = os.path.join(d, "fake")
    env = dict(os.environ, ANAMNESIS_ENV="/nonexistent", HOME=d, ANAMNESIS_DIR=d, ANAMNESIS_RECALL_BIN=fake,
               ANAMNESIS_PYTHON=sys.executable, ANAMNESIS_RECALL_FLOOR="1", ANAMNESIS_EMBED_BACKEND="none")

    def hook(script, age, session):
        with open(fake, "w") as f:
            f.write(f"#!/bin/sh\n{script}\n")
        os.chmod(fake, 0o755)
        t = base + age
        os.utime(fake, (t, t))
        p = subprocess.run([os.path.join(tree, "hooks", "prompt-recall.sh")], env=env, capture_output=True, text=True,
                           input=json.dumps({"prompt": "minivan brake pedal", "session_id": session}), timeout=20)
        assert p.returncode == 0
        return p.stdout
    assert hook("echo FAST", 60, "a") == "FAST\n"
    for i, f in enumerate(sources):                             # built before one of them changed
        os.utime(os.path.join(tree, f), (base + 90, base + 90))
        assert "van_brakes" in hook("echo FAST", 60, f"b{i}"), f
        os.utime(os.path.join(tree, f), (base, base))
    out = hook("echo PARTIAL; exit 3", 60, "c")
    assert "van_brakes" in out and "PARTIAL" not in out
    assert hook("exit 0", 60, "e") == ""                        # "nothing to say" is an answer
    t = time.time()
    assert "van_brakes" in hook("sleep 9", 60, "f") and time.time() - t < 5


def main():
    if not os.access(BIN, os.X_OK):
        print("  SKIP not built (anamnesis build-recall)\n\n0/0 passed")
        return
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
