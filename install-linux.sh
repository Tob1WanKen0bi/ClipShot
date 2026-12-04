#!/bin/bash
# Sets ClipShot up on Linux. Made for Rocky Linux 9 with KDE Plasma, Ubuntu and Arch Linux; works
# on most distros.
# Needs no admin rights: everything goes into this folder and your home folder.
#   - a Python virtualenv (.venv-linux) with ClipShot's packages
#   - "ClipShot" in the application menu, with Capture / Capture previous area /
#     Scrolling capture / Record video actions you can give keyboard shortcuts
#   - a check for the system packages it needs (it tells you the dnf, apt or pacman commands for
#     someone with admin rights; it never runs sudo itself)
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
missing=()     # libraries the system lacks
need=()        # packages still missing after that
unknown=()     # libraries without a package name here
admin=0        # 1 once a hint needs admin rights

# --- whose package names and commands to give (they are only ever printed, never run)
os="$([ -r /etc/os-release ] && . /etc/os-release; echo " ${ID:-} ${ID_LIKE:-} ")"
case "$os" in
    *" arch "*) FAMILY=pacman ;;
    *" debian "*|*" ubuntu "*) FAMILY=apt ;;
    *" rhel "*|*" centos "*|*" fedora "*) FAMILY=dnf ;;
    *)  if command -v pacman >/dev/null 2>&1; then FAMILY=pacman
        elif command -v apt-get >/dev/null 2>&1; then FAMILY=apt
        elif command -v dnf >/dev/null 2>&1; then FAMILY=dnf
        else FAMILY=other
        fi ;;
esac
install_cmd() {    # the command that installs packages $@
    case "$FAMILY" in
        dnf) say "    sudo dnf install $*" ;;
        apt) say "    sudo apt install $*" ;;
        pacman) say "    sudo pacman -S --needed $*" ;;
        *) say "    $* (with your distribution's package manager)" ;;
    esac
}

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
candidates=(python3.14 python3.13 python3.12 python3.11 python3.10 python3)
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
    if [ "$FAMILY" = pacman ]; then install_cmd python; else install_cmd python3; fi
    say "then run ./install-linux.sh again."
    exit 1
fi
say "$("$PY" --version) is already installed ($PY), so ClipShot uses it."

# ffmpeg that can record: EPEL's ffmpeg-free lacks the H.264 encoder ClipShot uses
ffmpeg_ok() {
    command -v ffmpeg >/dev/null 2>&1 || return 1
    local have
    have="$(ffmpeg -hide_banner -encoders 2>/dev/null; ffmpeg -hide_banner -devices 2>/dev/null)"
    [[ $have == *libx264* && $have == *x11grab* ]]
}

# --- libraries Qt's X11 and Wayland plugins load, and their packages (dnf, apt, pacman).
#     ClipShot's Qt 6 needs libxcb-cursor on X11, which a Plasma 5 desktop (Qt 5) may not
#     have; Ubuntu puts each X library in its own package, and GNOME without X11 needs few.
LIBRARIES="
libxcb-cursor.so.0       xcb-util-cursor      libxcb-cursor0       xcb-util-cursor
libxkbcommon-x11.so.0    libxkbcommon-x11     libxkbcommon-x11-0   libxkbcommon-x11
libxcb-icccm.so.4        xcb-util-wm          libxcb-icccm4        xcb-util-wm
libxcb-image.so.0        xcb-util-image       libxcb-image0        xcb-util-image
libxcb-keysyms.so.1      xcb-util-keysyms     libxcb-keysyms1      xcb-util-keysyms
libxcb-render-util.so.0  xcb-util-renderutil  libxcb-render-util0  xcb-util-renderutil
libxcb-util.so.1         xcb-util             libxcb-util1         xcb-util
libxcb-xkb.so.1          libxcb               libxcb-xkb1          libxcb
libxcb-shape.so.0        libxcb               libxcb-shape0        libxcb
libxcb-randr.so.0        libxcb               libxcb-randr0        libxcb
libxcb-xinput.so.0       libxcb               libxcb-xinput0       libxcb
libxcb-sync.so.1         libxcb               libxcb-sync1         libxcb
libxcb-xfixes.so.0       libxcb               libxcb-xfixes0       libxcb
libxcb-shm.so.0          libxcb               libxcb-shm0          libxcb
libxcb-render.so.0       libxcb               libxcb-render0       libxcb
libX11-xcb.so.1          libX11-xcb           libx11-xcb1          libx11
libxkbcommon.so.0        libxkbcommon         libxkbcommon0        libxkbcommon
libwayland-cursor.so.0   libwayland-cursor    libwayland-cursor0   wayland
libwayland-egl.so.1      libwayland-egl       libwayland-egl1      wayland
libEGL.so.1              libglvnd-egl         libegl1              libglvnd
libOpenGL.so.0           libglvnd-opengl      libopengl0           libglvnd
libGLX.so.0              libglvnd-glx         libglx0              libglvnd
libfontconfig.so.1       fontconfig           libfontconfig1       fontconfig
libdbus-1.so.3           dbus-libs            libdbus-1-3          dbus
libva.so.2               libva                libva2               libva
libva-drm.so.2           libva                libva-drm2           libva
"
package_of() {    # the package with library $1 here, or nothing if unknown
    local col
    case "$FAMILY" in dnf) col=2 ;; apt) col=3 ;; pacman) col=4 ;; *) return ;; esac
    awk -v lib="$1" -v col="$col" '$1 == lib { print $col }' <<<"$LIBRARIES"
}
have_lib() { /sbin/ldconfig -p 2>/dev/null | grep "$1" >/dev/null; }

