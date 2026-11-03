"""Getting ffmpeg when it is missing.

ClipShot doesn't ship ffmpeg. The first time a recording or an export needs it and none is
installed, ClipShot asks, then downloads a build, checks it against the published SHA-256
and unpacks only the ffmpeg program into its own app data folder. Nothing is installed
system-wide, so no admin rights are needed.

- Windows: the gyan.dev build (the one ffmpeg.org links to, and what winget installs).
- Linux (x86-64 and ARM64): BtbN's static build from GitHub (also linked from ffmpeg.org),
  which has what recording needs (x11grab, PulseAudio, H.264) and runs on glibc 2.28+,
  e.g. Rocky Linux 8 and 9.
- macOS (Apple Silicon and Intel): Martin Riedl's static build. ffmpeg.org's only link for a Mac
  is to builds for Intel. The checksum comes from the same site as the file, so the build's
  Apple signature must also name its publisher. The site's "latest" links don't cover this
  file, so the newest release is read from its page.
"""
from __future__ import annotations

import hashlib
import lzma
import os
import platform
import re
import shutil
import subprocess
import tarfile
import zipfile

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import (QNetworkAccessManager, QNetworkProxyFactory, QNetworkReply,
                               QNetworkRequest)
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import media

WIN_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
LINUX_URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
LINUX_BUILD = {"x86_64": "linux64", "amd64": "linux64", "aarch64": "linuxarm64",
               "arm64": "linuxarm64"}.get(platform.machine().lower())
MAC_SITE = "https://ffmpeg.martin-riedl.de"
MAC_ARCH = {"arm64": "arm64", "x86_64": "amd64"}.get(platform.machine().lower())
MAC_PUBLISHER = "KU3N25YGLU"                        # Apple's id for "Martin Riedl"
if media.IS_WIN:
    CHECKSUM_URL = WIN_URL + ".sha256"
    SOURCE, SIZE_HINT = "gyan.dev", "about 115 MB"
    SELF_INSTALL = "You can also install it yourself with:  winget install Gyan.FFmpeg"
elif media.IS_MAC:
    CHECKSUM_URL = ""                               # found on the site's page: see mac_release
    SOURCE, SIZE_HINT = "ffmpeg.martin-riedl.de", "about 30 MB"
    SELF_INSTALL = "You can also install it yourself with:  brew install ffmpeg"
else:
    CHECKSUM_URL = LINUX_URL + "checksums.sha256"   # lists every build with its SHA-256
    SOURCE, SIZE_HINT = "GitHub", "about 150 MB"
    SELF_INSTALL = ("Someone with admin rights can also install it with the package manager "
                    "(on Rocky Linux 9: ffmpeg from RPM Fusion).")


def can_download() -> bool:
    if media.IS_MAC:
        return MAC_ARCH is not None
    return media.IS_WIN or LINUX_BUILD is not None


def mac_release(page: str) -> str | None:
    """The URL of the newest release build, from the site's page. Numbered folders are
    releases ("1789931890_9.0.2"); snapshots of work in progress are named "..._N-128220-...";
    the number in front is when it was built."""
    pattern = rf'/download/macos/{MAC_ARCH}/(\d+)_\d[\d.]*/ffmpeg\.zip(?=")'
    best = max(re.finditer(pattern, page), key=lambda m: int(m.group(1)), default=None)
    return MAC_SITE + best.group(0) if best else None


def mac_signature_ok(path) -> bool:
    """Signed through Apple, by the publisher we mean to download from."""
    # the "=" says this is the rule itself; without it, codesign takes it for a file holding one
    rule = f'=anchor apple generic and certificate leaf[subject.OU] = "{MAC_PUBLISHER}"'
    return subprocess.run(["codesign", "--verify", "--strict", "-R", rule, str(path)],
                          capture_output=True, timeout=30).returncode == 0


def pick_build(checksums: str, url: str = "") -> tuple[str, str] | None:
    """(SHA-256, URL) of the build to download, read from the published checksum file.
    url: the build that file belongs to, on macOS."""
    if media.IS_WIN or media.IS_MAC:
        m = re.search(r"\b[0-9a-fA-F]{64}\b", checksums)
        return (m.group(0).lower(), url or WIN_URL) if m else None
    # newest release build, e.g. "ffmpeg-n9.0-latest-linux64-gpl-9.0.tar.xz" (not master,
    # not the -shared variant, which needs its libraries next to it)
    pattern = (r"^([0-9a-fA-F]{64})\s+\*?(ffmpeg-n(\d+)\.(\d+)-latest-"
               + re.escape(LINUX_BUILD or "?") + r"-gpl-[\d.]+\.tar\.xz)\s*$")
    best = None
    for m in re.finditer(pattern, checksums, re.M):
        version = (int(m.group(3)), int(m.group(4)))
        if best is None or version > best[0]:
            best = (version, m.group(1).lower(), m.group(2))
    if best is None:
        return None
    return best[1], CHECKSUM_URL.rsplit("/", 1)[0] + "/" + best[2]


