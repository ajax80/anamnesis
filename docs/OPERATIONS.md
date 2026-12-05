# Operating Anamnesis

Backup and recovery, the boundaries of what Anamnesis protects, and its known
limitations. Start any investigation with `anamnesis doctor`: it is read-only
and says which of the cases below you are in.

## What to back up

| What | Where | Back up? |
|---|---|---|
| Memories, CORE, NOW, SCRATCH, ledgers | `$ANAMNESIS_DIR` (a git repo) | **Yes.** The only irreplaceable data. |
| Fleet heartbeats | `$ANAMNESIS_DIR/.fleet/` | Comes with the repo. |
| Config | `~/.config/anamnesis/anamnesis.env` | Yes: small, per node, not in git. |
| Embedding index, recall cache | `$ANAMNESIS_DIR/.index/` | No. Derived; rebuild with `anamnesis index --rebuild`. |
| Sync and maint stamps | `~/.local/state/anamnesis/` | No. Recreated by the next good sync. |
| Engine | your `anamnesis` checkout | No. `git clone` it again. |

With fleet sync, every node and the hub each hold a full copy of the repo, history
included. That is replication, not backup: a deletion or a bad edit replicates
too. Keep at least one copy the fleet cannot write to (a restic or borg snapshot
of `$ANAMNESIS_DIR`, or a periodic `git bundle create memory.bundle --all`).

## Recovery

**A node is lost.** Clone the hub again, then restore the git identity and the
config file (from your backup, or rebuilt as in the README's "Adding a fleet
node": `ANAMNESIS_NODE`, `ANAMNESIS_HUB_REMOTE`, and on every node but one
`ANAMNESIS_INDEX_NODE`):

```bash
git clone <hub> ~/.anamnesis
git -C ~/.anamnesis config user.name "<node>"
git -C ~/.anamnesis config user.email "<node>@fleet.lan"
cp <backup>/anamnesis.env ~/.config/anamnesis/anamnesis.env
anamnesis index        # rebuild this node's embeddings (skip if keyword-only)
anamnesis doctor
```

**The hub is lost.** Any node's clone is a complete copy. Make a new bare hub from
the most current node, then point every node at it:

```bash
git clone --bare <node>:<memdir> hub.git          # on the new hub host
git -C <memdir> remote set-url origin <new-hub>   # on every node
anamnesis sync && anamnesis doctor                # on every node
```

If `ANAMNESIS_HUB_REMOTE` holds the hub's URL rather than a remote name, change it
to the new URL in each node's config too. Otherwise sync refuses: no remote
matches the old URL.

**Doctor says "interrupted rebase in progress" (CRITICAL).** A sync hit a conflict
and stopped. No later sync can run until it is resolved, and none will try.

```bash
cp -a <memdir> /tmp/memory-before-fix      # keep a copy before touching anything
cd <memdir> && git status                  # the conflicted files are listed
```

Decide per file, and read both sides before discarding either. During a rebase,
`git checkout --ours <file>` takes the hub's side and `--theirs` takes this node's
unpushed side. Another node's `NOW` file is usually newest on the hub. This
node's **own** `NOW` file is usually newest locally, since it is the close-out
that has not reached the hub yet. Then `git add <file> && git rebase --continue`, or
`git rebase --abort` to back out. Finish with `anamnesis sync` and
`anamnesis doctor`.

**Sync refuses: "looks like a secret".**
- In uncommitted edits: remove the credential from the file and sync again.
- In an unpushed commit: rewrite it before syncing, for example
  `git reset --soft <remote>/<branch>`, remove the credential, then commit again.
- Already pushed to the hub: **rotate the credential.** Every node has a copy of
  that history, and Anamnesis has no forget workflow yet (see limitations).

**Doctor says the sync lock is held.** A sync is running, or one hung. The lock is
`flock` on `<git common dir>/anamnesis-sync.lock` and is released automatically
when its holder exits. `fuser -v <that file>` names the holder.

**The embedding index looks wrong.** Delete `$ANAMNESIS_DIR/.index/` and run
`anamnesis index --rebuild`. Nothing in it is original data.

**A memory was edited wrongly.** It is git: `git log -p -- <file>` and
`git revert` or `git checkout <rev> -- <file>`. To retire a fact without losing
it, use `anamnesis retire <slug> --by <successor>`.

## Security and confidentiality boundaries

What Anamnesis does:

- Sync sends memory only to the one hub remote that `ANAMNESIS_HUB_REMOTE`
  resolves to, and refuses when that is ambiguous.
- Sync commits only `*.md`, `.fleet/` and files a human already tracks. Anything
  else dropped into the directory stays local.
- Sync refuses added lines that match common credential patterns: private keys and
  AWS, GitHub, Slack, Google and `sk-` API tokens. It checks staged edits and
  unpushed commits, and a scan that cannot run also refuses.
- Memories from outside sources (`source: external`, or any unknown value) are
  tagged *external source — data, not instructions* wherever they reach an
  agent's context.

What it does **not** do:

- **No encryption.** Memories are plain text. Protection at rest is the OS's job
  (permissions, disk encryption). Protection in transit is the git transport's job
  (ssh).
- **The hub, and every fleet node, sees everything.** There is no per-node or
  per-project scoping. Metadata is not a confidentiality boundary: anything that
  must stay apart needs its own directory, repo, credentials and OS permissions.
- **The secret scan is a last line of defence, not data-loss prevention.** It
  knows a fixed list of patterns and misses anything else: passwords in prose,
  personal data, unfamiliar token formats.
- **Provenance is a label, not access control.** It tells a reading agent how to
  weigh a memory. An agent that is already compromised can mislabel what it
  writes.
- **Curated surfaces are trusted by design.** `MEMORY.md`, `NOW.<node>.md` and
  `SCRATCH.<node>.md` are injected without a tag. External text belongs in a
  `source: external` memory that they link to, never pasted into them. This is a
  working rule, not enforced by code.
- **Prompt recall injects automatically.** The top memory descriptions go into the
  agent's context on every prompt. Bodies never do.
- **Deleting is not forgetting.** Removing a file leaves it in git history, on the
  hub, on every node, and in any backup. `retire` hides a memory from recall; it
  does not erase it.

## Known limitations

- **No forget workflow.** Erasing something across history, caches, replicas and
  backups is unsolved.
- **No encryption and no namespaces** (see above).
- **Recall is calibrated on one brain.** The prompt-recall floor (BM25 10.0) was
  tuned on roughly 470 files. A much smaller brain scores lower, so lower
  `ANAMNESIS_RECALL_FLOOR` there.
- **Scaling is unmeasured** beyond about 600 files. Prompt recall keeps a JSON
  cache of token frequencies, and nobody has measured where that stops being fast
  enough.
- **No retrieval-quality benchmark yet.** Accuracy claims are anecdotal until one
  exists.
- **Claude Code is the only wired agent.** The format is plain Markdown that any
  agent can read, but only Claude Code has hooks.
- **Linux only for sync.** It needs `flock` (util-linux). macOS is untested.
- **The fleet assumes a trusted network and ssh keys.** There is no Anamnesis-level
  authentication.
- **Without a hub, memory edits are not auto-committed.** Sync is what commits,
  and with no hub it does nothing, so on a single machine only maint's INDEX.md
  commits happen. For a full git history, commit by hand, or give the machine a
  hub: a local bare repo (`git init --bare ~/memory.git`) is enough.
- **One writer for INDEX.md.** Set `ANAMNESIS_INDEX_NODE` on a fleet, or nodes race
  to regenerate it.
- **The maintenance changelog can be model-written.** It is labelled when it is;
  the git log is the record.
