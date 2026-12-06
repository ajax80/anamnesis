# Retrieval benchmark

`anamnesis bench QUERIES.jsonl [--set S] [--json]` measures whether each retrieval
path finds the memory a question is about. It measures **retrieval only**: finding
the right memory is not the same as answering the question correctly from it, and
answer quality is a separate benchmark that does not exist yet.

## Method

- **Paths measured:** `keyword` (BM25), `semantic` (embedding cosine), `hybrid`
  (reciprocal-rank fusion of the two), and `recall`, the prompt hook. Recall is
  BM25 with its floor and word gates, at most 3 results, and it skips memories
  already linked from CORE, as the hook does.
  - The benchmark refreshes embeddings first, as `anamnesis search` does, but into a
    temporary copy of the index. `hybrid` is therefore exactly what search returns.
  - If the embed backend is unavailable, the run stops rather than reporting
    keyword results under the name `hybrid`.
  - Recall is also scored **in context**: the answer was injected, or its memory
    is linked from CORE, whose pointer lines are in context every session.
- **Labels:** every question lists the memories that answer it, found by reading
  the memory files, never from benchmark output. A question with no answer in
  memory has an empty list, and the correct behaviour is to return nothing. Only
  prompt recall can do that; search always ranks something.
  - A `stale` list names superseded or outdated memories. One of them ranked
    above the first right answer counts as a stale leak.
- **Three sets, kept apart:**
  - `heldout`: written by the memory's owner in their own words, typos included
    (two were corrected at the owner's request). **Never tuned on.** A change
    counts only if it helps on the other sets first, and is then confirmed here.
  - `failures`: built from past mistakes recorded as corrections in memory. The
    `anamnesis miss` log was empty, so it could not supply them.
  - `independent`: written by the agent without consulting search output.
- **Privacy:** the queries are about a real person's life, so they live in the
  private memory repo. This file publishes only the aggregates.

## Baseline: v0.1.0, 2026-12-05

One real brain: 509 active memories on fastembed (nomic-embed-text v1.5) and
Fedora 44. 60 questions: 57 with an answer, 3 without. Latency is per query, in
process, after warm-up. Search latency includes the per-query freshness check;
recall latency includes the hook's per-prompt corpus load.

| path | hit@3 | hit@10 | MRR | stale leak | unanswerable: abstained | p50 | p95 |
|---|---|---|---|---|---|---|---|
| hybrid | 0.86 | 0.91 | 0.79 | 0.04 | n/a (always ranks) | 477 ms | 500 ms |
| semantic | 0.75 | 0.93 | 0.74 | 0.05 | n/a | 479 ms | 522 ms |
| keyword | 0.75 | 0.88 | 0.70 | 0.04 | n/a | 458 ms | 477 ms |
| prompt recall | 0.40 (in context 0.72) | | 0.39 | 0.02 | **3 of 3** | 54 ms | 57 ms |

hit@3 by set:

| path | heldout (19) | failures (20) | independent (18) |
|---|---|---|---|
| hybrid | 0.84 | 0.85 | 0.89 |
| semantic | 0.68 | 0.85 | 0.72 |
| keyword | 0.63 | 0.80 | 0.83 |
| prompt recall, injected | 0.26 | 0.65 | 0.28 |
| prompt recall, in context | **0.53** | 0.80 | 0.83 |

### What it shows, unfavourable parts included

- **Questions in the owner's own words are the hard ones.** Without a search, the
  answer is in context for 0.53 of them. For questions the agent wrote, it is
  0.80 to 0.83. The agent asks with the memories' own vocabulary, and the owner
  does not. Without the held-out set, the benchmark would have reported about 0.8.
- **Everyday relationship words defeat keyword search.** A question like "what is
  my sister's name" has to match a memory that names the person but never uses
  the word *sister*. Semantic search finds these. Keyword search does not, and
  fusion then ranks them below keyword noise.
- **A superseded fact that was corrected in prose but never retired can still
  win.** In one case an old note outranked its own correction. `retire` exists for
  exactly this, and the note had not been retired.
- **Search costs about half a second per query,** most of it re-reading every
  memory file. Prompt recall takes about 55 ms, nearly all of it the per-prompt
  scan of the corpus.
- **The sample is small.** One question moves a set's score by about 0.05. Treat
  these numbers as a baseline to compare later runs against, not a verdict.
- **The first published draft of these numbers was wrong.** It scored recall
  without the CORE skip and against an unrefreshed index. Review caught both.

Not measured yet: corpus sizes of 1k, 10k and 100k (scaling), answer accuracy, a
no-memory control, and poisoning resistance.