def ensure_ffmpeg(settings, parent=None, purpose: str = "record and export videos") -> str | None:
    """The ffmpeg to use. If there is none, offer to download it. Returns None when the user
    declines or the download fails (they have been told why)."""
    exe = media.find_ffmpeg(settings.ffmpeg_path)
    if exe:
        return exe
    if not can_download():
        QMessageBox.information(parent, "ClipShot", media.INSTALL_HINT)
        return None
    if not ask_install(parent, purpose):
        return None
    return install(parent)


def ask_install(parent, purpose: str) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle("ClipShot")
    box.setIcon(QMessageBox.Question)
    box.setText(f"ClipShot needs ffmpeg to {purpose}.")
    box.setInformativeText(
        f"ffmpeg is free. ClipShot can download it for you now ({SIZE_HINT}, from {SOURCE}) "
        "and keep it in its own folder; nothing else on your computer changes, and no admin "
        f"rights are needed.\n\n{SELF_INSTALL}")
    install_btn = box.addButton("Download and install", QMessageBox.AcceptRole)
    box.addButton(QMessageBox.Cancel)
    box.setDefaultButton(install_btn)
    box.exec()
    return box.clickedButton() is install_btn


def install(parent=None) -> str | None:
    """Download and set up ffmpeg with a progress dialog. Returns its path, or None."""
    dlg = DownloadDialog(parent)
    dlg.exec()
    if dlg.error:
        QMessageBox.warning(parent, "ClipShot",
                            f"ffmpeg could not be installed.\n\n{dlg.error}\n\nYou can try "
                            f"again. {SELF_INSTALL}")
    return dlg.result_path


_proxy_set = False


def _use_system_proxy() -> None:
    """Go through the system's proxy (company networks). Only once: setting it again replaces
    a factory an earlier download's connection may still hold."""
    global _proxy_set
    if not _proxy_set:
        QNetworkProxyFactory.setUseSystemConfiguration(True)
        _proxy_set = True


