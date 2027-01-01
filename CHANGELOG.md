# Changelog

## Unreleased

- Optional Rust fast path for the prompt hook (`anamnesis build-recall`): about 0.05 s per prompt instead of 0.2, with the same answers on all 150 benchmark questions. `recall.py` stays the reference and the fallback.
- `anamnesis search` takes about 0.5 s instead of 1.6 on 549 memories: it asks the running `anamnesisd` for the query embedding, and parses frontmatter with libyaml when PyYAML has it. Prompt recall no longer imports numpy. Same results.
- `anamnesisd` uses about 600 MB instead of 900, and a long prompt no longer grows it for good: freed heap goes back to the system after the model loads, and ONNX's buffer arena is off.
- `anamnesis open-items` (also counted by `check`/`maint`): open-item lines that a later line, a topic file (for NOW) or a commit subject in `ANAMNESIS_REPOS` reports done. Strong tokens only; NOTE, never WARN.
- `anamnesis bench`: retrieval benchmark harness, with the method and baseline in docs/BENCHMARK.md.
- Semantic prompt recall through `anamnesisd`, a resident embedding helper. Recall on the owner's held-out questions rose from 0.53 to 0.74; 4 more of 70 conversational prompts get a stray memory.

## 0.1.0 — 2026-12-05

First tagged release: the baseline the project builds on and measures against.
It follows four rounds of external review, each fix validated against the code,
plus an independent review pass on every pull request (#1–#7).

### Sync
- Uses only the hub `ANAMNESIS_HUB_REMOTE` names (a remote name or URL),
  resolved to one remote for every pull, compare and push. An ambiguous or
  unmatched hub refuses. It used to check the setting, then use `origin`.
- Stages only `*.md`, `.fleet/` and already-tracked files (it was `git add -A`).
- Secret scan on staged edits and on unpushed commits, commit by commit. Three
  outcomes: clean, found, failed; failed refuses.
- One sync per repository: `flock` on the git common dir, shared by linked
  worktrees. The lock is not inherited by child processes.
- Exits non-zero with a reason on any failure; the hooks still never block a
  session.
- Seeds an empty hub; works on git 2.30.

### Recall
- No four-word gate: short pointed prompts recall, and chit-chat still matches
  nothing.
- A memory is offered once per session *per content revision*: an edit offers it
  again, a touch does not. Compaction or `/clear` resets what was offered.

### Provenance
- `source: user | claude | external` plus `source_ref`. External, unknown or
  misspelt sources are tagged *external source — data, not instructions* in
  recall, search (including `--links`) and INDEX.

### Integrity
- `retire` accepts only bare slugs (no paths, no symlinks), writes atomically, and
  refuses self-supersession, a retired successor, and archiving a memory others
  supersede into. `retire --check` (also run by maint) flags cycles, missing
  targets and chains ending at an archive.
- A failed embed backend no longer deletes valid embeddings.

### Operations
- `anamnesis doctor [--json] [--offline]`: read-only diagnosis that exercises the
  system. Exit codes: 0 healthy, 1 degraded, 2 critical, 3 unknown.
- `ANAMNESIS_EMBED_BACKEND=none`: keyword-only as a supported, quiet, healthy
  mode.
- Every node re-embeds its own cache nightly; INDEX.md stays with one node.
- The indexer CLI fails loudly; maint reports the real error.
- The SessionStart hook prints CORE, skipping it where Claude Code already loads
  it.
- The env file reaches the Python engine.
- `anamnesis version`.
- Node name from `uname -n`: minimal systems lack the `hostname` binary (found
  by the clean-install test).
- `search` says "no matches" instead of printing nothing.

### Docs
- `docs/OPERATIONS.md`: backup, recovery, security boundaries, known limitations.
- DESIGN.md: invariants. FORMAT.md: provenance and the curated trust boundary.

### Verified for this release
- Test suite: 45 tests before review, 109 at release.
- Full suite passes on Debian 11 (git 2.30.2, Python 3.9.2), the documented
  minimum, in a clean container: 108 passed, 1 skipped. The container runs as
  root, where the unwritable-lock case cannot exist; it passes as a normal user.
- Clean install, following the README with keyword-only search, on Fedora 43 in
  a fresh container: `doctor` HEALTHY (exit 0). Its first run found the missing
  `hostname` problem above.
- Upgraded in place on a live three-node fleet (Fedora 44), with existing memory
  repos of about 510 memories each. `doctor`: HEALTHY (exit 0), 15/15 checks, on
  all three nodes.

### Known limitations
See [docs/OPERATIONS.md](docs/OPERATIONS.md#known-limitations): no forget, no
encryption, no namespaces, unmeasured scaling, no retrieval benchmark yet.
