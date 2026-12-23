#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ ! -x .venv/bin/python ]]; then
  python3.12 -m venv .venv
fi

.venv/bin/pip install pytest
.venv/bin/python -m pytest tests -v --tb=short

if [[ -f scripts/test.sh ]]; then
  bash scripts/test.sh
fi
