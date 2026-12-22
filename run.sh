#!/usr/bin/env bash
# Start the back end on this machine (Mac or Linux). First run creates .venv
# and installs the dependencies. Then open http://localhost:8000/admin
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  PY=""
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
      PY="$candidate"
      break
    fi
  done
  if [ -z "$PY" ]; then
    echo "Python 3.11 or newer is required (on a Mac: brew install python)." >&2
    exit 1
  fi
  "$PY" -m venv .venv
fi

.venv/bin/python -m pip install --quiet -r backend/requirements.txt
cd backend
exec ../.venv/bin/python -m app
