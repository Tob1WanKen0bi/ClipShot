"""Updates: a few seconds after ClipShot starts, it asks GitHub for the newest release, and if
that is newer than this copy, offers to install it. No internet, or no answer: nothing happens.

Nothing is checked while RELEASES is empty. To publish an update: raise __version__ in
clipshot/__init__.py, build, and make a GitHub release in the RELEASES repository tagged
v<version> (e.g. v0.2.0) with these files:
    ClipShot.exe                    Windows, from build.bat onefile
    ClipShot-macOS-arm64.dmg        Mac, from build-mac.sh (ClipShot-macOS-x86_64.dmg for Intel)
    ClipShot-linux.tar.gz           Linux: the source with a ClipShot/ folder at the top
The release's text is shown as what's new. Drafts and pre-releases are never offered.

How each kind of copy installs it:
- Windows, the one-file ClipShot.exe: the new exe takes the old one's place. The old one is
  renamed ClipShot.exe.old (a running program can be renamed but not overwritten) and deleted
  on the next start. A folder that needs admin rights (Program Files) asks for them once.
- Mac, ClipShot.app: the app from the disk image replaces it.
- Linux, a folder set up with install-linux.sh: the new files are copied over it; a shared one
  is made readable for everyone again. Someone who can't change the folder is never asked.
- Anything else (running from source, a git checkout, the Windows folder build): the button
  opens the release page instead.
Every download is checked against the SHA-256 GitHub lists for it before anything changes.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QTextBrowser, QVBoxLayout)

from . import __version__, media
from .ffmpeg_setup import _use_system_proxy

RELEASES = "Tob1WanKen0bi/ClipShot"   # "owner/repository" whose latest release is the newest ClipShot
ROOT = Path(__file__).resolve().parent.parent
WIN_ASSET = "ClipShot.exe"
LINUX_ASSET = "ClipShot-linux.tar.gz"
AFTER = "--after-update"   # what the new copy is started with


def latest_url() -> str:
    return f"https://api.github.com/repos/{RELEASES}/releases/latest" if RELEASES else ""


def mac_asset() -> str:
    return f"ClipShot-macOS-{platform.machine()}.dmg"


# ------------------------------------------------------------ versions
def version_of(text: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"[vV]?(\d+(?:\.\d+)*)", (text or "").strip())
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def is_newer(tag: str, current: str = __version__) -> bool:
    new, cur = version_of(tag), version_of(current)
    if new is None or cur is None:
        return False
    n = max(len(new), len(cur))
    return new + (0,) * (n - len(new)) > cur + (0,) * (n - len(cur))


# ------------------------------------------------------------ this copy
def mac_bundle() -> Path | None:
    for p in Path(sys.executable).resolve().parents:
        if p.suffix == ".app":
            return p
    return None


def writable(folder: Path) -> bool:
    """Tried, not asked: on Windows, os.access says yes to Program Files."""
    probe = folder / f".clipshot-write-test-{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def how() -> str:
    """"windows", "mac" or "linux": installs itself. "page": opens the release page.
    "": says nothing (a shared Linux folder this person can't change)."""
    frozen = getattr(sys, "frozen", False)
    if media.IS_WIN:
        # the one-file build unpacks itself elsewhere; the folder build runs where it is
        one_file = frozen and Path(getattr(sys, "_MEIPASS", "")).resolve() != \
            Path(sys.executable).resolve().parent
        return "windows" if one_file else "page"
    if media.IS_MAC:
        return "mac" if frozen and mac_bundle() is not None else "page"
    if not writable(ROOT):
        return ""
    if (ROOT / "run.sh").exists() and (ROOT / ".venv-linux").is_dir() and not (ROOT / ".git").exists():
        return "linux"
    return "page"


def target(kind: str) -> Path:
    """What an install replaces."""
    if kind == "windows":
        return Path(sys.executable).resolve()
    if kind == "mac":
        return mac_bundle()
    return ROOT


def pick_asset(release: dict, kind: str) -> dict | None:
    """The file of the release for this kind of copy, if GitHub lists its SHA-256."""
    name = {"windows": WIN_ASSET, "mac": mac_asset(), "linux": LINUX_ASSET}.get(kind)
    for a in release.get("assets") or []:
        if isinstance(a, dict) and a.get("name") == name and a.get("browser_download_url") \
                and re.fullmatch(r"sha256:[0-9a-f]{64}", str(a.get("digest", ""))):
            return a
    return None


def clean_up() -> None:
    """What the last install left behind: the old exe, or the old Mac app."""
    kind = how()
    if kind == "windows":
        exe = target(kind)
        for leftover in (exe.with_name(exe.name + ".old"), exe.with_name(exe.name + ".download")):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass       # in Program Files: the next install removes it, with admin rights
    elif kind == "mac":
        shutil.rmtree(target(kind).with_name(".ClipShot-old.app"), ignore_errors=True)


# ------------------------------------------------------------ checking
class Checker(QObject):
    """Asks GitHub once for the latest release. found(release) when it is newer than this copy.
    Otherwise nothing(why): "" when this copy is the newest, else what went wrong (no connection,
    a slow one, an answer it can't read). Starting at sign-in listens only for found; the button
    in Settings shows either."""
    found = Signal(dict)
    nothing = Signal(str)

    def __init__(self, parent=None, url: str | None = None) -> None:
        super().__init__(parent)
        self.url = latest_url() if url is None else url
        self.net: QNetworkAccessManager | None = None
        self._reply: QNetworkReply | None = None

    def start(self) -> None:
        if not self.url:
            self.nothing.emit("This copy of ClipShot doesn't look for updates.")
            return
        _use_system_proxy()
        self.net = QNetworkAccessManager(self)
        req = QNetworkRequest(QUrl(self.url))
        req.setHeader(QNetworkRequest.UserAgentHeader, "ClipShot")
        req.setRawHeader(b"Accept", b"application/vnd.github+json")
        req.setTransferTimeout(20000)
        self._reply = self.net.get(req)
        self._reply.finished.connect(self._done)

    def _done(self) -> None:
        reply, self._reply = self._reply, None
        if reply is None:
            return
        reply.deleteLater()
        if reply.error() != QNetworkReply.NoError:
            self.nothing.emit("ClipShot couldn't reach GitHub. Check the internet connection and "
                              "try again later.")
            return
        try:
            release = json.loads(bytes(reply.readAll()).decode("utf-8"))
        except ValueError:
            self.nothing.emit("GitHub's answer couldn't be read. Try again later.")
            return
        if isinstance(release, dict) and not release.get("draft") \
                and not release.get("prerelease") and is_newer(str(release.get("tag_name", ""))):
            self.found.emit(release)
        else:
            self.nothing.emit("")


# ------------------------------------------------------------ installing
def install_windows(new: Path, exe: Path, sha256: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("The update's checksum is missing.")
    old = exe.with_name(exe.name + ".old")
    if not writable(exe.parent):
        _install_windows_as_admin(new, exe, old, sha256)
        return
    old.unlink(missing_ok=True)
    os.replace(exe, old)                 # allowed while it runs; overwriting it isn't
    try:
        shutil.move(str(new), str(exe))
    except OSError:
        os.replace(old, exe)
        raise


def admin_script(new: Path, exe: Path, old: Path, sha256: str) -> str:
    """What runs with admin rights. The download sits in the user's temp folder, which any
    program of theirs can change. So it is copied into the program's folder first, which only
    admins can change, and that copy is checked before it takes the old exe's place."""
    q = lambda p: "'" + str(p).replace("'", "''") + "'"           # noqa: E731
    staged = exe.with_name(exe.name + ".new")
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$exe = {q(exe)}; $old = {q(old)}; $new = {q(new)}; $staged = {q(staged)}\n"
        "Copy-Item -LiteralPath $new -Destination $staged -Force\n"
        "$hash = (Get-FileHash -LiteralPath $staged -Algorithm SHA256).Hash.ToLower()\n"
        f"if ($hash -ne '{sha256}') {{ Remove-Item -LiteralPath $staged -Force; "
        "throw 'The download changed after it was checked.' }\n"
        "if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Force }\n"
        "Rename-Item -LiteralPath $exe -NewName (Split-Path $old -Leaf)\n"
        "try { Rename-Item -LiteralPath $staged -NewName (Split-Path $exe -Leaf) }\n"
        "catch { Rename-Item -LiteralPath $old -NewName (Split-Path $exe -Leaf); throw }\n")


def _install_windows_as_admin(new: Path, exe: Path, old: Path, sha256: str) -> None:
    script = admin_script(new, exe, old, sha256)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    outer = ("Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "
             f"'-NoProfile','-NonInteractive','-EncodedCommand','{encoded}'")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", outer],
                   capture_output=True, timeout=600, creationflags=media.NO_WINDOW)
    if _sha256(exe) != sha256:
        raise PermissionError(f"Windows didn't allow replacing {exe}. "
                              "Installing there needs administrator rights.")
    new.unlink(missing_ok=True)


