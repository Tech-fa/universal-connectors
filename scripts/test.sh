#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

TARGET="${1:-all}"
case "$TARGET" in
  all | backend | frontend) ;;
  *)
    echo "usage: scripts/test.sh [backend|frontend]" >&2
    exit 2
    ;;
esac

run() {
  echo "+ $*"
  "$@"
}

# The backend tests build the Vue app, so both targets need the npm packages.
(cd frontend && npm ci)

if [[ "$TARGET" != "backend" ]]; then
  (
    cd frontend
    run npx eslint .
    run npx vue-tsc -b
    run npx vitest run
  )
fi

if [[ "$TARGET" != "frontend" ]]; then
  if [[ ! -x backend/.venv/bin/python ]]; then
    python3.12 -m venv backend/.venv
  fi
  backend/.venv/bin/pip install -e "./backend[dev]"
  (
    cd backend
    run .venv/bin/ruff check .
    run .venv/bin/mypy
    run .venv/bin/python -m pytest tests -v --tb=short
  )
fi
