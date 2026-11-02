#!/usr/bin/env bash
# Sets ClipShot up on Linux. Made for Rocky Linux 9 with KDE Plasma; works on most distros.
# Needs no admin rights: everything goes into this folder and your home folder.
#   - a Python virtualenv (.venv-linux) with ClipShot's packages
#   - "ClipShot" in the application menu, with Capture / Capture previous area /
#     Scrolling capture / Record video actions you can give keyboard shortcuts in KDE
#   - a check for the system packages it needs (it tells you the dnf commands for someone
#     with admin rights; it never runs sudo itself)
# Run it again any time, e.g. after moving the folder or updating ClipShot.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
DIR="$PWD"
VENV="$DIR/.venv-linux"
LIBS="$VENV/lib-extra"     # private copies of missing system libraries; run.sh uses them

say() { printf '%s\n' "$*"; }
missing=()     # "library package" pairs the system lacks
need=()        # dnf packages still missing after that
admin=0        # 1 once a hint needs admin rights

# --- Python 3.9 or newer: Rocky 9's own python3 (3.9) works; a newer one is used if there
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 &&
            "$c" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
        PY="$(command -v "$c")"
        break
    fi
done
if [ -z "$PY" ]; then
    say "ClipShot needs Python 3.9 or newer, and this computer has none. Someone with admin"
    say "rights can install it with:"
    say "    sudo dnf install python3"
    say "then run ./install-linux.sh again."
    exit 1
fi
say "Using $("$PY" --version) ($PY)"

# --- libraries Qt's X11/Wayland platform plugins load. ClipShot's Qt 6 needs
#     libxcb-cursor on X11, which a Plasma 5 desktop (Qt 5) may not have.
have_lib() { /sbin/ldconfig -p 2>/dev/null | grep -q "$1"; }
for pair in "libxcb-cursor.so.0 xcb-util-cursor" "libxkbcommon-x11.so.0 libxkbcommon-x11" \
            "libxcb-icccm.so.4 xcb-util-wm" "libxcb-image.so.0 xcb-util-image" \
            "libxcb-keysyms.so.1 xcb-util-keysyms" "libxcb-render-util.so.0 xcb-util-renderutil" \
            "libEGL.so.1 libglvnd-egl" "libfontconfig.so.1 fontconfig" \
            "libdbus-1.so.3 dbus-libs"; do
    set -- $pair
    have_lib "$1" || missing+=("$pair")
done