def install_mac(dmg: Path, app: Path) -> None:
    if not writable(app.parent):
        raise PermissionError(f"ClipShot can't change {app.parent}.")
    mount = Path(tempfile.mkdtemp(prefix="clipshot-update-"))
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-quiet",
                    "-mountpoint", str(mount), str(dmg)], check=True, capture_output=True, timeout=180)
    try:
        src = mount / "ClipShot.app"
        if not src.is_dir():
            raise ValueError("The disk image has no ClipShot.app in it.")
        new, old = app.with_name(".ClipShot-new.app"), app.with_name(".ClipShot-old.app")
        for p in (new, old):
            shutil.rmtree(p, ignore_errors=True)
        subprocess.run(["ditto", str(src), str(new)], check=True, capture_output=True, timeout=600)
        os.rename(app, old)              # deleted on the next start, once nothing runs from it
        try:
            os.rename(new, app)
        except OSError:
            os.rename(old, app)
            raise
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", str(mount)], capture_output=True, timeout=120)
        try:
            mount.rmdir()
        except OSError:
            pass


KEEP = {".venv-linux", "ffmpeg", ".shared", ".git"}     # this computer's, not the release's


def install_linux(archive: Path, root: Path) -> None:
    """The files come out of the archive one by one, written by us: no link, absolute path or
    .. in it decides where anything goes. They are copied over the folder only once all of them
    came out."""
    with tempfile.TemporaryDirectory(prefix="clipshot-update-") as tmp:
        tmp = Path(tmp)
        files = []
        with tarfile.open(archive, "r:gz") as t:
            for m in t:
                parts = Path(m.name).parts
                if not parts or parts[0] != "ClipShot" or m.name.startswith("/") or ".." in parts:
                    raise ValueError(f"The update has an unexpected file in it: {m.name}")
                if m.isdir():
                    continue
                if not m.isfile():
                    raise ValueError(f"The update has a link in it: {m.name}")
                rel = Path(*parts[1:])
                if rel.parts[0] in KEEP:
                    continue
                dest = tmp / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with t.extractfile(m) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                files.append((rel, 0o755 if m.mode & 0o111 else 0o644))
        if not (tmp / "clipshot.pyw").is_file() or not (tmp / "clipshot" / "__init__.py").is_file():
            raise ValueError("The update isn't a ClipShot folder.")
        for rel, mode in files:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_dest = dest.with_name(dest.name + ".clipshot-new")
            shutil.copyfile(tmp / rel, tmp_dest)
            os.chmod(tmp_dest, mode)
            os.replace(tmp_dest, dest)
    if (root / ".shared").exists():      # what install-linux.sh --shared does after setting up
        py = root / ".venv-linux" / "bin" / "python"
        if py.exists():
            subprocess.run([str(py), "-m", "compileall", "-q", str(root / "clipshot")],
                           capture_output=True, timeout=300)
        subprocess.run(["chmod", "-R", "a+rX,go-w", str(root)], capture_output=True, timeout=300)


