#!/bin/bash
# Start ShotCheck on this computer: the engine (the pages and the checks) and n8n (the AI manager).
# It opens the New check page in your browser. Close this window, or press Ctrl+C, to stop both.
#
# First time on a new computer: see "Run it yourself" in the README (the .env file, and the n8n workflows).

set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO" || exit 1
PY="$REPO/.venv/bin/python"
N8N="${N8N_BIN:-$(command -v n8n || echo "$HOME/tools/n8n/node_modules/.bin/n8n")}"
PORT="$(grep -E '^ENGINE_PORT=' .env 2>/dev/null | cut -d= -f2)"
PORT="${PORT:-8787}"
URL="http://127.0.0.1:$PORT/"
LOGS="${TMPDIR:-/tmp}/shotcheck"
mkdir -p "$LOGS"
PIDS=()

stop() {
  if [ ${#PIDS[@]} -gt 0 ]; then
    echo; echo "Stopping ShotCheck…"
    for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done
  fi
}
trap stop EXIT INT TERM
answers() { curl -s -o /dev/null -m 1 "$1"; }

echo "Starting ShotCheck"
echo

if answers "http://127.0.0.1:5678/healthz"; then
  echo "  n8n (the AI manager) is already running."
elif [ -x "$N8N" ]; then
  "$N8N" start >"$LOGS/n8n.log" 2>&1 &
  PIDS+=($!)
  echo "  Starting n8n (the AI manager)…"
else
  echo "  n8n isn't installed on this computer, so each photo is checked by the rules path."
fi

if answers "${URL}health"; then
  echo "  The engine is already running."
elif [ -x "$PY" ]; then
  "$PY" -m engine serve >"$LOGS/engine.log" 2>&1 &
  PIDS+=($!)
  echo "  Starting the engine…"
else
  echo "  The engine isn't set up yet: $PY is missing. See the README."
  read -r -p "Press Return to close." _; exit 1
fi

for _ in $(seq 60); do answers "${URL}health" && break; sleep 1; done
if ! answers "${URL}health"; then
  echo; echo "The engine didn't start. The last lines of its log ($LOGS/engine.log):"; echo
  tail -n 15 "$LOGS/engine.log"
  read -r -p "Press Return to close." _; exit 1
fi
for _ in $(seq 90); do answers "http://127.0.0.1:5678/healthz" && break; sleep 1; done

open "$URL" 2>/dev/null || xdg-open "$URL" 2>/dev/null
echo
echo "ShotCheck is running at $URL"
if answers "http://127.0.0.1:5678/healthz"; then
  echo "The AI manager's workflows: http://127.0.0.1:5678 (no need to open it to use ShotCheck)"
else
  echo "n8n didn't start, so photos are checked by the rules path. Its log: $LOGS/n8n.log"
fi
if [ ${#PIDS[@]} -gt 0 ]; then
  echo
  echo "Keep this window open while you use ShotCheck. Close it to stop."
  wait
fi
