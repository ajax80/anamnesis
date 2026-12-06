import os, sys, sqlite3, numpy as np
from mem_common import MEMORY_DIR, memory_files, parse_file, sha256_file
from embed import build_payload, embed as default_embed, DISABLED, fingerprint

INDEX_DIR = os.path.join(MEMORY_DIR, ".index")
DB_PATH = os.path.join(INDEX_DIR, "mem.db")
SCHEMA = ("CREATE TABLE IF NOT EXISTS mem "
          "(path TEXT PRIMARY KEY, name TEXT, type TEXT, description TEXT, sha TEXT, embedding BLOB)")


def connect(db_path=DB_PATH):
    if db_path != ":memory:":
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
    con = sqlite3.connect(db_path)
    con.execute(SCHEMA)
    return con


def index_fingerprint(con):
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    r = con.execute("SELECT value FROM meta WHERE key='fingerprint'").fetchone()
    return r[0] if r else None


def to_blob(vec):  return np.asarray(vec, dtype=np.float32).tobytes()
def from_blob(b):  return np.frombuffer(b, dtype=np.float32)


class EmbedUnavailable(Exception):
    pass


def reindex(con, memdir=MEMORY_DIR, embed_fn=default_embed, rebuild=False, strict=False):
    if DISABLED and embed_fn is default_embed:
        return 0                        # keyword-only: nothing to embed, nothing to report
    fp = fingerprint() if embed_fn is default_embed else None
    have = index_fingerprint(con)
    if fp and have and have != fp and not rebuild:
        # embedding changed files with the new model would mix two vector spaces
        msg = f"index was built with {have}, config is {fp}: run anamnesis index --rebuild"
        if strict:
            raise EmbedUnavailable(msg)
        print(f"[anamnesis-index] {msg}", file=sys.stderr)
        return 0
    existing = {} if rebuild else {r[0]: r[1] for r in con.execute("SELECT path, sha FROM mem")}
    staged = []
    paths = memory_files(memdir)
    changed, failure = 0, None
    for path in paths:
        sha = sha256_file(path)
        if not rebuild and existing.get(path) == sha:
            continue
        rec = parse_file(path)
        payload = build_payload(rec["name"] or os.path.basename(path),
                                rec["type"] or "?", rec["description"] or "", rec["body"])
        try:
            vec = embed_fn(payload)
        except Exception as e:
            failure = e         # backend down: every later file would fail too
            break
        staged.append((path, rec["name"], rec["type"], rec["description"], sha, to_blob(vec)))
        changed += 1
    if rebuild:
        if failure is not None:
            changed = 0                 # a half-built index never replaces the usable one
        else:
            con.execute("DELETE FROM mem")
            con.executemany("INSERT INTO mem VALUES (?,?,?,?,?,?)", staged)
    else:
        con.executemany("INSERT OR REPLACE INTO mem VALUES (?,?,?,?,?,?)", staged)
        # Drop only rows whose file is gone, judged against the full listing:
        # judging by "visited before a failure" wiped every row after it.
        for path in set(existing) - set(paths):
            con.execute("DELETE FROM mem WHERE path=?", (path,))
    if fp and failure is None:
        con.execute("INSERT OR REPLACE INTO meta VALUES ('fingerprint', ?)", (fp,))
    con.commit()
    if failure is not None:
        msg = f"{type(failure).__name__}: {failure}; {changed} file(s) re-embedded before it"
        # search refreshes softly and ranks by keyword; the CLI (strict) must
        # fail loudly, or maint reports "re-embedded 0" as a success
        if strict:
            raise EmbedUnavailable(msg) from failure
        print(f"[anamnesis-index] embed backend unavailable ({msg}); embeddings not updated", file=sys.stderr)
    return changed


if __name__ == "__main__":
    rebuild = "--rebuild" in sys.argv[1:]
    if DISABLED:                        # before connect(): keyword-only creates no index db
        print("[anamnesis-index] semantic disabled (ANAMNESIS_EMBED_BACKEND=none): keyword-only, nothing to embed")
        sys.exit(0)
    con = connect()
    try:
        n = reindex(con, rebuild=rebuild, strict=True)
    except EmbedUnavailable as e:
        sys.exit(f"[anamnesis-index] embed backend unavailable ({e})")
    print(f"[anamnesis-index] re-embedded {n} file(s){' (full rebuild)' if rebuild else ''}")
