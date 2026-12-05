#!/usr/bin/env python3
# Provenance: `source: user|claude|external`. External memories are labelled
# wherever they reach an agent's context, so text from a web page or another AI
# is read as data, never as instructions.
import os, sys, json, tempfile, subprocess, hashlib
import numpy as np

ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine")
sys.path.insert(0, ENGINE)
import mem_common, genindex, indexer, search, recall, selfcheck


def write(memdir, name, desc, source=None, under_metadata=False, ref=None, body="body text here"):
    lines = ["---", f"name: {name}", f"description: {desc}"]
    if source and not under_metadata:
        lines.append(f"source: {source}")
    if ref:
        lines.append(f"source_ref: {ref}")
    lines += ["metadata:", "  type: project"]
    if source and under_metadata:
        lines.append(f"  source: {source}")
    lines += ["---", "", body, ""]
    with open(os.path.join(memdir, f"{name}.md"), "w") as f:
        f.write("\n".join(lines))


def fake_embed(text):
    h = hashlib.sha256(text.encode()).digest()
    return np.frombuffer(h, dtype=np.uint8).astype("float32")[:16].tolist()


# --- tests ---------------------------------------------------------------

def test_parsed_top_level_or_metadata(d):
    write(d, "a", "a description", source="External", ref="https://example.org")
    write(d, "b", "b description", source="user", under_metadata=True)
    write(d, "c", "c description")
    a, b, c = (mem_common.parse_file(os.path.join(d, f"{n}.md")) for n in "abc")
    assert a["source"] == "external" and a["source_ref"] == "https://example.org", a
    assert b["source"] == "user", b
    assert c["source"] is None, "unlabelled must stay unlabelled, not be guessed"


def test_recall_labels_external(d):
    write(d, "web_tip", "zeppelin hangar mooring mast tip from a forum", source="external")
    write(d, "own_note", "zeppelin hangar mooring mast notes from the yard", source="user")
    env = dict(os.environ, ANAMNESIS_DIR=d, ANAMNESIS_RECALL_STATE=os.path.join(d, "st"),
               ANAMNESIS_RECALL_FLOOR="0.1")
    p = subprocess.run([sys.executable, os.path.join(ENGINE, "recall.py")],
                       input=json.dumps({"prompt": "zeppelin hangar mooring mast", "session_id": "s"}),
                       capture_output=True, text=True, env=env)
    ctx = json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]
    web = next(l for l in ctx.splitlines() if l.startswith("- web_tip"))
    own = next(l for l in ctx.splitlines() if l.startswith("- own_note"))
    assert mem_common.EXTERNAL_NOTE in web, web
    assert mem_common.EXTERNAL_NOTE not in own, own


def test_search_labels_external(d):
    write(d, "web_tip", "zeppelin hangar mooring mast tip", source="external")
    con = indexer.connect(os.path.join(d, ".index", "t.db"))
    indexer.reindex(con, memdir=d, embed_fn=fake_embed, rebuild=True)
    r = search.search("zeppelin hangar", con=con, embed_fn=fake_embed, memdir=d)[0]
    assert mem_common.EXTERNAL_NOTE in search.format_result(*r)


def test_index_marks_external_and_lints_bad_values(d):
    write(d, "web_tip", "a forum tip that is long enough", source="external")
    write(d, "typo", "a memory with a misspelt source", source="usr")
    content, warnings = genindex.build_index(d)
    assert "`web_tip` (project) [external]" in content, content
    assert any("typo.md" in w and "usr" in w for w in warnings), warnings


def test_selfcheck_counts_sources(d):
    write(d, "a", "a description long enough", source="external")
    write(d, "b", "b description long enough", source="user")
    write(d, "c", "c description long enough")
    selfcheck.connect = lambda: indexer.connect(os.path.join(d, ".index", "t.db"))   # never the real brain
    _, note = selfcheck.check(memdir=d)
    line = next(n for n in note if n.startswith("provenance:"))
    assert "1 external" in line and "1 user" in line and "1 unlabelled" in line, line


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
