#!/usr/bin/env python3
"""Supersession: a human-set `status` that the retrieval layer honors.
Superseded/archived memories drop out of INDEX's main list and out of default
search, but stay on disk (git = audit trail) and return with --all."""
import os, sys, tempfile, hashlib, subprocess
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine"))
import mem_common, genindex, indexer, search, retire


def write(memdir, name, desc, typ="project", status=None, superseded_by=None, body="body text here"):
    lines = ["---", f"name: {name}", f"description: {desc}"]
    if status:        lines.append(f"status: {status}")
    if superseded_by: lines.append(f"superseded_by: {superseded_by}")
    lines += ["metadata:", f"  type: {typ}", "---", "", body, ""]
    with open(os.path.join(memdir, f"{name}.md"), "w") as f:
        f.write("\n".join(lines))


def fake_embed(text):
    h = hashlib.sha256(text.encode()).digest()
    return np.frombuffer(h, dtype=np.uint8).astype("float32")[:16].tolist()


# --- tests ---------------------------------------------------------------

def test_status_defaults_active(memdir):
    write(memdir, "a", "A description long enough to pass lint")
    rec = mem_common.parse_file(os.path.join(memdir, "a.md"))
    assert rec["status"] == "active", f'expected active, got {rec.get("status")!r}'


def test_status_read_from_frontmatter(memdir):
    write(memdir, "b", "B description long enough to pass lint",
          status="superseded", superseded_by="a")
    rec = mem_common.parse_file(os.path.join(memdir, "b.md"))
    assert rec["status"] == "superseded", rec.get("status")
    assert rec["superseded_by"] == "a", rec.get("superseded_by")


def test_genindex_archives_superseded(memdir):
    write(memdir, "live", "Live memory description here ok now")
    write(memdir, "old", "Old memory description here ok now",
          status="superseded", superseded_by="live")
    content, _ = genindex.build_index(memdir)
    main, sep, archive = content.partition("## Archive")
    assert sep, "expected an '## Archive' section in INDEX content"
    assert "`live`" in main, "active memory must be in the main list"
    assert "`old`" not in main, "superseded memory must NOT be in the main list"
    assert "`old`" in archive, "superseded memory must appear in the Archive section"
    assert "live" in archive.split("`old`")[1][:80], "archive line should note superseded_by target"


def test_search_excludes_superseded_by_default(memdir):
    write(memdir, "live", "deploy widgets to prod runbook")
    write(memdir, "old", "deploy widgets to prod runbook",
          status="superseded", superseded_by="live")
    con = indexer.connect(os.path.join(memdir, ".index", "t.db"))
    indexer.reindex(con, memdir=memdir, embed_fn=fake_embed, rebuild=True)
    default = [r[1] for r in search.search("deploy widgets", con=con,
                                           embed_fn=fake_embed, memdir=memdir)]
    assert "old" not in default, f"superseded leaked into default search: {default}"
    assert "live" in default, f"active memory missing from search: {default}"
    allres = [r[1] for r in search.search("deploy widgets", con=con, embed_fn=fake_embed,
                                          memdir=memdir, include_archived=True)]
    assert "old" in allres, f"--all should surface superseded: {allres}"


def run_retire(memdir, *args):
    env = dict(os.environ, ANAMNESIS_DIR=memdir)
    eng = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine")
    return subprocess.run([sys.executable, os.path.join(eng, "retire.py"), *args],
                          env=env, capture_output=True, text=True)


def test_retire_refuses_paths(memdir):
    outside = tempfile.mkdtemp()
    try:
        _refuses_paths(memdir, outside)
    finally:
        import shutil; shutil.rmtree(outside)


def _refuses_paths(memdir, outside):
    target = os.path.join(outside, "victim.md")
    open(target, "w").write("---\nname: victim\n---\nuntouched\n")
    write(memdir, "live", "Live memory description here ok now")
    for slug in (os.path.join(outside, "victim"), "../" + os.path.basename(outside) + "/victim", ".hidden", ""):
        p = run_retire(memdir, slug, "--archive")
        assert p.returncode != 0, f"accepted {slug!r}"
    os.symlink(target, os.path.join(memdir, "link.md"))
    assert run_retire(memdir, "link", "--archive").returncode != 0, "followed a symlink out"
    assert open(target).read().endswith("untouched\n"), "file outside memdir was modified"


