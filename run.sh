#!/bin/sh
# Starts ClipShot from source on Linux. The first run sets it up (install-linux.sh).
# Desktop shortcuts can run:  ./run.sh --capture  --previous  --scroll  --video
PATH="$PATH:/usr/bin:/bin"     # some workstations leave these out
export PATH
cd "$(dirname "$(readlink -f "$0")")"
# system libraries install-linux.sh had to copy privately (missing, and no admin rights)
LD_LIBRARY_PATH="$PWD/.venv-linux/lib-extra${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export LD_LIBRARY_PATH
if [ ! -x .venv-linux/bin/python ] ||
        ! .venv-linux/bin/python -c "import PySide6.QtWidgets, numpy" 2>/dev/null; then
    if [ -e .shared ] || [ ! -w . ]; then
        # everyone's copy: one workstation that differs must not rebuild it for all the others
        msg="ClipShot in $PWD can't start on this computer. Most likely its Python isn't the
version the folder was set up with (see .venv-linux/pyvenv.cfg there). Whoever looks after the
folder can run install-linux.sh there again."
        echo "$msg" >&2
        [ -t 2 ] || kdialog --error "$msg" 2>/dev/null
        exit 1
    fi
    bash ./install-linux.sh || exit 1
fi
if [ -e .shared ]; then
    # each person gets the menu entry the first time they start the shared copy
    grep -qF "$PWD/run.sh" "${XDG_DATA_HOME:-$HOME/.local/share}/applications/clipshot.desktop" 2>/dev/null ||
        bash ./install-linux.sh --menu >/dev/null 2>&1
fi
exec .venv-linux/bin/python clipshot.pyw "$@"
