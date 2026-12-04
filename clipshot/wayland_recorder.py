"""Screen recording under Wayland, in a process of its own.

Wayland lets no app place its windows or keep them on top, which the frame around the recorded
area and the bar with Stop both need. X11 windows may, and every Wayland desktop shows them too
(through XWayland). So this process, with Qt on X11, has the recording's windows and does the
recording, while ClipShot itself stays a Wayland app. Without XWayland there is only the bar, as an
ordinary window.

The two talk in lines: ClipShot sends "toggle", "stop", "discard" or "quit", and gets JSON back.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import (QObject, QPoint, QProcess, QProcessEnvironment, QRect, QSocketNotifier,
                            Qt, QTimer, Signal)
from PySide6.QtGui import QGuiApplication, QImage, QPixmap, QScreen
from PySide6.QtWidgets import QApplication

from . import icons, screencast, theme
from .capture import ScreenShot
from .recorder import READY, RECORDING, RecordSession
from .settings import Settings

ASKING = "asking"              # the desktop's window, which asks for the screen, is open
WINDOW_GONE_MS = 600           # how long that window takes to fade out


# ---------------------------------------------------------------- in ClipShot itself
class Recorder(QObject):
    """Stands in for a RecordSession, which runs in the other process."""
    finished = Signal(Path)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, shot: ScreenShot, area: QRect, settings, ffmpeg: str, parent=None) -> None:
        super().__init__(parent)
        self.state = READY
        self._done = False
        geo = shot.geo
        self._job = {
            "screen": shot.name, "at": geo.getRect(), "ffmpeg": ffmpeg,
            "others": [s.geometry().getRect() for s in QGuiApplication.screens() if s.name() != shot.name],
            "width": shot.image.width() or geo.width(),
            # in parts of the screen: X11 windows may live in another scale than Wayland's
            "area": [area.left() / geo.width(), area.top() / geo.height(),
                     (area.right() + 1) / geo.width(), (area.bottom() + 1) / geo.height()]}
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ForwardedErrorChannel)
        self.proc.setWorkingDirectory(str(Path(__file__).resolve().parent.parent))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("QT_QPA_PLATFORM", "xcb;wayland")
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._ended)

    def start(self) -> None:
        self.proc.start(sys.executable, ["-m", "clipshot.wayland_recorder", json.dumps(self._job)])
        if not self.proc.waitForStarted(5000):
            raise OSError(self.proc.errorString())

    def _send(self, command: str) -> None:
        self.proc.write(command.encode() + b"\n")

    def toggle(self) -> None:
        self._send("toggle")

    def stop(self) -> None:
        self._send("stop")

    def stop_blocking(self) -> None:
        self._send("quit")
        self.proc.waitForFinished(12_000)

    def _read(self) -> None:
        while self.proc.canReadLine():
            try:
                news = json.loads(bytes(self.proc.readLine()))
            except ValueError:
                continue                     # a library's own output
            if not isinstance(news, dict):
                continue
            if "state" in news:
                self.state = news["state"]
            elif not self._done:
                self._done = True            # the last news; the process ends by itself
                if "finished" in news:
                    self.finished.emit(Path(news["finished"]))
                elif "failed" in news:
                    self.failed.emit(news["failed"])
                else:
                    self.cancelled.emit()

    def _ended(self, code: int, _status) -> None:
        self._read()
        if not self._done:
            self._done = True
            self.failed.emit(f"The recording ended unexpectedly ({code}).")
        self.deleteLater()


# ---------------------------------------------------------------- in the other process
class Session(RecordSession):
    """A RecordSession that asks the desktop for the screen before it records."""
    reads_inputs = False         # Wayland keeps other apps' keys and clicks from everyone
    state_changed = Signal(str)

    def __init__(self, shot: ScreenShot, area: QRect, settings, job: dict) -> None:
        super().__init__(shot, area, settings, job["ffmpeg"])
        self.job = job
        self.cast: screencast.ScreenCast | None = None
        self.feed: screencast.Feed | None = None
        self.placeable = QGuiApplication.platformName() == "xcb"
        if not self.placeable:
            for w in (self.frame, *self.corners):
                w.setAttribute(Qt.WA_DontShowOnScreen)
            self.bar.setWindowFlag(Qt.FramelessWindowHint, False)      # a title bar to move it by

    # --- asking for the screen
    def begin(self) -> None:
        self.state = ASKING
        self.state_changed.emit(ASKING)
        geo, r = self.shot.geo, self.global_rect
        part = ((r.left() - geo.left()) / geo.width(), (r.top() - geo.top()) / geo.height(),
                (r.right() + 1 - geo.left()) / geo.width(), (r.bottom() + 1 - geo.top()) / geo.height())
        token = self.settings.screen_permission(self.job["screen"])
        # no parent window for the desktop's: GNOME would hang it from the bar's top edge, partly
        # off the screen. On its own it opens in the middle of the screen.
        self.cast = screencast.ScreenCast(part, QRect(*self.job["at"]),
                                          [QRect(*g) for g in self.job["others"]], token, "", self)
        self.cast.started.connect(self._shared)
        self.cast.refused.connect(self._refused)
        self.cast.failed.connect(self._fail)
        self.cast.ended.connect(self._sharing_ended)
        self.bar.rec.setEnabled(False)
        if token:               # the desktop may remember the answer and ask nothing
            QTimer.singleShot(700, self._show_asking)
        else:
            self._show_asking()
        self.cast.start()

    def _show_asking(self) -> None:
        """The desktop's window opens in the middle of the screen, where the bar, which stays on
        top, could cover it. So the bar goes to the bottom edge and lets the window cover it:
        Plasma's window is nearly as tall as a small screen."""
        if self.state != ASKING or self.cast is None or self.cast.stream is not None:
            return
        self.bar.size_label.setText("Share this screen in your desktop's window")
        self.bar.adjustSize()
        geo = self.shot.bar_area()
        self.bar.move(geo.center().x() - self.bar.width() // 2, geo.bottom() - self.bar.height() - 8)
        self._on_top(False)
        for c in self.corners:          # they take clicks, and one could sit on the window's Share
            c.hide()

    def _on_top(self, on: bool) -> None:
        handle = self.bar.windowHandle()
        if self.placeable and handle is not None:
            handle.setFlag(Qt.WindowStaysOnTopHint, on)     # changes the X11 window as it is

    def _refused(self, reason: str) -> None:
        """Back to before Record was clicked."""
        self._end_cast()
        self.state = READY
        self.state_changed.emit(READY)
        self.bar.rec.setEnabled(True)
        self.bar.size_label.setText(reason or f"{self.w} × {self.h}")
        self.bar.adjustSize()
        self._on_top(True)
        self._place_bar()
        self._place_corners()
        for c in self.corners:
            c.show()

    def _shared(self) -> None:
        self.settings.set_screen_permission(self.job["screen"], self.cast.token)
        QTimer.singleShot(WINDOW_GONE_MS if self.cast.asked else 0, self._record)

    # --- recording
    def _record(self) -> None:
        if self.state != ASKING:
            return                               # discarded meanwhile
        self._on_top(True)
        self.bar.rec.setEnabled(True)
        self.feed = screencast.Feed(self.cast.stream, self.settings.record_fps)
        self.grab = self.feed.ffmpeg_input()
        super().begin()
        self.feed.go(self.state == RECORDING)
        if self.state == RECORDING:
            self.bar.inputs_on.hide()
            self.bar.adjustSize()
            self._place_bar()
            self.state_changed.emit(RECORDING)

    def _sharing_ended(self, reason: str) -> None:
        """Stopped from the desktop's panel, say: what was recorded is kept."""
        if self.state == ASKING:
            self._refused(reason)
        else:
            self.stop()

    def _end_cast(self) -> None:
        if self.cast is not None:
            self.cast.stop()
            self.cast = None

    def _close(self) -> None:
        super()._close()
        self._end_cast()


def _tell(**news) -> None:
    try:
        print(json.dumps(news), flush=True)
    except OSError:              # ClipShot itself is gone; this process ends all the same
        sys.stdout = open(os.devnull, "w")


def _find_screen(job: dict) -> QScreen:
    """The X11 view of the screen: the same name, or at least the same place among the others."""
    screens = QGuiApplication.screens()
    for s in screens:
        if s.name() == job["screen"]:
            return s
    places = sorted([job["at"], *job["others"]])
    if len(places) == len(screens):
        return sorted(screens, key=lambda s: s.geometry().getRect())[places.index(job["at"])]
    return QGuiApplication.primaryScreen()


def main() -> int:
    from .app import _keep_none_alive
    _keep_none_alive()
    job = json.loads(sys.argv[1])
    qapp = QApplication(sys.argv[:1])
    qapp.setApplicationName("ClipShot")
    qapp.setOrganizationName("ClipShot")
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setWindowIcon(icons.app_icon())
    qapp.setDesktopFileName("clipshot")
    settings = Settings()
    theme.apply(settings.theme)

    screen = _find_screen(job)
    geo = screen.geometry()
    left, top, right, bottom = (round(part * side) for part, side in
                                zip(job["area"], (geo.width(), geo.height()) * 2))
    shot = ScreenShot(screen, QImage(), QPixmap(), job["width"] / geo.width(), QPoint(), geo, screen.name())
    session = Session(shot, QRect(left, top, right - left, bottom - top), settings, job)

    def end(**news) -> None:
        _tell(**news)
        qapp.quit()

    session.state_changed.connect(lambda state: _tell(state=state))
    session.finished.connect(lambda path: end(finished=str(path)))
    session.failed.connect(lambda message: end(failed=message))
    session.cancelled.connect(lambda: end(cancelled=True))

    def command() -> None:
        try:
            lines = os.read(0, 4096).decode().split()
        except OSError:
            lines = []
        for line in lines or ["quit"]:             # nothing: ClipShot itself is gone
            if line == "toggle":
                session.toggle()
            elif line == "stop":
                session.stop()
            elif line == "discard":
                session.discard()
            elif line == "quit":
                listener.setEnabled(False)
                if session.state == RECORDING:
                    session.stop_blocking()        # keeps what was recorded so far
                else:
                    session.discard()

    listener = QSocketNotifier(0, QSocketNotifier.Read)
    listener.activated.connect(command)
    session.start()
    return qapp.exec()


if __name__ == "__main__":
    sys.exit(main())
