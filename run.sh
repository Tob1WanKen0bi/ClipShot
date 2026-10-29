#!/usr/bin/env sh
# Starts ScreenSnap from source on Linux (sets up the virtualenv on first run).
# Bind desktop shortcuts to:  ./run.sh --capture   and   ./run.sh --scroll
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
    python3 -m venv .venv
fi
# also catches packages added to requirements.txt since the first run
.venv/bin/python -c "import PySide6.QtWidgets, numpy" 2>/dev/null ||
    .venv/bin/python -m pip install -q -r requirements.txt
exec .venv/bin/python screensnap.pyw "$@"
