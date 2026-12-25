#!/usr/bin/env bash
# One red-herring incident, start to finish. Run `make env-up` first, or pass --recorded for a run from the evaluation.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -x .venv/bin/python ]]; then
  echo "Set up Python first: python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt" >&2
  exit 2
fi
exec .venv/bin/python -u scripts/demo.py "$@"
