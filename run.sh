#!/bin/bash
# Run Wholesale AI Partners (Python + FastAPI) locally.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
echo "Open http://127.0.0.1:8000"
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