# Copies a library out of its package into $LIBS without installing anything, so no admin
# rights are needed: dnf download (from the repositories this computer already uses, e.g.
# EPEL, where Rocky 9 gets KDE from) and rpm2cpio.
private_lib() {    # $1 library, e.g. libxcb-cursor.so.0   $2 its package
    command -v dnf >/dev/null 2>&1 && command -v rpm2cpio >/dev/null 2>&1 &&
        command -v cpio >/dev/null 2>&1 || return 1
    local tmp f
    tmp="$(mktemp -d)"
    if (cd "$tmp" && dnf download -q --arch "$(uname -m)" "$2" >/dev/null 2>&1); then
        (cd "$tmp" && for r in ./*.rpm; do rpm2cpio "$r" | cpio -idm --quiet 2>/dev/null; done)
        mkdir -p "$LIBS"
        while IFS= read -r f; do
            cp -a "$f" "$LIBS/"          # the library and its .so.N link
        done < <(find "$tmp" \( -type f -o -type l \) -name "${1%%.so*}.so*")
    fi
    rm -rf "$tmp"
    [ -e "$LIBS/$1" ]
}

# --- the virtualenv (separate from a Windows .venv, if this folder came from Windows)
if [ ! -x "$VENV/bin/python" ] ||
        ! "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
    say "Creating $VENV ..."
    rm -rf "$VENV"
    if ! "$PY" -m venv "$VENV"; then
        rm -rf "$VENV"
        say "Python could not create a virtual environment (its venv module or pip is missing)."
        say "Someone with admin rights can add it with:"
        say "    sudo dnf install python3-pip"
        exit 1
    fi
fi
for pair in "${missing[@]}"; do
    set -- $pair
    if [ -e "$LIBS/$1" ]; then
        continue
    fi
    say "$1 is missing; getting a private copy for ClipShot (package $2) ..."
    if private_lib "$1" "$2"; then
        say "    done ($LIBS)"
    else
        say "    not possible here"
        need+=("$2")
    fi
done
say "Installing ClipShot's packages (about 140 MB the first time) ..."
"$VENV/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip
"$VENV/bin/python" -m pip install --disable-pip-version-check -r requirements.txt

# --- icon, and the menu entry with its actions
QT_QPA_PLATFORM=offscreen "$VENV/bin/python" tools/make_icon.py >/dev/null
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
q() { printf '"%s"' "$DIR/run.sh"; }     # quoted, so a folder with spaces works
cat > "$apps/clipshot.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=ClipShot
GenericName=Screenshot and screen recording
Comment=Capture, annotate and record your screen
Exec=$(q) %f
Icon=$DIR/assets/clipshot.png
Terminal=false
Categories=Graphics;Utility;
StartupWMClass=ClipShot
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
renamed=0
if [ -f "$apps/screensnap.desktop" ]; then     # the menu entry from before the rename
    rm -f "$apps/screensnap.desktop"
    renamed=1
fi
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" || true
command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
command -v kbuildsycoca5 >/dev/null 2>&1 && kbuildsycoca5 >/dev/null 2>&1 || true
say "Added ClipShot to the application menu ($apps/clipshot.desktop)."
if [ "$renamed" = 1 ]; then
    say "ClipShot was called ScreenSnap before: its menu entry is gone, and ClipShot takes over"
    say "its settings and captures on the first start. Keyboard shortcuts you gave ScreenSnap"
    say "in KDE need setting again for ClipShot (see the end of this message)."
fi

# --- what is still missing
say ""
if [ ${#need[@]} -gt 0 ]; then
    admin=1
    say "Qt needs these system packages (xcb-util-cursor comes from EPEL):"
    say "    sudo dnf install epel-release"
    say "    sudo dnf install ${need[*]}"
    say ""
fi
if ! command -v ffmpeg >/dev/null 2>&1; then
    case "$(uname -m)" in
        x86_64|aarch64)
            say "Recording and exporting videos need ffmpeg. ClipShot offers to download it"
            say "(about 150 MB, into your home folder, no admin rights needed) the first time you"
            say "record or export a video. Or someone with admin rights installs it for everyone:" ;;
        *)
            say "For recording and exporting videos, someone with admin rights has to install"
            say "ffmpeg:" ;;
    esac
    admin=1
    say "    sudo dnf config-manager --set-enabled crb"
    say "    sudo dnf install epel-release"
    say "    sudo dnf install https://mirrors.rpmfusion.org/free/el/rpmfusion-free-release-9.noarch.rpm"
    say "    sudo dnf install ffmpeg"
    say "  (RPM Fusion's ffmpeg; EPEL's ffmpeg-free lacks the H.264 encoder ClipShot uses)"
    say ""
fi
if ! command -v xdotool >/dev/null 2>&1; then
    admin=1
    say "Optional: 'sudo dnf install xdotool' lets scrolling capture scroll by itself."
fi
if [ "${XDG_SESSION_TYPE:-}" = "wayland" ]; then
    say "You are in a Wayland session: screenshots work (through Spectacle), but recording and"
    say "scrolling capture need X11. For everything, pick \"Plasma (X11)\" on the login screen"
    say "(package plasma-workspace-x11)."
fi
if [ "$admin" = 1 ]; then
    say ""
    say "The sudo commands above need admin rights. Without them ClipShot still works; only"
    say "the parts named there are missing."
fi
say ""
say "Start ClipShot from the application menu, or with: $DIR/run.sh"
say "It starts minimised to the tray; start it again to open the editor."
if [ "${KDE_SESSION_VERSION:-}" = 5 ]; then
    say "Keyboard shortcuts: System Settings > Shortcuts > Shortcuts > Add Application... >"
else
    say "Keyboard shortcuts: System Settings > Keyboard > Shortcuts > Add New > Application >"
fi
say "ClipShot, then give Capture, Capture previous area, Scrolling capture and Record video"
say "the keys you like (Print is Spectacle's by default; take it away there first)."
