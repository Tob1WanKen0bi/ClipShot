#!/usr/bin/env bash
# Builds ClipShot for macOS on a Mac: dist/ClipShot.app and dist/ClipShot-macOS-<arch>.dmg.
# Needs Python 3.10 or newer (python.org or Homebrew). A Mac app can only be built on a Mac,
# and only for that Mac's kind of processor.
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 &&
            "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        PY="$(command -v "$c")"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "Python 3.10 or newer is needed. Install it from python.org or with: brew install python" >&2
    exit 1
fi

[ -x .venv-mac/bin/python ] || "$PY" -m venv .venv-mac
.venv-mac/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller
.venv-mac/bin/python tools/make_icon.py
# the licences go inside the app too (Contents/Resources/licenses), where the About box shows them
.venv-mac/bin/python tools/copy_licenses.py --bundle build/licenses >/dev/null
.venv-mac/bin/pyinstaller --noconfirm --windowed --name ClipShot \
    --icon assets/clipshot.icns --add-data build/licenses:licenses \
    --osx-bundle-identifier io.github.tob1wanken0bi.clipshot \
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.Qt3DCore \
    --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml \
    clipshot.pyw

APP=dist/ClipShot.app
plist() { plutil -replace "$1" "$2" "$3" "$APP/Contents/Info.plist"; }
# Finder's Get Info shows this version; PyInstaller would leave it at 0.0.0
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' clipshot/__init__.py)"
[ -n "$VERSION" ] || { echo "No __version__ in clipshot/__init__.py" >&2; exit 1; }
plist CFBundleShortVersionString -string "$VERSION"
plist CFBundleVersion -string "$VERSION"
plist NSMicrophoneUsageDescription -string "ClipShot records your microphone when you tick Microphone on the recording bar."
plist NSHighResolutionCapable -bool true
plist LSMinimumSystemVersion -string "14.4"
# With MAC_SIGN_IDENTITY set to a "Developer ID Application: …" certificate in the keychain,
# the app is signed for notarizing: hardened runtime, a secure timestamp and the entitlements.
# Without it the app signs itself: macOS then refuses it once (Privacy & Security > Open Anyway)
# and asks for its permissions again after every update.
if [ -n "${MAC_SIGN_IDENTITY:-}" ]; then
    codesign --force --deep --options runtime --timestamp \
        --entitlements installer/macos.entitlements --sign "$MAC_SIGN_IDENTITY" "$APP"
else
    codesign --force --deep --sign - "$APP"
fi

ARCH="$(uname -m)"
STAGE=dist/dmg
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
.venv-mac/bin/python tools/copy_licenses.py "$STAGE" >/dev/null   # share the licences with it
DMG="dist/ClipShot-macOS-$ARCH.dmg"
rm -f "$DMG"
hdiutil create -quiet -volname ClipShot -srcfolder "$STAGE" -format UDZO "$DMG"
rm -rf "$STAGE"
[ -z "${MAC_SIGN_IDENTITY:-}" ] || codesign --force --timestamp --sign "$MAC_SIGN_IDENTITY" "$DMG"
echo
echo "Done: $APP and $DMG"
