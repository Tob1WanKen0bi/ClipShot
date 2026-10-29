#!/usr/bin/env sh
# Starts ScreenSnap from source on Linux (sets up the virtualenv on first run).
# Bind desktop shortcuts to:  ./run.sh --capture   and   ./run.sh --scroll
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
    python3 -m venv .venv
    .venv/bin/python -m pip install -q -r requirements.txt
fi
exec .venv/bin/python screensnap.pyw "$@"
