"""Getting ffmpeg when it is missing.

ScreenSnap doesn't ship ffmpeg. The first time a recording or an export needs it and none is
installed, ScreenSnap asks, then downloads the Windows build from gyan.dev (the builds
ffmpeg.org links to, and what winget installs), checks it against the published SHA-256 and
unpacks only ffmpeg.exe into its own app data folder. Nothing is installed system-wide.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import zipfile

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import (QNetworkAccessManager, QNetworkProxyFactory, QNetworkReply,
                               QNetworkRequest)
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import media

ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
SHA_URL = ZIP_URL + ".sha256"
SIZE_HINT = "about 115 MB"
SELF_INSTALL = "winget install Gyan.FFmpeg"


def ensure_ffmpeg(settings, parent=None, purpose: str = "record and export videos") -> str | None:
    """The ffmpeg to use. If there is none, offer to download it. Returns None when the user
    declines or the download fails (they have been told why)."""
    exe = media.find_ffmpeg(settings.ffmpeg_path)
    if exe:
        return exe
    if not media.IS_WIN:
        QMessageBox.information(parent, "ScreenSnap", media.INSTALL_HINT)
        return None
    if not ask_install(parent, purpose):
        return None
    return install(parent)


def ask_install(parent, purpose: str) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle("ScreenSnap")
    box.setIcon(QMessageBox.Question)
    box.setText(f"ScreenSnap needs ffmpeg to {purpose}.")
    box.setInformativeText(
        f"ffmpeg is free. ScreenSnap can download it for you now ({SIZE_HINT}, from gyan.dev) "
        "and keep it in its own folder; nothing else on your PC changes.\n\n"
        f"You can also install it yourself with:  {SELF_INSTALL}")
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
        QMessageBox.warning(parent, "ScreenSnap",
                            f"ffmpeg could not be installed.\n\n{dlg.error}\n\nYou can try again, "
                            f"or install it yourself with:\n    {SELF_INSTALL}")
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
    def __init__(self, parent=None) -> None:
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
        self.dir = media.managed_dir()
        self.part = self.dir / "download.zip.part"

        lay = QVBoxLayout(self)
        self.label = QLabel("Connecting to gyan.dev …")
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
        QTimer.singleShot(0, self._start)

    # ------------------------------------------------------------ steps
    def _get(self, url: str) -> QNetworkReply:
        req = QNetworkRequest(QUrl(url))
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                         QNetworkRequest.NoLessSafeRedirectPolicy)
        req.setHeader(QNetworkRequest.UserAgentHeader, "ScreenSnap")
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
        self._get(SHA_URL).finished.connect(self._got_checksum)

    def _got_checksum(self) -> None:
        reply = self._reply
        if reply is None or self._failed(reply):
            return
        m = re.search(r"\b[0-9a-fA-F]{64}\b", bytes(reply.readAll()).decode("ascii", "replace"))
        reply.deleteLater()
        self._reply = None
        if not m:
            self._fail("The checksum of the download could not be read.")
            return
        self._expected = m.group(0).lower()
        try:
            self._file = open(self.part, "wb")
        except OSError as err:
            self._fail(str(err))
            return
        self.label.setText("Downloading ffmpeg …")
        reply = self._get(ZIP_URL)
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
        except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as err:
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
        new = self.dir / "ffmpeg-new.exe"
        with zipfile.ZipFile(self.part) as z:
            names = z.namelist()
            member = next((n for n in names if n.lower().endswith("/bin/ffmpeg.exe")), None)
            if member is None:
                raise ValueError("The download has no ffmpeg.exe in it.")
            with z.open(member) as src, open(new, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            lic = next((n for n in names if n.lower().rsplit("/", 1)[-1] in
                        ("license", "license.txt")), None)
            if lic:
                (self.dir / "LICENSE.txt").write_bytes(z.read(lic))
        r = subprocess.run([str(new), "-hide_banner", "-version"], capture_output=True,
                           timeout=30, creationflags=media.NO_WINDOW)
        if r.returncode != 0:
            new.unlink(missing_ok=True)
            raise ValueError("The downloaded ffmpeg does not start.")
        exe = self.dir / "ffmpeg.exe"
        os.replace(new, exe)
        self.part.unlink(missing_ok=True)
        return str(exe)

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
        (self.dir / "ffmpeg-new.exe").unlink(missing_ok=True)

    def reject(self) -> None:          # Cancel button, Esc or closing the window
        self._stop()
        super().reject()
