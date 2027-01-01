#!/usr/bin/env python3
# anamnesisd + semantic prompt recall. A stub fastembed package stands in for the
# model (deterministic vectors, no download), so the real daemon, socket, peer
# check and hook all run without the 900 MB model.
import os, sys, json, time, signal, sqlite3, tempfile, subprocess
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
DIM = 16

STUB = '''
import hashlib, numpy as np
class TextEmbedding:
    def __init__(self, model, cache_dir=None, enable_cpu_mem_arena=True):
        self.model, self.arena = model, enable_cpu_mem_arena
    def embed(self, texts):
        for t in texts:
            v = np.zeros(%d, dtype=np.float32)
            for w in t.lower().split():
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) %% %d] += 1
            yield v + 0.01
''' % (DIM, DIM)


def vec(text):
    ns = {}
    exec(STUB, ns)
    return next(ns["TextEmbedding"]("m").embed([text]))


def setup(d):
    stub = os.path.join(d, "stub", "fastembed")
    os.makedirs(stub)
    with open(os.path.join(stub, "__init__.py"), "w") as f:
        f.write(STUB)
    run = os.path.join(d, "run")
    os.makedirs(run, mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(PYTHONPATH=os.path.join(d, "stub") + os.pathsep + ENGINE, XDG_RUNTIME_DIR=run,
               ANAMNESIS_EMBED_BACKEND="fastembed", ANAMNESIS_FASTEMBED_MODEL="stub-model",
               ANAMNESIS_ENV="/nonexistent", HOME=d)
    return env, run


def start(env):
    p = subprocess.Popen([sys.executable, os.path.join(ENGINE, "anamnesisd.py"), "serve"], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    sock = os.path.join(env["XDG_RUNTIME_DIR"], "anamnesis", "embed.sock")
    for _ in range(100):
        if os.path.exists(sock) or p.poll() is not None:
            break
        time.sleep(0.05)
    return p


def client(env, code):
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


Q = "import anamnesisd; v = anamnesisd.query_vec('hello world'); print('none' if v is None else len(v))"


def test_serves_query_vectors_and_stops_cleanly(d):
    env, run = setup(d)
    p = start(env)
    try:
        assert client(env, Q) == str(DIM)
        sock = os.path.join(run, "anamnesis", "embed.sock")
        assert oct(os.stat(sock).st_mode & 0o777) == "0o700", oct(os.stat(sock).st_mode)
    finally:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)
    assert not os.path.exists(os.path.join(run, "anamnesis", "embed.sock")), "socket left behind"
    assert client(env, Q) == "none"                     # down: the client gives up, no exception


def test_model_loads_without_the_buffer_arena(d):
    env, _ = setup(d)
    assert client(env, "import embed as E; E.embed('x'); print(E._fe.arena)") == "False"


def test_serves_without_malloc_trim(d):
    env, _ = setup(d)                                   # musl and macOS have no malloc_trim
    code = ("import ctypes, anamnesisd\n"
            "class NoTrim:\n"
            "    def __init__(self, *a): pass\n"
            "ctypes.CDLL = NoTrim\n"
            "anamnesisd._trim(); print('ok')")
    assert client(env, code) == "ok"


def test_recall_imports_without_ctypes(d):
    env, _ = setup(d)                                   # a Python built without libffi has none
    code = "import sys; sys.modules['ctypes'] = None; import anamnesisd; anamnesisd._trim(); print('ok')"
    assert client(env, code) == "ok"


SEARCH = ("import anamnesisd, search\n"
          "calls = []\n"
          "anamnesisd.query_vec = lambda *a, **k: calls.append(1)\n"
          "search.default_embed = lambda t: [1.0] * %d\n"
          "r = search.rankings('router login', search.connect(), search.default_embed, search.MEMORY_DIR)[2]\n"
          "print(len(calls), len(r))" % DIM)


def test_search_asks_the_helper_only_with_fastembed(d):
    R, m, db, files = corpus(d)
    env, _ = setup(d)
    env["ANAMNESIS_DIR"] = m
    assert client(env, SEARCH) == "1 2"                 # helper down: embeds in process
    env["ANAMNESIS_EMBED_BACKEND"] = "ollama"           # no helper there: asking would embed twice
    assert client(env, SEARCH) == "0 2"


def test_bad_helper_setting_does_not_break_search(d):
    R, m, db, files = corpus(d)
    env, _ = setup(d)
    env.update(ANAMNESIS_DIR=m, ANAMNESIS_DAEMON_IDLE="3h")
    code = "import search; print(len(search.rankings('router login', search.connect(), memdir=search.MEMORY_DIR)[2]))"
    assert client(env, code) in ("1", "2")              # keyword ranking at least


def test_one_per_user(d):
    env, _ = setup(d)
    p = start(env)
    try:
        q = subprocess.run([sys.executable, os.path.join(ENGINE, "anamnesisd.py"), "serve"], env=env,
                           capture_output=True, timeout=20)
        assert q.returncode == 0, q.stderr              # second instance exits at once
        assert p.poll() is None and client(env, Q) == str(DIM)
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_other_model_config_is_not_answered(d):
    env, _ = setup(d)
    p = start(env)
    try:
        other = dict(env, ANAMNESIS_FASTEMBED_MODEL="another-model")
        assert client(other, Q) == "none"
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_refuses_a_shared_runtime_dir(d):
    env, run = setup(d)
    os.makedirs(os.path.join(run, "anamnesis"), mode=0o755)
    os.chmod(os.path.join(run, "anamnesis"), 0o755)
    p = start(env)
    p.wait(timeout=20)
    assert p.returncode != 0 and b"not a private directory" in p.stderr.read(), "served from a shared dir"
    assert client(env, Q) == "none"


def test_status_reports_up_and_down(d):
    env, _ = setup(d)
    a = os.path.join(ROOT, "bin", "anamnesis")
    assert subprocess.run([a, "daemon", "status"], env=env, capture_output=True).returncode == 1
    p = start(env)
    try:
        r = subprocess.run([a, "daemon", "status"], env=env, capture_output=True, text=True)
        assert r.returncode == 0 and " up " in r.stdout, r.stdout
    finally:
        p.terminate()
        p.wait(timeout=10)


# --- the recall gate ------------------------------------------------------------

def corpus(d):
    sys.path.insert(0, ENGINE)
    import recall as R
    m = os.path.join(d, "mem")
    os.makedirs(os.path.join(m, ".index"))
    mems = {"aunt_note": "the relative who passed away last summer",
            "router_note": "gateway box login uses an old key type",
            "core_note": "linked from core so already in context"}
    for stem, body in mems.items():
        with open(os.path.join(m, stem + ".md"), "w") as f:
            f.write(f"---\nname: {stem}\ndescription: {body}\ntype: user\n---\n\n{body}\n")
    with open(os.path.join(m, "MEMORY.md"), "w") as f:
        f.write("- [[core_note]]\n")
    db = os.path.join(m, ".index", "mem.db")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE mem (path TEXT PRIMARY KEY, name TEXT, type TEXT, description TEXT, sha TEXT, embedding BLOB)")
    for stem, body in mems.items():
        con.execute("INSERT INTO mem VALUES (?,?,?,?,?,?)", (os.path.join(m, stem + ".md"), stem, "user", body, "",
                                                             vec(body).tobytes()))
    con.commit()
    con.close()
    files = R.load_corpus(m, os.path.join(d, "cache.json"))
    return R, m, db, files


def test_gate_question_shaped_floor_core_and_dims(d):
    R, m, db, files = corpus(d)
    core = R.core_names(m)
    exact = lambda t: vec("the relative who passed away last summer")
    hit = R.semantic_hit("what happened to my relative", files, core, db, exact)
    assert hit and hit[1] == "aunt_note" and hit[0] > 0.99, hit
    assert R.semantic_hit("yes go ahead with it", files, core, db, exact) is None, "chit-chat must skip"
    assert R.semantic_hit("ok do it?", files, core, db, exact) is not None, "a '?' counts as a question"
    to_core = lambda t: vec("linked from core so already in context")
    h = R.semantic_hit("what is in core", files, core, db, to_core)
    assert h is None or h[1] != "core_note", h          # CORE-linked: never injected
    far = lambda t: -vec("the relative who passed away last summer")
    assert R.semantic_hit("what is this", files, core, db, far) is None, "below the floor"
    assert R.semantic_hit("what is this", files, core, db, lambda t: np.ones(DIM + 1)) is None, "other dims"
    assert R.semantic_hit("what is this", files, core, db, lambda t: None) is None, "helper down"
    os.environ["ANAMNESIS_RECALL_SEMANTIC"] = "0"
    try:
        assert R.semantic_hit("what happened to my relative", files, core, db, exact) is None, "opt-out"
    finally:
        del os.environ["ANAMNESIS_RECALL_SEMANTIC"]


def test_recall_hits_adds_one_semantic_hit_after_keyword(d):
    R, m, db, files = corpus(d)
    exact = lambda t: vec("gateway box login uses an old key type")
    hits = R.recall_hits("how do I get into the router", files, R.core_names(m), db, exact, floor=1000.0)
    assert [h[1] for h in hits] == ["router_note"], hits      # keyword found nothing; meaning did


def test_hook_end_to_end_with_daemon(d):
    env, run = setup(d)
    R, m, db, files = corpus(d)
    p = start(env)
    try:
        envh = dict(env, ANAMNESIS_DIR=m, ANAMNESIS_PYTHON=sys.executable, ANAMNESIS_RECALL_FLOOR="1000",
                    ANAMNESIS_RECALL_SEM_FLOOR="0.5", ANAMNESIS_RECALL_STATE=os.path.join(d, "seen"))
        hook = os.path.join(ROOT, "hooks", "prompt-recall.sh")
        out = subprocess.run([hook], input=json.dumps({"prompt": "who passed away last summer",
                                                       "session_id": "t"}),
                             env=envh, capture_output=True, text=True, timeout=30).stdout
        assert "aunt_note" in out, out
        out = subprocess.run([hook], input=json.dumps({"prompt": "yes merge it", "session_id": "t2"}),
                             env=envh, capture_output=True, text=True, timeout=30).stdout
        assert out == "", out
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_long_and_unicode_prompts_still_embed(d):
    env, _ = setup(d)
    p = start(env)
    try:
        code = "import anamnesisd; v = anamnesisd.query_vec('what ' + 'é' * 5000 + ' x' * 4000); print('none' if v is None else len(v))"
        assert client(env, code) == str(DIM)
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_refuses_a_shared_parent_runtime_dir(d):
    env, run = setup(d)
    os.chmod(run, 0o755)                     # the base itself is enterable by others
    p = start(env)
    p.wait(timeout=20)
    assert p.returncode != 0 and b"not a private directory" in p.stderr.read()
    assert client(env, Q) == "none"


def test_semantic_failure_keeps_keyword_hits(d):
    R, m, db, files = corpus(d)
    con = sqlite3.connect(db)
    con.execute("UPDATE mem SET embedding=? WHERE path=?", (np.ones(DIM + 3, dtype=np.float32).tobytes(),
                                                           os.path.join(m, "aunt_note.md")))
    con.commit(); con.close()                # mixed dims among live rows: np.stack raises
    hits = R.recall_hits("what about the gateway box login key", files, R.core_names(m), db,
                         lambda t: vec("gateway"), floor=0.1)
    assert "router_note" in [h[1] for h in hits], hits
    def boom(t):
        raise RuntimeError("semantic step blew up")
    hits = R.recall_hits("what about the gateway box login key", files, R.core_names(m), db, boom, floor=0.1)
    assert "router_note" in [h[1] for h in hits], hits


def test_index_fingerprint_guards_mixing(d):
    R, m, db, files = corpus(d)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO meta VALUES ('fingerprint', 'ollama:some-other-model')")
    con.commit(); con.close()
    exact = lambda t: vec("the relative who passed away last summer")
    assert R.semantic_hit("what happened to my relative", files, R.core_names(m), db, exact) is None
    env, _ = setup(d)
    env.update(ANAMNESIS_DIR=m)
    code = ("import indexer, sys\n"
            "con = indexer.connect(indexer.DB_PATH)\n"
            "n = indexer.reindex(con)\n"
            "print(n, con.execute('select count(*) from mem').fetchone()[0], indexer.index_fingerprint(con))")
    out = client(env, code)
    assert out.split()[0] == "0" and out.split()[2] == "ollama:some-other-model", out   # refused, untouched
    code2 = code.replace("indexer.reindex(con)", "indexer.reindex(con, rebuild=True)")
    out = client(env, code2)
    assert out.split()[2] == "fastembed:stub-model" and out.split()[1] == "3", out        # rebuilt, restamped


def test_failed_rebuild_keeps_the_usable_index(d):
    sys.path.insert(0, ENGINE)
    R, m, db, files = corpus(d)
    import indexer
    con = sqlite3.connect(db)
    before = con.execute("SELECT count(*) FROM mem").fetchone()[0]
    calls = []
    def flaky(t):
        calls.append(t)
        if len(calls) > 1:
            raise RuntimeError("backend died")
        return vec(t)
    n = indexer.reindex(con, m, embed_fn=flaky, rebuild=True)
    assert n == 0 and con.execute("SELECT count(*) FROM mem").fetchone()[0] == before


def test_prompt_hook_restarts_an_idled_out_helper(d):
    env, run = setup(d)
    R, m, db, files = corpus(d)
    envh = dict(env, ANAMNESIS_DIR=m, ANAMNESIS_PYTHON=sys.executable, ANAMNESIS_RECALL_STATE=os.path.join(d, "seen"))
    subprocess.run([os.path.join(ROOT, "hooks", "prompt-recall.sh")], input='{"prompt":"hi","session_id":"t"}',
                   env=envh, capture_output=True, text=True, timeout=30)
    sock = os.path.join(run, "anamnesis", "embed.sock")
    for _ in range(100):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    try:
        assert os.path.exists(sock), "hook did not start the helper"
    finally:
        subprocess.run([sys.executable, os.path.join(ENGINE, "anamnesisd.py"), "stop"], env=env, capture_output=True)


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
