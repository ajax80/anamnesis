#!/usr/bin/env python3
# Open-item staleness: a "follow-up:" line written before the work landed stays
# in an append-only memory after it lands, and gets offered again as next work.
import os, sys, subprocess, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine"))
import openitems


def write(memdir, name, body, status=None):
    head = ["---", f"name: {name}", "description: a test memory long enough"]
    if status:
        head.append(f"status: {status}")
    head += ["metadata:", "  type: project", "---", ""]
    with open(os.path.join(memdir, f"{name}.md"), "w") as f:
        f.write("\n".join(head) + body + "\n")


def repo(d, subjects):
    r = os.path.join(d, "repo")
    os.mkdir(r)
    git = ["git", "-C", r, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(git[:3] + ["init", "-q"], check=True)
    for s in subjects:
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", s], check=True)
    return r


def notes(d, **kw):
    return openitems.check(d, **kw)


def test_later_done_line_in_same_file(d):
    write(d, "proj", "12-10 shim gate merged.\nFollow-ups: `can_reload` never refreshed.\n"
                     "12-10 20:5x #663 MERGED: status json carries can_reload.")
    (n,) = notes(d)
    assert "proj.md:8:" in n and "can_reload" in n and "#663 MERGED" in n, n


def test_done_line_before_the_open_line_does_not_count(d):
    write(d, "proj", "can_reload fix MERGED long ago.\nTODO: can_reload never refreshed again.")
    assert notes(d) == [], notes(d)


def test_negated_done_is_not_evidence(d):
    write(d, "proj", "Next: wire `can_reload` through.\ncan_reload still not merged, review pending.")
    assert notes(d) == []


def test_struck_items_are_skipped(d):
    write(d, "proj", "follow-ups: ~~can_reload never refreshed~~ DONE #663.\ncan_reload MERGED #663.")
    assert notes(d) == []


def test_only_the_open_clause_is_tokenised(d):
    # the done half of the line names fix_a; only what follows the marker is open
    write(d, "proj", "fix_a landed. Remaining: wire_b into the shim.\nfix_a MERGED again.")
    assert notes(d) == []


def test_pr_ref_merged_in_git(d):
    r = repo(d, ["unrelated", "logind: three event-driver leftovers (#667)"])
    write(d, "proj", "Open: logind minors, draft PR #667 awaiting review.")
    (n,) = notes(d, repos=[r])
    assert "#667" in n and "logind: three event-driver leftovers" in n, n


def test_identifier_in_commit_subject(d):
    r = repo(d, ["status --json reports can_reload; systemd1 takes CanReload (#663)"])
    write(d, "proj", "follow-ups: can_reload never refreshed (pre-existing).")
    (n,) = notes(d, repos=[r])
    assert "can_reload" in n and "(#663)" in n, n


def test_bare_words_never_match_git(d):
    r = repo(d, ["futex wake on seq for the shim"])
    write(d, "proj", "follow-ups: futex wake on seq for zero-idle shim.")
    assert notes(d, repos=[r]) == []


def test_pr_ref_not_merged_is_quiet(d):
    r = repo(d, ["something (#600)"])
    write(d, "proj", "Open: PR #667 awaiting review.")
    assert notes(d, repos=[r]) == []


def test_now_file_is_scanned_for_its_node(d):
    write(d, "proj", "the shim_gate work MERGED in #662.")
    with open(os.path.join(d, "NOW.alpha.md"), "w") as f:
        f.write("# NOW\nNext: finish shim_gate review.\n")
    with open(os.path.join(d, "NOW.beta.md"), "w") as f:
        f.write("# NOW\nNext: finish shim_gate review.\n")
    (n,) = notes(d, node="alpha")
    assert n.startswith("NOW.alpha.md:2:") and "proj.md" in n, n


def test_archived_memories_are_ignored(d):
    write(d, "old", "TODO: wire_b.\nwire_b MERGED.", status="archived")
    assert notes(d) == []


def test_missing_repo_is_quiet(d):
    write(d, "proj", "Open: PR #667.")
    assert notes(d, repos=[os.path.join(d, "nope")]) == []


def test_capitalised_and_other_negations_are_not_evidence(d):
    write(d, "proj", "Next: wire can_reload.\ncan_reload: Not merged, review pending.\n"
                     "can_reload never merged either; can_reload isn't DONE.")
    assert notes(d) == [], notes(d)


def test_negated_done_keeps_the_item_open(d):
    write(d, "proj", "Open: wire_b — NOT MERGED.\nwire_b MERGED at last.")
    (n,) = notes(d)
    assert "proj.md:7:" in n, n


def test_hyphenated_words_are_not_markers(d):
    write(d, "proj", "switched to open-source license for wire_b.\nnext-day plan for wire_b.\nwire_b MERGED.")
    assert notes(d) == [], notes(d)


def test_pr_ref_needs_the_repo_named_when_several(d):
    a = repo(d, ["fix typo (#10)"])
    b = os.path.join(d, "other")
    os.mkdir(b)
    subprocess.run(["git", "-C", b, "init", "-q"], check=True)
    write(d, "proj", "Open: PR #10 awaiting review.")
    assert notes(d, repos=[a, b]) == [], "an unnamed repo's #10 is not this #10"
    write(d, "proj", "Open: repo PR #10 awaiting review.")
    (n,) = notes(d, repos=[a, b])
    assert "#10" in n, n


def test_reverts_and_mentions_are_not_evidence(d):
    r = repo(d, ['Revert "logind leftovers (#667)"', "WIP can_reload", "see (#668) for context"])
    write(d, "proj", "Open: #667 needs a redo. Next: can_reload follow-up. Pending: #668.")
    assert notes(d, repos=[r]) == [], notes(d, repos=[r])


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
