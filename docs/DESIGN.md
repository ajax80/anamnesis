# Anamnesis — design

## Problem

An AI assistant with no persistent memory re-derives who you are every session.
Bolt-on "memory" products solve this by shipping a closed engine that ingests
your whole context and phones home. That trades one problem (forgetting) for a
worse one (an opaque blob that reads everything you have).

## Principle

Memory should be **plain text you own**, in a directory you control, under git.
The engine is small, auditable, and optional at every layer — you can run the
whole thing with nothing but `grep`, and add semantic recall only if you want
it. The data outlives any particular tool.

> **The hard line:** this repository is the *engine*. Your memories never live
> here. They live in `$ANAMNESIS_DIR` — a private directory, synced (if at all)
> to a remote *you* choose. Do not commit personal memory into this repo, and do
> not push a private memory directory to a public host.

## Architecture

```
$ANAMNESIS_DIR/                 ← your data (private, git-tracked, yours)
├── MEMORY.md                   Tier 1: hand-curated CORE, always loaded
├── INDEX.md                    Tier 2: auto-derived from frontmatter (greppable)
├── NOW.<node>.md               live-state pointer, one per node
├── _maint.md                   last maintenance report
├── <name>.md ...               one fact per file (user/feedback/project/reference)
└── .index/mem.db               Tier 3: disposable embedding cache (gitignored)

anamnesis (this repo)           ← the engine
├── bin/anamnesis               dispatcher: search|index|genindex|retire|check|sync|maint
├── engine/*.py                 format parse, embed, index, search, genindex, retire, selfcheck
└── hooks/                      SessionStart + prompt-recall wiring for Claude Code
```

### Recall is tiered by cost

1. **CORE** — always in context (the SessionStart hook prints it). Free.
2. **INDEX** — one line per memory, regenerated from frontmatter. `grep` covers
   everything with no model in the loop.
3. **Search** — two rankings fused with Reciprocal Rank Fusion: BM25 over
   name+description+body (exact identifiers, flags, error strings) and cosine
   similarity of `nomic-embed-text` embeddings of Title+Type+Description+body
   (meaning). Embeddings come from Ollama or in-process fastembed; incremental —
   only changed files (by SHA) re-embed. With no backend, search is BM25 alone.
   `--links` appends each hit's 1-hop `[[linked]]` memories.
4. **Prompt recall** — push, not pull: a UserPromptSubmit hook BM25-ranks every
   real prompt and injects the top three descriptions above a raw-score floor
   (RRF scores aren't comparable across queries, raw BM25 is). It uses no embeddings,
   so it stays fast enough to run on every prompt. It closes the gap of the memory
   nobody knew to search for.

### Live state vs. long-term memory

`MEMORY.md` is slow-moving identity. `NOW.<node>.md` is the volatile "where were
we" pointer, rewritten every close-out and injected at the next session start.
Separating them keeps CORE stable and the working set current.

### Fleet

Multiple machines/agents share one memory over a git remote (`anamnesis sync`).
Each node has an identity (`ANAMNESIS_NODE`) and its own `NOW.<node>.md`.
Embeddings (`.index/`) are node-local and gitignored — each node rebuilds its
own cache; only the source `.md` files (plus `.fleet/` heartbeats and files a
human chose to track) sync, to the one remote `ANAMNESIS_HUB_REMOTE` names, never
to whatever `origin` happens to be. One node can be designated to
regenerate `INDEX.md` (`ANAMNESIS_INDEX_NODE`) to avoid churn; every node
re-embeds its own cache in `maint`, which costs nothing in git.

### Supersession, not decay

The hardest half of a memory system is the write side: deciding what to update,
retire, or forget. Age-based decay is the wrong tool — it buries the fact stated
once, early, and never repeated, which is often the one that matters most.

Anamnesis retires facts by **supersession**, applied by a human or a close-out
pass, never inferred automatically. A `status: superseded | archived` field
(with an optional `superseded_by` pointer) marks a memory retired. The status is
enforced at the **retrieval layer**, not by destroying the record: `genindex`
routes it to an Archive section, `search` hides it unless `--all` is passed, and
git retains the full history (`anamnesis retire` writes the fields) — so a retired fact is *visible and recoverable*,
never a silent similarity-score winner. Every `superseded_by` chain must end at
an active memory: `retire` refuses a self-pointer or a retired successor, and
`maint` flags cycles, missing targets and chains ending in an archive, which hand
edits and fleet merges can still produce. Automatic contradiction detection is
deliberately out of scope; that would reintroduce the unreliable-write failure
mode this design exists to avoid.

### Maintenance

`anamnesis maint` (throttled to ~once/20h via `--maybe`) audits the merged
state: CORE size, INDEX regeneration, dead `[[link]]` targets, a stale `NOW`
pointer, a self-check (INDEX coverage, embedding freshness, search smoke test,
retired terms from `_retired_terms.txt` in present-tense text), site checks from
`ANAMNESIS_MAINT_EXTRA`, and an optional local-LLM changelog.
Silent failure is the enemy: a memory system that rots quietly is worse than
none, so each layer is checked, not assumed. It
writes `_maint.md`, which surfaces at the next session start.

## Invariants

Rules the code holds, each learned from a real defect:

1. **A failure to establish safety is not evidence of safety.** The secret scan has
   three outcomes, not two: clean (sync proceeds), found (refuse), failed (refuse
   and say why). A scan whose own git command failed once read as clean.
2. **A failure to refresh information is not evidence of its absence.** A dead
   embed backend once made the indexer's cleanup delete every embedding after
   the failing file. Cleanup now judges only by what is gone from disk. The rule
   covers sync, indexing, maintenance and any future history view: an
   unreachable source never deletes what is already known.
3. **Diagnosis never changes what it diagnoses.** `doctor` writes nothing to the
   memory directory or its repo (tested byte-for-byte), and its retrieval check
   runs on a throwaway corpus.
4. **Doubt fails toward caution.** An unknown or misspelt `source:` is treated as
   external; an ambiguous hub refuses to sync; a scanner that cannot run refuses.
5. **Memory goes only where the config says.** Sync resolves one hub remote and
   uses it for every operation, and stages only memories, heartbeats and files a
   human chose to track.

## Dependencies

- **Core:** bash + git ≥ 2.30 + python3 ≥ 3.9 + `pyyaml` + `numpy` (+ `flock` for
  sync). No network, no model; keyword search works.
- **Semantic (optional):** Ollama with `nomic-embed-text` (HTTP), or `fastembed`
  in-process (`ANAMNESIS_EMBED_BACKEND=fastembed`). No torch, no GPU.
- **Changelog (optional):** `jq`, `curl`, any Ollama chat model.

Every heavier layer degrades cleanly to a lighter one.
