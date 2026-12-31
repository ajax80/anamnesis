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

## Semantic prompt recall (anamnesisd), 2026-12-05

Two extra sets were used for the work below:
- `dev`: 20 questions in everyday wording, written to diagnose the gap.
- `noise`: 70 real conversational prompts from the owner's sessions, where the
  right result is to inject nothing.

**What did not work.** All of these were tried on dev and noise only:
- Lowering the BM25 floor, loosening the word gates, and stemming. Every gain on
  dev doubled the junk on noise, and stemming made dev worse.
- Adding the nomic task prefixes (`search_query:` and `search_document:`). They
  raise every similarity, junk included, and do not widen the gap. Semantic search
  gained about 2 questions in 58, within noise. Not adopted.
- Gating on similarity margin, z-score, or agreement with BM25. None beat a plain
  cosine cutoff.

**What did.** Search by meaning only when the prompt is shaped like a question
(it starts with a question word or contains `?`), and add the single closest
memory if its cosine is at least 0.55. Confirmations like "yes go ahead" skip it.
The gate was fixed on the dev sets, then run once on the held-out set without
adjustment.

| set | in context before | after |
|---|---|---|
| heldout (19) | 0.53 | **0.74** |
| failures (20) | 0.80 | 0.90 |
| independent (18) | 0.83 | 0.83 |
| dev (20) | 0.65 | 0.75 |
| unanswerable (3): injected anything | 0 | 0 |
| noise (70): injected anything | 7 | 11 |

The cost is 4 more of 70 conversational prompts with a stray memory description.

`anamnesisd` keeps the embedding model loaded, because loading it costs about
1.4 s and that is too slow for every prompt.
- **Speed:** a query embedding takes about 22 ms. A question-shaped prompt's hook
  run takes about 300 ms end to end, against about 135 ms without the semantic
  step.
- **Memory:** about 950 MB RSS while the helper is running (since 2026-12-31: about
  600 MB, with the same vectors).
- **When it is down:** recall is keyword-only, exactly as before.

Not measured yet: corpus sizes of 1k, 10k and 100k (scaling), answer accuracy, a
no-memory control, and poisoning resistance.
