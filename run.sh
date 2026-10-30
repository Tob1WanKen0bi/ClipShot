#!/usr/bin/env sh
# Starts ScreenSnap from source on Linux. The first run sets it up (install-linux.sh).
# Desktop shortcuts can run:  ./run.sh --capture  --previous  --scroll  --video
cd "$(dirname "$(readlink -f "$0")")"
if [ ! -x .venv-linux/bin/python ] ||
        ! .venv-linux/bin/python -c "import PySide6.QtWidgets, numpy" 2>/dev/null; then
    bash ./install-linux.sh || exit 1
fi
exec .venv-linux/bin/python screensnap.pyw "$@"
