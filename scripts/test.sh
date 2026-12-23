#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ ! -x backend/.venv/bin/python ]]; then
  python3.12 -m venv backend/.venv
fi

backend/.venv/bin/pip install -e "./backend[dev]"

if [[ ! -d frontend/node_modules ]]; then
  if [[ -f frontend/package-lock.json ]]; then
    (cd frontend && npm ci)
  else
    (cd frontend && npm install)
  fi
fi

backend/.venv/bin/python -m pytest backend/tests -v --tb=short
(cd frontend && npm test)
