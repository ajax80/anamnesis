#!/usr/bin/env bash
# Anamnesis SessionStart hook for Claude Code.
# Pulls the fleet, prints CORE (MEMORY.md), the live-state pointer (NOW.<node>.md) and the last
# maintenance report so they land in the model's context, then kicks off a
# throttled maintenance pass in the background. Wire it in via settings.json
# (see hooks/settings.snippet.json) or call it directly.
set -uo pipefail

ANAMNESIS_BIN="${ANAMNESIS_BIN:-$HOME/projects/anamnesis/bin/anamnesis}"
for cfg in "${ANAMNESIS_ENV:-}" "$HOME/.config/anamnesis/anamnesis.env"; do
  [ -n "$cfg" ] && [ -f "$cfg" ] && . "$cfg" && break
done
MEM="${ANAMNESIS_DIR:-$HOME/.anamnesis}"
NODE="${ANAMNESIS_NODE:-$(uname -n)}"

# Claude Code passes the hook JSON on stdin (source: startup|resume|clear|compact).
# Never wait on a terminal or a pipe nobody writes to.
input=""; [ -t 0 ] || input="$(timeout 3 cat 2>/dev/null)"
ENGINE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../engine" && pwd)"
if [ -n "$input" ]; then
  printf '%s' "$input" | ANAMNESIS_DIR="$MEM" ANAMNESIS_RECALL_STATE="${ANAMNESIS_RECALL_STATE:-}" \
    PYTHONPATH="$ENGINE" timeout 5 "${ANAMNESIS_PYTHON:-python3}" "$ENGINE/recall.py" reset >/dev/null 2>&1
fi

timeout 12 "$ANAMNESIS_BIN" sync pull >/dev/null 2>&1

# Skip CORE where the agent already loads MEMORY.md itself: Claude Code's
# auto-memory does for its own memory dir. ANAMNESIS_CORE_LOADED=0/1 overrides.
case "$MEM" in */.claude/projects/*/memory|*/.claude/projects/*/memory/) core_loaded=1 ;; *) core_loaded=0 ;; esac
if [ "${ANAMNESIS_CORE_LOADED:-$core_loaded}" != 1 ]; then
  printf '=== CORE (MEMORY.md) ===\n'
  cat "$MEM/MEMORY.md" 2>/dev/null || echo "(no MEMORY.md yet — write one)"
  printf '\n'
fi

printf '=== NOW (live state, read this first) ===\n'
cat "$MEM/NOW.$NODE.md" 2>/dev/null || echo "(no NOW.$NODE.md yet — write one)"

if [ -s "$MEM/SCRATCH.$NODE.md" ]; then
  printf '\n=== SCRATCH (in-flight notes from a session that did not close out — fold into NOW) ===\n'
  cat "$MEM/SCRATCH.$NODE.md"
fi

if [ -f "$MEM/_maint.md" ]; then
  printf '\n=== last maintenance ===\n'
  cat "$MEM/_maint.md"
fi

( "$ANAMNESIS_BIN" maint --maybe >/dev/null 2>&1 & )

# Semantic prompt recall needs the embedding model loaded; anamnesisd keeps it
# resident (one per user: a second start exits at once). Until it is up, or if
# it never comes up, recall is keyword-only. ANAMNESIS_DAEMON=0 opts out.
backend="${ANAMNESIS_EMBED_BACKEND:-}"
if [ "${backend,,}" = fastembed ] && [ "${ANAMNESIS_DAEMON:-1}" != 0 ]; then
  ( [ -n "${cfg:-}" ] && [ -f "$cfg" ] && { set -a; . "$cfg"; set +a; }
    export ANAMNESIS_DIR="$MEM"
    setsid "${ANAMNESIS_PYTHON:-python3}" "$ENGINE/anamnesisd.py" serve </dev/null >/dev/null 2>&1 & )
fi
