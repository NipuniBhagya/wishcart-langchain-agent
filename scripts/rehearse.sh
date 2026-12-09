#!/usr/bin/env bash
# OFFLINE REHEARSAL: mock IdP (:8091) + API (:8000) + agent UI (:3000).
# --fake-llm  uses a scripted LLM (no Anthropic key), for tests/e2e.py
set -euo pipefail
cd "$(dirname "$0")/.."
export THUNDERID_BASE_URL=http://localhost:8091 THUNDERID_CA_BUNDLE= THUNDERID_ISSUER=
export AGENT_CLIENT_ID=gift-agent AGENT_CLIENT_SECRET=demo-secret
[[ "${1:-}" == "--fake-llm" ]] && export DEMO_FAKE_LLM=1
trap 'kill 0' EXIT
uvicorn mock_idp.server:app --port 8091 --log-level warning &
sleep 1
uvicorn api.main:app --port 8000 --log-level warning &
uvicorn agent.app:app --port 3000 --log-level warning &
echo "REHEARSAL MODE (mock IdP). Agent UI: http://localhost:3000"
wait