class DownloadDialog(QDialog):
    def __init__(self, parent=None, folder=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Installing ffmpeg")
        self.setWindowModality(Qt.ApplicationModal)
        self.setMinimumWidth(420)
        self.result_path: str | None = None
        self.error: str | None = None
        self._cancelled = False
        self._reply: QNetworkReply | None = None
        self._file = None
        self._expected = ""
        self._mac_url = ""
        self.dir = folder or media.managed_dir()
        self.part = self.dir / "download.part"
        self.exe_name = "ffmpeg.exe" if media.IS_WIN else "ffmpeg"
        self.new = self.dir / ("ffmpeg-new.exe" if media.IS_WIN else "ffmpeg-new")

        lay = QVBoxLayout(self)
        self.label = QLabel(f"Connecting to {SOURCE} …")
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(cancel)
        lay.addWidget(self.label)
        lay.addWidget(self.bar)
        lay.addLayout(row)

        _use_system_proxy()
        self.net = QNetworkAccessManager(self)
        # gyan.dev and GitHub answer with a redirect to the file. Set on the manager, not as a
        # request attribute: PySide 6.9 loses the attribute, and pip may pick an older PySide
        # for an older Python.
        self.net.setRedirectPolicy(QNetworkRequest.NoLessSafeRedirectPolicy)
        QTimer.singleShot(0, self._start)

    # ------------------------------------------------------------ steps
    def _get(self, url: str) -> QNetworkReply:
        req = QNetworkRequest(QUrl(url))
        req.setHeader(QNetworkRequest.UserAgentHeader, "ClipShot")
        self._reply = self.net.get(req)
        return self._reply

    # Signals go to bound methods, never to lambdas holding the dialog: a lambda kept alive
    # by a reply would release the dialog while Qt is destroying that very reply (a crash).
    def _start(self) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            self._fail(str(err))
            return
        if media.IS_MAC:
            self._get(MAC_SITE + "/").finished.connect(self._got_mac_page)
        else:
            self._get(CHECKSUM_URL).finished.connect(self._got_checksum)

    def _got_mac_page(self) -> None:
        reply = self._reply
        if reply is None or self._failed(reply):
            return
        self._mac_url = mac_release(bytes(reply.readAll()).decode("utf-8", "replace")) or ""
        reply.deleteLater()
        self._reply = None
        if not self._mac_url:
            self._fail("The download could not be found on the site.")
            return
        self._get(self._mac_url + ".sha256").finished.connect(self._got_checksum)

    def _got_checksum(self) -> None:
        reply = self._reply
        if reply is None or self._failed(reply):
            return
        build = pick_build(bytes(reply.readAll()).decode("ascii", "replace"), self._mac_url)
        reply.deleteLater()
        self._reply = None
        if not build:
            self._fail("The checksum of the download could not be read.")
            return
        self._expected, url = build
        try:
            self._file = open(self.part, "wb")
        except OSError as err:
            self._fail(str(err))
            return
        self.label.setText("Downloading ffmpeg …")
        reply = self._get(url)
        reply.readyRead.connect(self._write)
        reply.downloadProgress.connect(self._progress)
        reply.finished.connect(self._downloaded)

    def _write(self) -> None:
        if self._reply is not None and self._file is not None and not self._cancelled:
            self._file.write(bytes(self._reply.readAll()))

    def _progress(self, got: int, total: int) -> None:
        if total > 0 and not self._cancelled:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(got * 1000 / total))
            self.label.setText(f"Downloading ffmpeg …  {got / 1e6:.0f} of {total / 1e6:.0f} MB")

    def _downloaded(self) -> None:
        reply = self._reply
        if reply is None:              # aborted by Cancel or an error
            return
        self._write()
        if self._file is not None:
            self._file.close()
            self._file = None
        if self._failed(reply):
            return
        reply.deleteLater()
        self._reply = None
        self.label.setText("Checking and unpacking …")
        self.bar.setRange(0, 0)
        QApplication.processEvents()
        if self._cancelled:            # Cancel clicked just now
            return
        try:
            self.result_path = self._unpack()
        except (OSError, ValueError, EOFError, zipfile.BadZipFile, tarfile.TarError,
                lzma.LZMAError, subprocess.SubprocessError) as err:
            self._fail(str(err))
            return
        self.accept()

    def _unpack(self) -> str:
        digest = hashlib.sha256()
        with open(self.part, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != self._expected:
            raise ValueError("The download is damaged (its checksum does not match).")
        if media.IS_WIN:
            self._unzip()
        elif media.IS_MAC:
            self._unzip_mac()
        else:
            self._untar()
        r = subprocess.run([str(self.new), "-hide_banner", "-version"], capture_output=True,
                           timeout=30, creationflags=media.NO_WINDOW)
        if r.returncode != 0:
            self.new.unlink(missing_ok=True)
            raise ValueError("The downloaded ffmpeg does not start.")
        exe = self.dir / self.exe_name
        os.replace(self.new, exe)
        self.part.unlink(missing_ok=True)
        return str(exe)

    def _unzip(self) -> None:
        with zipfile.ZipFile(self.part) as z:
            names = z.namelist()
            member = next((n for n in names if n.lower().endswith("/bin/ffmpeg.exe")), None)
            if member is None:
                raise ValueError("The download has no ffmpeg.exe in it.")
            with z.open(member) as src, open(self.new, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            lic = next((n for n in names if _is_license(n)), None)
            if lic:
                (self.dir / "LICENSE.txt").write_bytes(z.read(lic))

    def _unzip_mac(self) -> None:
        with zipfile.ZipFile(self.part) as z:
            member = next((n for n in z.namelist() if n.rsplit("/", 1)[-1] == "ffmpeg"), None)
            if member is None:
                raise ValueError("The download has no ffmpeg in it.")
            with z.open(member) as src, open(self.new, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
        os.chmod(self.new, 0o755)
        if not mac_signature_ok(self.new):
            self.new.unlink(missing_ok=True)
            raise ValueError("The download isn't signed by its publisher.")

    def _untar(self) -> None:
        """Only bin/ffmpeg and the licence come out, written by us: nothing in the archive
        decides where files go."""
        found = False
        with tarfile.open(self.part, "r:xz") as t:
            for m in t:                # one pass: an .xz archive can't seek back cheaply
                if not m.isfile():
                    continue
                if m.name.endswith("/bin/ffmpeg"):
                    with t.extractfile(m) as src, open(self.new, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                    found = True
                elif _is_license(m.name) and m.size < 1 << 20:
                    with t.extractfile(m) as src:
                        (self.dir / "LICENSE.txt").write_bytes(src.read())
        if not found:
            raise ValueError("The download has no ffmpeg in it.")
        os.chmod(self.new, 0o755)

    # ------------------------------------------------------------ ending
    def _failed(self, reply: QNetworkReply) -> bool:
        if self._cancelled:
            return True
        if reply.error() != QNetworkReply.NoError:
            self._fail(f"Download failed: {reply.errorString()}")
            return True
        return False

    def _fail(self, message: str) -> None:
        self.error = message
        self._stop()
        QDialog.reject(self)

    def _stop(self) -> None:
        self._cancelled = True
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
        if self._file is not None:
            self._file.close()
            self._file = None
        self.part.unlink(missing_ok=True)
        self.new.unlink(missing_ok=True)

    def reject(self) -> None:          # Cancel button, Esc or closing the window
        self._stop()
        super().reject()


def _is_license(name: str) -> bool:
    return name.lower().rsplit("/", 1)[-1] in ("license", "license.txt")
