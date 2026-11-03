#!/bin/bash
# Sets ClipShot up on Linux. Made for Rocky Linux 9 with KDE Plasma; works on most distros.
# Needs no admin rights: everything goes into this folder and your home folder.
#   - a Python virtualenv (.venv-linux) with ClipShot's packages
#   - "ClipShot" in the application menu, with Capture / Capture previous area /
#     Scrolling capture / Record video actions you can give keyboard shortcuts in KDE
#   - a check for the system packages it needs (it tells you the dnf commands for someone
#     with admin rights; it never runs sudo itself)
# Run it again any time, e.g. after moving the folder or updating ClipShot.
#
# --shared: this folder is one copy on a server for everyone, and each workstation runs it from
# there. Run once by whoever may write to the folder; see "Sharing one copy" in the README.
set -euo pipefail
PATH="$PATH:/usr/bin:/bin"     # some workstations leave these out
cd "$(dirname "$(readlink -f "$0")")"
DIR="$PWD"
VENV="$DIR/.venv-linux"
LIBS="$VENV/lib-extra"     # private copies of missing system libraries; run.sh uses them
export LD_LIBRARY_PATH="$LIBS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
SHARED=0
if [ -e .shared ] || [ "${1:-}" = --shared ]; then
    SHARED=1
fi

say() { printf '%s\n' "$*"; }
missing=()     # "library package" pairs the system lacks
need=()        # dnf packages still missing after that
admin=0        # 1 once a hint needs admin rights

# --- the menu entry with its actions, in the home folder of whoever runs this
add_menu() {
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
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" || true
    command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
    command -v kbuildsycoca5 >/dev/null 2>&1 && kbuildsycoca5 >/dev/null 2>&1 || true
}
if [ "${1:-}" = --menu ]; then     # run.sh, for someone starting a shared copy for the first time
    add_menu
    exit 0
fi
if [ ! -w "$DIR" ]; then
    say "ClipShot can't be set up here: you can't write to $DIR."
    say "Whoever looks after this folder can run install-linux.sh."
    exit 1
fi

# --- Python 3.9 or newer: Rocky 9's own python3 (3.9) works; a newer one is used if there
#     (a shared copy uses the system's: it must be in the same place on every workstation)
PY=""
candidates=(python3.13 python3.12 python3.11 python3.10 python3)
if [ "$SHARED" = 1 ]; then
    candidates=(/usr/bin/python3)
fi
for c in "${candidates[@]}"; do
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
say "$("$PY" --version) is already installed ($PY), so ClipShot uses it."

# --- libraries Qt's X11/Wayland platform plugins load. ClipShot's Qt 6 needs
#     libxcb-cursor on X11, which a Plasma 5 desktop (Qt 5) may not have.
have_lib() { /sbin/ldconfig -p 2>/dev/null | grep "$1" >/dev/null; }

# ffmpeg that can record: EPEL's ffmpeg-free lacks the H.264 encoder ClipShot uses
ffmpeg_ok() {
    command -v ffmpeg >/dev/null 2>&1 || return 1
    local have
    have="$(ffmpeg -hide_banner -encoders 2>/dev/null; ffmpeg -hide_banner -devices 2>/dev/null)"
    [[ $have == *libx264* && $have == *x11grab* ]]
}
for pair in "libxcb-cursor.so.0 xcb-util-cursor" "libxkbcommon-x11.so.0 libxkbcommon-x11" \
            "libxcb-icccm.so.4 xcb-util-wm" "libxcb-image.so.0 xcb-util-image" \
            "libxcb-keysyms.so.1 xcb-util-keysyms" "libxcb-render-util.so.0 xcb-util-renderutil" \
            "libEGL.so.1 libglvnd-egl" "libfontconfig.so.1 fontconfig" \
            "libdbus-1.so.3 dbus-libs"; do
    set -- $pair
    # (X11's are the ones a workstation may lack even if this one has them)
    if ! have_lib "$1" || { [ "$SHARED" = 1 ] && [[ "$1" == libx* ]]; }; then
        missing+=("$pair")
    fi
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
        ! "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null ||
        { [ "$SHARED" = 1 ] && [ "$(readlink -f "$VENV/bin/python")" != "$(readlink -f "$PY")" ]; }; then
    say "Creating $VENV ..."
    rm -rf "$VENV"
    # Python packages this computer already has count; a shared copy can't rely on them, as
    # other workstations may not have them
    venv_options=(--system-site-packages)
    if [ "$SHARED" = 1 ]; then
        venv_options=()
    fi
    if ! "$PY" -m venv "${venv_options[@]}" "$VENV"; then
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
# --- Qt for Python and NumPy, tried rather than looked up: a distro's package has another name
#     than pip's. (The versions are requirements.txt's. The system's own Qt can't stand in: what
#     pip installs brings the Qt it was built for, and Plasma 5's is Qt 5.)
QT_VERSION="$("$VENV/bin/python" -c '
import PySide6, PySide6.QtWidgets, PySide6.QtSvg, PySide6.QtNetwork
import PySide6.QtMultimedia, PySide6.QtMultimediaWidgets
if PySide6.__version_info__ >= (6, 7): print(PySide6.__version__)' 2>/dev/null || true)"
NUMPY_VERSION="$("$VENV/bin/python" -c '
import numpy
if tuple(int(n) for n in numpy.__version__.split(".")[:2]) >= (1, 26): print(numpy.__version__)' \
    2>/dev/null || true)"
