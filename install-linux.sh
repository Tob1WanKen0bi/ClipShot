#!/usr/bin/env bash
# Sets ScreenSnap up on Linux. Made for Rocky Linux 9 with KDE Plasma; works on most distros.
#   - a Python virtualenv (.venv-linux) with ScreenSnap's packages
#   - "ScreenSnap" in the application menu, with Capture / Capture previous area /
#     Scrolling capture / Record video actions you can give keyboard shortcuts in KDE
#   - a check for the system packages it needs (it tells you the dnf commands; it never
#     runs sudo itself)
# Run it again any time, e.g. after moving the folder or updating ScreenSnap.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
DIR="$PWD"
VENV="$DIR/.venv-linux"

say() { printf '%s\n' "$*"; }
need=()        # dnf packages that look missing

# --- Python 3.10 or newer (Rocky 9's python3 is 3.9; python3.11/3.12 are in AppStream)
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 &&
            "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        PY="$(command -v "$c")"
        break
    fi
done
if [ -z "$PY" ]; then
    say "ScreenSnap needs Python 3.10 or newer. On Rocky Linux 9:"
    say "    sudo dnf install python3.12"
    say "then run ./install-linux.sh again."
    exit 1
fi
say "Using $("$PY" --version) ($PY)"

# --- libraries Qt's X11/Wayland platform plugins load
have_lib() { /sbin/ldconfig -p 2>/dev/null | grep -q "$1"; }
for pair in "libxcb-cursor.so.0 xcb-util-cursor" "libxkbcommon-x11.so.0 libxkbcommon-x11" \
            "libxcb-icccm.so.4 xcb-util-wm" "libxcb-image.so.0 xcb-util-image" \
            "libxcb-keysyms.so.1 xcb-util-keysyms" "libxcb-render-util.so.0 xcb-util-renderutil" \
            "libEGL.so.1 libglvnd-egl" "libfontconfig.so.1 fontconfig" \
            "libdbus-1.so.3 dbus-libs"; do
    set -- $pair
    have_lib "$1" || need+=("$2")
done

# --- the virtualenv (separate from a Windows .venv, if this folder came from Windows)
if [ ! -x "$VENV/bin/python" ] ||
        ! "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    say "Creating $VENV ..."
    rm -rf "$VENV"
    "$PY" -m venv "$VENV"
fi
say "Installing ScreenSnap's packages (about 140 MB the first time) ..."
"$VENV/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip
"$VENV/bin/python" -m pip install --disable-pip-version-check -r requirements.txt

# --- icon, and the menu entry with its actions
QT_QPA_PLATFORM=offscreen "$VENV/bin/python" tools/make_icon.py >/dev/null
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
q() { printf '"%s"' "$DIR/run.sh"; }     # quoted, so a folder with spaces works
cat > "$apps/screensnap.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=ScreenSnap
GenericName=Screenshot and screen recording
Comment=Capture, annotate and record your screen
Exec=$(q) %f
Icon=$DIR/assets/screensnap.png
Terminal=false
Categories=Graphics;Utility;
StartupWMClass=ScreenSnap
Actions=capture;previous;scroll;video;

[Desktop Action capture]
Name=Capture
Exec=$(q) --capture

[Desktop Action previous]
Name=Capture previous area
Exec=$(q) --previous

[Desktop Action scroll]
Name=Scrolling capture
Exec=$(q) --scroll

[Desktop Action video]
Name=Record video (press again to stop)
Exec=$(q) --video
EOF
chmod +x "$DIR/run.sh"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" || true
command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
command -v kbuildsycoca5 >/dev/null 2>&1 && kbuildsycoca5 >/dev/null 2>&1 || true
say "Added ScreenSnap to the application menu ($apps/screensnap.desktop)."

# --- what is still missing
say ""
if [ ${#need[@]} -gt 0 ]; then
    say "Qt needs these system packages (xcb-util-cursor comes from EPEL):"
    say "    sudo dnf install epel-release"
    say "    sudo dnf install ${need[*]}"
    say ""
fi
if ! command -v ffmpeg >/dev/null 2>&1; then
    say "For recording and exporting videos, install ffmpeg. On Rocky Linux 9 it comes from"
    say "RPM Fusion (EPEL's ffmpeg-free lacks the H.264 encoder ScreenSnap uses):"
    say "    sudo dnf config-manager --set-enabled crb"
    say "    sudo dnf install epel-release"
    say "    sudo dnf install https://mirrors.rpmfusion.org/free/el/rpmfusion-free-release-9.noarch.rpm"
    say "    sudo dnf install ffmpeg"
    say ""
fi
command -v xdotool >/dev/null 2>&1 ||
    say "Optional: 'sudo dnf install xdotool' lets scrolling capture scroll by itself."
if [ "${XDG_SESSION_TYPE:-}" = "wayland" ]; then
    say "You are in a Wayland session: screenshots work (through Spectacle), but recording and"
    say "scrolling capture need X11. For everything, pick \"Plasma (X11)\" on the login screen"
    say "(package plasma-workspace-x11)."
fi
say ""
say "Start ScreenSnap from the application menu, or with: $DIR/run.sh"
say "Keyboard shortcuts: System Settings > Keyboard > Shortcuts > Add New > Application >"
say "ScreenSnap, then give Capture, Capture previous area, Scrolling capture and Record video"
say "the keys you like (Print is Spectacle's by default; take it away there first)."