def test_retire_refuses_self_and_retired_successor(memdir):
    write(memdir, "a", "A description long enough to pass lint")
    write(memdir, "b", "B description long enough to pass lint", status="archived")
    assert run_retire(memdir, "a", "--by", "a").returncode != 0, "self-supersession accepted"
    assert run_retire(memdir, "a", "--by", "b").returncode != 0, "retired successor accepted"
    assert mem_common.parse_file(os.path.join(memdir, "a.md"))["status"] == "active"


def test_retire_writes_and_leaves_no_temp(memdir):
    write(memdir, "a", "A description long enough to pass lint")
    write(memdir, "b", "B description long enough to pass lint")
    p = run_retire(memdir, "a", "--by", "b")
    assert p.returncode == 0, p.stderr
    rec = mem_common.parse_file(os.path.join(memdir, "a.md"))
    assert rec["status"] == "superseded" and rec["superseded_by"] == "b", rec
    assert sorted(os.listdir(memdir)) == ["a.md", "b.md"], os.listdir(memdir)


def test_check_flags_broken_chains(memdir):
    write(memdir, "ok_old", "x" * 30, status="superseded", superseded_by="live")
    write(memdir, "live", "x" * 30)
    write(memdir, "loop1", "x" * 30, status="superseded", superseded_by="loop2")
    write(memdir, "loop2", "x" * 30, status="superseded", superseded_by="loop1")
    write(memdir, "dead_end", "x" * 30, status="superseded", superseded_by="gone")
    write(memdir, "to_archive", "x" * 30, status="superseded", superseded_by="arch")
    write(memdir, "arch", "x" * 30, status="archived")
    out = "\n".join(retire.check(memdir))
    assert "ok_old" not in out, out
    assert "loop1.md" in out and "cycle" in out, out
    assert "dead_end.md" in out and "missing" in out, out
    assert "to_archive.md" in out and "archived" in out, out


def test_archiving_a_successor_refused(memdir):
    write(memdir, "a", "x" * 30, status="superseded", superseded_by="b")
    write(memdir, "b", "x" * 30)
    write(memdir, "c", "x" * 30)
    p = run_retire(memdir, "b", "--archive")
    assert p.returncode != 0 and "a" in p.stderr, p.stderr
    assert run_retire(memdir, "b", "--by", "c").returncode == 0
    assert retire.check(memdir) == [], retire.check(memdir)


def test_check_unparseable_target_not_called_missing(memdir):
    write(memdir, "old", "x" * 30, status="superseded", superseded_by="new")
    open(os.path.join(memdir, "new.md"), "wb").write(b"---\nname: new\n---\n\xff\xfe bad bytes\n")
    out = "\n".join(retire.check(memdir))
    assert "missing" not in out and "new.md: unparseable" in out, out


def test_backend_failure_keeps_other_embeddings(memdir):
    for n in "abcd":
        write(memdir, n, f"{n} memory description long enough")
    con = indexer.connect(os.path.join(memdir, ".index", "t.db"))
    indexer.reindex(con, memdir=memdir, embed_fn=fake_embed)
    write(memdir, "b", "b memory description changed now")
    os.remove(os.path.join(memdir, "d.md"))
    def dead(_):
        raise ConnectionError("backend down")
    indexer.reindex(con, memdir=memdir, embed_fn=dead)               # search's soft refresh
    rows = {os.path.basename(r[0]) for r in con.execute("SELECT path FROM mem")}
    assert rows == {"a.md", "b.md", "c.md"}, f"rows after a failed refresh: {rows}"
    try:
        indexer.reindex(con, memdir=memdir, embed_fn=dead, strict=True)
        raise AssertionError("strict reindex did not raise")
    except indexer.EmbedUnavailable as e:
        assert "0 file(s) re-embedded" in str(e), e


# --- runner --------------------------------------------------------------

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