# What Qt's screen plugins and the Qt parts ClipShot uses can't find on this computer (its own
# copies in $LIBS count), one library per line.
qt_missing() {
    local plugins qtlib
    plugins="$("$VENV/bin/python" -c 'from PySide6.QtCore import QLibraryInfo as L
print(L.path(L.LibraryPath.PluginsPath))' 2>/dev/null)" || return 0
    qtlib="$("$VENV/bin/python" -c 'from PySide6.QtCore import QLibraryInfo as L
print(L.path(L.LibraryPath.LibrariesPath))' 2>/dev/null)" || return 0
    shopt -s nullglob
    local files=("$plugins"/platforms/libqxcb.so "$plugins"/platforms/libqwayland*.so
                 "$qtlib"/libQt6{Gui,Widgets,Svg,Network,Multimedia,MultimediaWidgets}.so.6)
    shopt -u nullglob
    [ ${#files[@]} -gt 0 ] || return 0
    LD_LIBRARY_PATH="$qtlib:$LD_LIBRARY_PATH" ldd "${files[@]}" 2>/dev/null |
        sed -n 's/^[[:space:]]*\([^[:space:]]*\) => not found.*/\1/p' |
        grep -v '^lib\(Qt6\|pyside6\|shiboken6\)' | sort -u || true
}

# Copies a library out of its package into $LIBS without installing anything, so no admin
# rights are needed: dnf download and rpm2cpio (from the repositories this computer already
# uses, e.g. EPEL, where Rocky 9 gets KDE from), or apt-get download and dpkg-deb. (apt checks
# the download against its signed package lists; pacman can't fetch without admin rights.)
private_lib() {    # $1 library, e.g. libxcb-cursor.so.0   $2 its package
    local tmp f got=0
    tmp="$(mktemp -d)"
    case "$FAMILY" in
        dnf)
            if command -v dnf >/dev/null 2>&1 && command -v rpm2cpio >/dev/null 2>&1 &&
                    command -v cpio >/dev/null 2>&1 &&
                    (cd "$tmp" && dnf download -q --arch "$(uname -m)" "$2" >/dev/null 2>&1); then
                (cd "$tmp" && for r in ./*.rpm; do rpm2cpio "$r" | cpio -idm --quiet 2>/dev/null; done)
                got=1
            fi ;;
        apt)
            if command -v apt-get >/dev/null 2>&1 && command -v dpkg-deb >/dev/null 2>&1 &&
                    (cd "$tmp" && apt-get download -q "$2" >/dev/null 2>&1); then
                (cd "$tmp" && for d in ./*.deb; do dpkg-deb -x "$d" .; done)
                got=1
            fi ;;
    esac
    if [ "$got" = 1 ]; then
        mkdir -p "$LIBS"
        while IFS= read -r f; do
            cp -a "$f" "$LIBS/"          # the library and its .so.N link
        done < <(find "$tmp" \( -type f -o -type l \) -name "${1%%.so*}.so*")
    fi
    rm -rf "$tmp"
    [ -e "$LIBS/$1" ]
}

# pip into a venv made without it (Debian and Ubuntu leave pip's installer out of Python; it is in
# python3-venv, which needs admin rights): the newest pip from PyPI, checked against the SHA-256
# PyPI lists for it, which installs itself.
get_pip() {
    local tmp wheel rc
    tmp="$(mktemp -d)"
    wheel="$("$VENV/bin/python" - "$tmp" <<'PY'
import hashlib, json, os, sys, urllib.request
info = json.load(urllib.request.urlopen("https://pypi.org/pypi/pip/json", timeout=60))
file = next(f for f in info["urls"] if f["packagetype"] == "bdist_wheel")
data = urllib.request.urlopen(file["url"], timeout=300).read()
if hashlib.sha256(data).hexdigest() != file["digests"]["sha256"]:
    sys.exit("The download of pip is damaged.")
path = os.path.join(sys.argv[1], os.path.basename(file["filename"]))
with open(path, "wb") as out:
    out.write(data)
print(path)
PY
)" && "$VENV/bin/python" "$wheel/pip" install --disable-pip-version-check -q --no-index "$wheel"
    rc=$?
    rm -rf "$tmp"
    return $rc
}

# --- the virtualenv (separate from a Windows .venv, if this folder came from Windows)
if [ ! -x "$VENV/bin/python" ] ||
        ! "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null ||
        ! "$VENV/bin/python" -m pip --version >/dev/null 2>&1 ||
        { [ "$SHARED" = 1 ] && [ "$(readlink -f "$VENV/bin/python")" != "$(readlink -f "$PY")" ]; }; then
    say "Creating $VENV ..."
    rm -rf "$VENV"
    # Python packages this computer already has count; a shared copy can't rely on them, as
    # other workstations may not have them
    venv_options=(--system-site-packages)
    if [ "$SHARED" = 1 ]; then
        venv_options=()
    fi
    if ! "$PY" -m venv "${venv_options[@]}" "$VENV" >/dev/null 2>&1; then
        rm -rf "$VENV"
        say "This Python has no installer for pip, so pip is downloaded too (about 2 MB) ..."
        if ! { "$PY" -m venv --without-pip "${venv_options[@]}" "$VENV" && get_pip; }; then
            rm -rf "$VENV"
            say "Python could not create a virtual environment. Someone with admin rights can"
            say "add what it needs with:"
            case "$FAMILY" in
                apt) install_cmd python3-venv ;;
                pacman) install_cmd python ;;
                *) install_cmd python3-pip ;;
            esac
            exit 1
        fi
    fi
fi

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
        say "Downloading Qt for Python (about 150 MB) into $VENV ..."
    fi
    if [ -z "$NUMPY_VERSION" ]; then
        say "Downloading NumPy (about 20 MB) into $VENV ..."
    fi
    "$VENV/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip
    "$VENV/bin/python" -m pip install --disable-pip-version-check "${packages[@]}"
fi

# --- system libraries Qt needs: a private copy of each missing one, if that's possible here.
#     A copied library may need others in turn, so this looks again until nothing changes.
if [ "$SHARED" = 1 ]; then
    # X11's are the ones a workstation may lack even if this one has them
    for lib in libxcb-cursor.so.0 libxkbcommon-x11.so.0 libxcb-icccm.so.4 libxcb-image.so.0 \
               libxcb-keysyms.so.1 libxcb-render-util.so.0; do
        [ -e "$LIBS/$lib" ] || missing+=("$lib")
    done
fi
tried=" "
for round in 1 2 3; do
    while IFS= read -r lib; do
        [ -n "$lib" ] && missing+=("$lib")
    done < <(qt_missing)
    copied=0
    for lib in "${missing[@]}"; do
        [[ $tried == *" $lib "* ]] && continue
        tried="$tried$lib "
        [ -e "$LIBS/$lib" ] && continue
        pkg="$(package_of "$lib")"
        if [ -z "$pkg" ]; then
            unknown+=("$lib")
            continue
        fi
        say "$lib is missing; getting a private copy for ClipShot (package $pkg) ..."
        if private_lib "$lib" "$pkg"; then
            say "    done ($LIBS)"
            copied=1
        else
            say "    not possible here"
            [[ " ${need[*]} " == *" $pkg "* ]] || need+=("$pkg")
        fi
    done
    missing=()
    [ "$copied" = 1 ] || break
done

# --- icon, and the menu entry with its actions
QT_QPA_PLATFORM=offscreen "$VENV/bin/python" tools/make_icon.py >/dev/null 2>&1 || true
add_menu
chmod +x "$DIR/run.sh"
renamed=0
if [ -f "$apps/screensnap.desktop" ]; then     # the menu entry from before the rename
    rm -f "$apps/screensnap.desktop"
    renamed=1
fi
say "Added ClipShot to the application menu ($apps/clipshot.desktop)."
if [ "$renamed" = 1 ]; then
    say "The menu entry of an earlier version is gone; ClipShot takes over its settings and"
    say "captures on the first start. Keyboard shortcuts you gave that version need setting"
    say "again for ClipShot (see the end of this message)."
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
session="${XDG_SESSION_TYPE:-}"
desktop=":${XDG_CURRENT_DESKTOP:-}:"
say ""
if [ ${#need[@]} -gt 0 ]; then
    admin=1
    if [ "$FAMILY" = dnf ]; then
        say "Qt needs these system packages (xcb-util-cursor comes from EPEL):"
        say "    sudo dnf install epel-release"
    else
        say "Qt needs these system packages:"
    fi
    install_cmd "${need[@]}"
    say ""
fi
if [ ${#unknown[@]} -gt 0 ]; then
    say "Qt also looks for these libraries, which this computer lacks: ${unknown[*]}"
    say "If ClipShot doesn't start, install the packages that have them."
    say ""
fi
if [ -x ffmpeg/ffmpeg ]; then
    say "This folder has its own ffmpeg for everyone."
elif ffmpeg_ok; then
    say "$(ffmpeg -version | sed -n '1s/^\(ffmpeg version [^ ]*\).*/\1/p') is already installed, so nothing is downloaded for it."
    if [ "$SHARED" = 1 ]; then
        say "A workstation without it is offered its own download when it first needs it."
    fi
elif command -v ffmpeg >/dev/null 2>&1; then
    admin=1
    say "The ffmpeg installed here can't record: it lacks the H.264 encoder or X11 capture ClipShot"
    if [ "$FAMILY" = dnf ]; then
        say "uses. Someone with admin rights can replace it with RPM Fusion's:"
        say "    sudo dnf config-manager --set-enabled crb"
        say "    sudo dnf install epel-release"
        say "    sudo dnf install https://mirrors.rpmfusion.org/free/el/rpmfusion-free-release-9.noarch.rpm"
        say "    sudo dnf swap ffmpeg-free ffmpeg --allowerasing"
    else
        say "uses. Until it is replaced by one that has them, ClipShot offers to download its own"
        say "when you first record (about 150 MB, into your home folder)."
    fi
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
    if [ "$FAMILY" = dnf ]; then
        say "    sudo dnf config-manager --set-enabled crb"
        say "    sudo dnf install epel-release"
        say "    sudo dnf install https://mirrors.rpmfusion.org/free/el/rpmfusion-free-release-9.noarch.rpm"
        say "    sudo dnf install ffmpeg"
        say "  (RPM Fusion's ffmpeg; EPEL's ffmpeg-free lacks the H.264 encoder ClipShot uses)"
    else
        install_cmd ffmpeg
    fi
    say ""
fi
if ! command -v xdotool >/dev/null 2>&1 && [ "$session" != wayland ]; then
    admin=1
    say "Optional: this lets scrolling capture scroll by itself:"
    install_cmd xdotool
fi
if [ "$session" = wayland ]; then
    say "You are in a Wayland session: screenshots and recording work (the first recording asks"
    say "which screen to share), but scrolling capture needs an X11 session."
    case "$desktop" in
        *:KDE:*)
            say "Choose \"Plasma (X11)\" on the login screen if it's there (on Rocky 9: package"
            say "plasma-workspace-x11). Plasma 6.8 and later have no X11 session." ;;
        *:GNOME:*)
            say "GNOME 49 and later have no X11 session (so Ubuntu 25.10 and later have none). On"
            say "Ubuntu 24.04, choose \"Ubuntu on Xorg\" with the gear button on the login screen." ;;
    esac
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
run="$DIR/run.sh"
[[ $run == *" "* ]] && run="\"$run\""
case "$desktop" in
    *:KDE:*)
        if [ "${KDE_SESSION_VERSION:-}" = 5 ]; then
            say "Keyboard shortcuts: System Settings > Shortcuts > Shortcuts > Add Application... >"
        else
            say "Keyboard shortcuts: System Settings > Keyboard > Shortcuts > Add New > Application >"
        fi
        say "ClipShot, then give Capture, Capture previous area, Scrolling capture and Record video"
        say "the keys you like (Print is Spectacle's by default; take it away there first)." ;;
    *:GNOME:*)
        say "Keyboard shortcuts: Settings > Keyboard > View and Customize Shortcuts > Custom"
        say "Shortcuts. Add one for each of these commands, with the keys you like (Print is GNOME's"
        say "own screenshot key; give it another under Screenshots first):"
        for action in capture previous scroll video; do say "    $run --$action"; done ;;
    *)
        say "Keyboard shortcuts: in your desktop's keyboard settings, add custom shortcuts that run"
        say "these commands, with the keys you like:"
        for action in capture previous scroll video; do say "    $run --$action"; done ;;
esac
