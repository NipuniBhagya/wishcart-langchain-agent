#!/usr/bin/env bash
# Start the protected API (:8000, unless already running) and the agent UI (:3000).
set -euo pipefail
cd "$(dirname "$0")/.."
trap 'kill 0' EXIT
if curl -s -o /dev/null http://localhost:8000/audit; then
  echo "API already running on :8000 - reusing it"
else
  uvicorn api.main:app --port 8000 --log-level warning &
  sleep 1
fi
uvicorn agent.app:app --port 3000 --log-level warning &
echo "Agent UI: http://localhost:3000   (Ctrl+C stops what this script started)"
wait