packages=()
if [ -n "$QT_VERSION" ]; then
    say "Qt for Python $QT_VERSION is already there, so nothing is downloaded for it."
else
    while IFS= read -r line; do packages+=("$line"); done < <(grep -i '^pyside6' requirements.txt | tr -d '\r')
fi
if [ -n "$NUMPY_VERSION" ]; then
    say "NumPy $NUMPY_VERSION is already there, so nothing is downloaded for it."
else
    while IFS= read -r line; do packages+=("$line"); done < <(grep -i '^numpy' requirements.txt | tr -d '\r')
fi
if [ ${#packages[@]} -gt 0 ]; then
    if [ -z "$QT_VERSION" ]; then
        say "Downloading Qt for Python (about 120 MB) into $VENV ..."
    fi
    if [ -z "$NUMPY_VERSION" ]; then
        say "Downloading NumPy (about 20 MB) into $VENV ..."
    fi
    "$VENV/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip
    "$VENV/bin/python" -m pip install --disable-pip-version-check "${packages[@]}"
fi

# --- icon, and the menu entry with its actions
QT_QPA_PLATFORM=offscreen "$VENV/bin/python" tools/make_icon.py >/dev/null
add_menu
chmod +x "$DIR/run.sh"
renamed=0
if [ -f "$apps/screensnap.desktop" ]; then     # the menu entry from before the rename
    rm -f "$apps/screensnap.desktop"
    renamed=1
fi
say "Added ClipShot to the application menu ($apps/clipshot.desktop)."
if [ "$renamed" = 1 ]; then
    say "ClipShot was called ScreenSnap before: its menu entry is gone, and ClipShot takes over"
    say "its settings and captures on the first start. Keyboard shortcuts you gave ScreenSnap"
    say "in KDE need setting again for ClipShot (see the end of this message)."
fi

# --- one copy for everyone: what each person would otherwise fetch or build themselves
if [ "$SHARED" = 1 ]; then
    touch .shared
    "$VENV/bin/python" -m compileall -q clipshot >/dev/null    # they can't write Python's cache
    case "$(uname -m)" in
        x86_64|aarch64)
            if [ ! -x ffmpeg/ffmpeg ] && ! ffmpeg_ok; then
                say "Downloading ffmpeg once for everyone (about 150 MB) ..."
                QT_QPA_PLATFORM=offscreen "$VENV/bin/python" tools/get_ffmpeg.py ffmpeg 2>/dev/null ||
                    say "That failed, so ClipShot offers each person their own download instead."
            fi ;;
    esac
    chmod -R a+rX,go-w .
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
if [ -x ffmpeg/ffmpeg ]; then
    say "This folder has its own ffmpeg for everyone."
elif ffmpeg_ok; then
    say "$(ffmpeg -version | sed -n '1s/^\(ffmpeg version [^ ]*\).*/\1/p') is already installed, so nothing is downloaded for it."
    if [ "$SHARED" = 1 ]; then
        say "A workstation without it is offered its own download when it first needs ffmpeg."
    fi
elif command -v ffmpeg >/dev/null 2>&1; then
    admin=1
    say "The ffmpeg installed here can't record: it lacks the H.264 encoder or X11 capture ClipShot"
    say "uses. Someone with admin rights can replace it with RPM Fusion's:"
    say "    sudo dnf config-manager --set-enabled crb"
    say "    sudo dnf install epel-release"
    say "    sudo dnf install https://mirrors.rpmfusion.org/free/el/rpmfusion-free-release-9.noarch.rpm"
    say "    sudo dnf swap ffmpeg-free ffmpeg --allowerasing"
    say ""
else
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
if [ "$SHARED" = 1 ]; then
    say "This folder is now one copy for everyone. It has to be at this same path on every"
    say "workstation, each with the same $("$PY" --version) at $PY. Everyone can start it with:"
    say "    $DIR/run.sh"
    say "which adds it to their menu. Their settings and captures stay in their home folders."
    say "To update ClipShot for everyone, unpack the new version here and run this again."
    say ""
fi
say "Start ClipShot from the application menu, or with: $DIR/run.sh"
say "It starts minimised to the tray; start it again to open the editor."
if [ "${KDE_SESSION_VERSION:-}" = 5 ]; then
    say "Keyboard shortcuts: System Settings > Shortcuts > Shortcuts > Add Application... >"
else
    say "Keyboard shortcuts: System Settings > Keyboard > Shortcuts > Add New > Application >"
fi
say "ClipShot, then give Capture, Capture previous area, Scrolling capture and Record video"
say "the keys you like (Print is Spectacle's by default; take it away there first)."
