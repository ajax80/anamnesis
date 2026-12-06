#!/usr/bin/env python3
import os, sys, json, tempfile, subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A = os.path.join(ROOT, "bin", "anamnesis")

MEMS = {
    "pet_cat": ("Biscuit the cat", "Biscuit is the orange cat; buried under the oak by the shed"),
    "pet_old": ("Old cat note", "Biscuit was buried by the fence (wrong, corrected later)"),
    "host_box": ("Workstation", "The workstation runs Fedora with a GTX card"),
}


def brain(d):
    m = os.path.join(d, "mem")
    os.makedirs(m)
    for stem, (desc, body) in MEMS.items():
        with open(os.path.join(m, stem + ".md"), "w") as f:
            f.write(f"---\nname: {stem}\ndescription: {desc}\ntype: user\n---\n\n{body}\n")
    q = os.path.join(d, "q.jsonl")
    with open(q, "w") as f:
        f.write("# comment lines are skipped\n")
        for row in [{"id": "a", "set": "s1", "query": "where is biscuit buried", "relevant": ["pet_cat"], "stale": ["pet_old"]},
                    {"id": "b", "set": "s1", "query": "what is my mothers name", "relevant": []},
                    {"id": "c", "set": "s2", "query": "workstation gpu", "relevant": ["host_box"]}]:
            f.write(json.dumps(row) + "\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAMNESIS")}
    env.update(ANAMNESIS_ENV="/nonexistent", ANAMNESIS_DIR=m, ANAMNESIS_EMBED_BACKEND="none",
               ANAMNESIS_RECALL_FLOOR="0.1", HOME=d, ANAMNESIS_PYTHON=sys.executable)
    return m, q, env


def bench(q, env, *a):
    p = subprocess.run([A, "bench", q, "--json", *a], env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout), p.stderr


def test_scores_and_abstains(d):
    m, q, env = brain(d)
    rep, err = bench(q, env)
    assert err == "", err                                   # keyword-only: no backend noise
    assert set(rep["summary"]) == {"keyword", "hybrid", "recall"}, rep["summary"]   # no semantic when none
    rows = {r["id"]: r for r in rep["rows"]}
    assert rows["a"]["res"]["keyword"]["first_rank"] == 1
    assert rows["c"]["res"]["keyword"]["hit@3"] == 1.0
    assert rows["b"]["absent"] and rep["summary"]["keyword"]["absent_n"] == 1
    assert rep["label_problems"] == []


def test_stale_ranked_first_is_a_leak(d):
    m, q, env = brain(d)
    with open(os.path.join(m, "pet_old.md"), "a") as f:
        f.write("biscuit buried biscuit buried where where\n")      # make the stale note win
    rep, _ = bench(q, env, "--set", "s1")
    assert {r["id"] for r in rep["rows"]} == {"a", "b"}, "set filter"
    a = next(r for r in rep["rows"] if r["id"] == "a")["res"]["keyword"]
    assert a["first_rank"] == 2 and a["stale_leak"] == 1.0, a


def test_bad_labels_reported_and_memdir_untouched(d):
    m, q, env = brain(d)
    with open(q, "a") as f:
        f.write(json.dumps({"id": "z", "query": "x", "relevant": ["no_such_memory"]}) + "\n")
    before = sorted(os.listdir(m))
    rep, _ = bench(q, env)
    assert any("no_such_memory" in p for p in rep["label_problems"]), rep["label_problems"]
    assert sorted(os.listdir(m)) == before, "bench wrote into the memory dir"


def test_recall_skips_what_core_shows(d):
    m, q, env = brain(d)
    with open(os.path.join(m, "MEMORY.md"), "w") as f:
        f.write("# CORE\n- cat: [[pet_cat]]\n")      # the hook never injects a CORE-linked memory
    rep, _ = bench(q, env)
    a = next(r for r in rep["rows"] if r["id"] == "a")["res"]
    assert "pet_cat" not in a["recall"]["top"] and a["keyword"]["first_rank"] == 1, a
    assert a["recall"]["in_context"] == 1.0, a            # CORE shows it: in context, not a miss


def test_set_without_name_is_usage_not_traceback(d):
    m, q, env = brain(d)
    p = subprocess.run([A, "bench", q, "--json", "--set"], env=env, capture_output=True, text=True)
    assert p.returncode != 0 and "--set needs a name" in p.stderr and "Traceback" not in p.stderr, p.stderr


def test_dead_backend_refuses(d):
    m, q, env = brain(d)
    env = dict(env, ANAMNESIS_EMBED_BACKEND="ollama", ANAMNESIS_OLLAMA_URL="http://127.0.0.1:9", OLLAMA_URL="http://127.0.0.1:9")
    p = subprocess.run([A, "bench", q], env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode != 0 and "not measuring" in p.stderr and "Traceback" not in p.stderr, (p.returncode, p.stderr[-300:])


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
