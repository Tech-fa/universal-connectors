#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# CI runs "backend" and "frontend" as two parallel jobs. No argument runs both.
TARGET="${1:-all}"
case "$TARGET" in
  all | backend) ;;
  frontend) exec bash scripts/test.sh frontend ;;
  *)
    echo "usage: scripts/ci.sh [backend|frontend]" >&2
    exit 2
    ;;
esac

if [[ ! -x .venv/bin/python ]]; then
  python3.12 -m venv .venv
fi

.venv/bin/pip install pytest
.venv/bin/python -m pytest tests -v --tb=short

if [[ -f scripts/test.sh ]]; then
  bash scripts/test.sh "$TARGET"
fi