def install(kind: str, download: Path, sha256: str, where: Path) -> tuple[str, list[str]]:
    """Puts the downloaded release in place of where; returns how to start the new copy."""
    if kind == "windows":
        install_windows(download, where, sha256)
        return str(where), [AFTER]
    if kind == "mac":
        install_mac(download, where)
        return "open", ["-n", str(where), "--args", AFTER]
    install_linux(download, where)
    return str(where / "run.sh"), [AFTER]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


# ------------------------------------------------------------ asking
class UpdateDialog(QDialog):
    """Install, Not now (Esc) or Skip this version. Enter installs. choice afterwards: "restart"
    (installed: start relaunch once ClipShot has closed), "page", "skip" or "later"."""

    def __init__(self, release: dict, parent=None, kind: str | None = None,
                 where: Path | None = None) -> None:
        super().__init__(parent)
        self.release = release
        self.kind = how() if kind is None else kind
        self.where = where
        self.asset = pick_asset(release, self.kind)
        self.choice = "later"
        self.relaunch: tuple[str, list[str]] | None = None
        self.error: str | None = None
        self.net: QNetworkAccessManager | None = None
        self._reply: QNetworkReply | None = None
        self._file = None
        self._hash = None
        self.part: Path | None = None
        self.version = str(release.get("tag_name", "")).lstrip("vV")

        self.setWindowTitle("ClipShot update")
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        self.label = QLabel(f"<b>ClipShot {self.version} is available.</b> "
                            f"You have {__version__}.")
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        notes = str(release.get("body") or "").strip()
        self.notes = None
        if notes:
            self.notes = QTextBrowser()
            self.notes.setOpenExternalLinks(True)
            self.notes.setMarkdown(notes)
            self.notes.setMaximumHeight(220)
            lay.addWidget(self.notes)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        self.skip = QPushButton("Skip this version")
        self.skip.setToolTip("Don't ask again until there's a newer one")
        self.skip.clicked.connect(self._skip)
        self.later = QPushButton("Not now")
        self.later.clicked.connect(self.reject)
        self.go = QPushButton("Install" if self.asset else "Open download page")
        self.go.clicked.connect(self._go)
        for b in (self.skip, self.later):
            b.setAutoDefault(False)
        self.go.setDefault(True)
        row.addWidget(self.skip)
        row.addStretch(1)
        row.addWidget(self.later)
        row.addWidget(self.go)
        lay.addLayout(row)
        self.go.setFocus()

    def _skip(self) -> None:
        self.choice = "skip"
        self.reject()

    def _open_page(self) -> None:
        url = str(self.release.get("html_url") or f"https://github.com/{RELEASES}/releases")
        QDesktopServices.openUrl(QUrl(url))
        self.choice = "page"
        self.accept()

    # Signals go to bound methods, never lambdas holding the dialog (see ffmpeg_setup).
    def _go(self) -> None:
        if not self.asset or self.error:
            self._open_page()
            return
        where = self.where or target(self.kind)
        if self.kind == "windows" and writable(where.parent):
            self.part = where.with_name(where.name + ".download")     # same drive: a rename
        else:
            self.part = Path(tempfile.mkdtemp(prefix="clipshot-update-")) / self.asset["name"]
        try:
            self._file = open(self.part, "wb")
        except OSError as err:
            self._fail(str(err))
            return
        self._hash = hashlib.sha256()
        self.label.setText(f"Downloading ClipShot {self.version} …")
        self.bar.setRange(0, 0)
        self.bar.show()
        self.skip.hide()
        self.go.setEnabled(False)
        self.later.setText("Cancel")
        _use_system_proxy()
        self.net = QNetworkAccessManager(self)
        self.net.setRedirectPolicy(QNetworkRequest.NoLessSafeRedirectPolicy)  # GitHub redirects
        req = QNetworkRequest(QUrl(self.asset["browser_download_url"]))
        req.setHeader(QNetworkRequest.UserAgentHeader, "ClipShot")
        req.setRawHeader(b"Accept", b"application/octet-stream")
        self._reply = self.net.get(req)
        self._reply.readyRead.connect(self._write)
        self._reply.downloadProgress.connect(self._progress)
        self._reply.finished.connect(self._downloaded)

    def _write(self) -> None:
        if self._reply is not None and self._file is not None:
            data = bytes(self._reply.readAll())
            self._file.write(data)
            self._hash.update(data)

    def _progress(self, got: int, total: int) -> None:
        if total > 0 and self._reply is not None:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(got * 1000 / total))
            self.label.setText(f"Downloading ClipShot {self.version} …  "
                               f"{got / 1e6:.0f} of {total / 1e6:.0f} MB")

    def _downloaded(self) -> None:
        reply = self._reply
        if reply is None:                  # cancelled
            return
        self._write()
        self._file.close()
        self._file = None
        self._reply = None
        reply.deleteLater()
        if reply.error() != QNetworkReply.NoError:
            self._fail(f"The download failed: {reply.errorString()}")
            return
        expected = self.asset["digest"].split(":", 1)[1]
        if self._hash.hexdigest() != expected:
            self._fail("The download is damaged (its checksum doesn't match). Nothing was changed.")
            return
        self.label.setText(f"Installing ClipShot {self.version} …")
        self.bar.setRange(0, 0)
        try:
            self.relaunch = install(self.kind, self.part, expected, self.where or target(self.kind))
        except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as err:
            self._fail(f"Installing didn't work: {err}")
            return
        self._remove_part()
        self.choice = "restart"
        self.accept()

    def _remove_part(self) -> None:
        if self.part is not None:
            try:
                self.part.unlink(missing_ok=True)
                if self.part.parent.name.startswith("clipshot-update-"):
                    self.part.parent.rmdir()
            except OSError:
                pass

    def _stop(self) -> None:
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        if self._file is not None:
            self._file.close()
            self._file = None
        self._remove_part()

    def _fail(self, message: str) -> None:
        self._stop()
        self.error = message
        self.bar.hide()
        self.label.setText(message)
        self.go.setText("Open download page")
        self.go.setEnabled(True)
        self.later.setText("Close")

    def reject(self) -> None:              # Not now, Cancel, Esc or closing the window
        self._stop()
        super().reject()
