#!/usr/bin/env bash
# Anamnesis prompt-time recall for Claude Code (UserPromptSubmit). Passes the
# hook JSON to engine/recall.py, which prints additionalContext JSON or nothing.
# Never blocks a prompt: a hang is cut at 2s and every failure exits 0.
set -uo pipefail

ENGINE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../engine" && pwd)"
for cfg in "${ANAMNESIS_ENV:-}" "$HOME/.config/anamnesis/anamnesis.env"; do
  # set -a: the env file's plain VAR= lines must reach recall.py
  [ -n "$cfg" ] && [ -f "$cfg" ] && { set -a; . "$cfg"; set +a; break; }
done
export ANAMNESIS_DIR="${ANAMNESIS_DIR:-$HOME/.anamnesis}"
# anamnesisd exits when idle; a long-open session would stay keyword-only, so
# restart it here (a stat per prompt; a second start exits at once)
backend="${ANAMNESIS_EMBED_BACKEND:-}"
if [ "${backend,,}" = fastembed ] && [ "${ANAMNESIS_DAEMON:-1}" != 0 ]; then
  rt="${XDG_RUNTIME_DIR:-/tmp/anamnesis-$(id -u)}/anamnesis/embed.sock"
  [ -S "$rt" ] || ( setsid "${ANAMNESIS_PYTHON:-python3}" "$ENGINE/anamnesisd.py" serve </dev/null >/dev/null 2>&1 & )
fi
input=$(timeout 2 cat)
# Optional Rust fast path (anamnesis build-recall). It answers only when its answer
# would be recall.py's, and fails otherwise. Older than any file its rules come
# from = built before a change: not used until rebuilt.
fast="${ANAMNESIS_RECALL_BIN:-$ENGINE/../bin/anamnesis-recall}"
for f in "$ENGINE"/{recall,mem_common,anamnesisd,embed}.py "$ENGINE"/../recall-rs/src/*.rs; do
  [ "$fast" -nt "$f" ] || fast=
done
if [ -n "$fast" ] && [ -x "$fast" ] &&
   out=$(printf '%s' "$input" | timeout 1 "$fast" 2>/dev/null); then
  [ -z "$out" ] || printf '%s\n' "$out"
  exit 0
fi
printf '%s' "$input" | timeout 2 env PYTHONPATH="$ENGINE" "${ANAMNESIS_PYTHON:-python3}" "$ENGINE/recall.py" 2>/dev/null
exit 0
