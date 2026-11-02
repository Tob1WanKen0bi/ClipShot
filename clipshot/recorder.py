"""Screen recording: a frame around the chosen area, a small control bar, and ffmpeg.

ffmpeg writes the recording straight to the save folder as MP4. Stopping sends it "q" so
it finishes the file properly. The frame and the bar are excluded from screen capture on
Windows, so they never show up in the video.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QObject, QPoint, QProcess, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QRegion
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QWidget

from . import inputs, media, platform_win
from .capture import BAR_WINDOW, ScreenShot, shape_as_frame

READY, RECORDING, STOPPING = "ready", "recording", "stopping"


class _Frame(QWidget):
    """Frame drawn just outside the recorded area; transparent to the mouse."""

    def __init__(self, rect: QRect) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setGeometry(rect.adjusted(-4, -4, 4, 4))
        shape_as_frame(self, 4)
        self.recording = False

    def set_recording(self, on: bool) -> None:
        self.recording = on
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        if self.recording:
            p.setPen(QPen(QColor("#e81123"), 3))
        else:
            p.setPen(QPen(QColor("#ff7a1a"), 3, Qt.DashLine))
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))


class _ClickMark(QWidget):
    """A ring around the cursor while a mouse button is down, in a colour for each button.
    ffmpeg draws the cursor into the frames itself, so the cursor can't change. This is an
    ordinary window on the screen instead: it gets recorded with everything else, with no work
    on the video afterwards. Clicks pass through it."""
    SIZE = 46
    RING = 7
    COLORS = {inputs.LEFT: "#ffb300", inputs.MIDDLE: "#2ecc71", inputs.RIGHT: "#2f9bff"}
    MIN_SHOW_SECONDS = 0.25          # a click lasts a tenth of a second: too short to notice

    def __init__(self) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.resize(self.SIZE, self.SIZE)
        self.button = inputs.LEFT
        self._until = 0.0
        if not platform_win.IS_WIN:      # transparent can record as black: see shape_as_frame
            inner = self.rect().adjusted(self.RING, self.RING, -self.RING, -self.RING)
            self.setMask(QRegion(self.rect(), QRegion.Ellipse)
                         .subtracted(QRegion(inner, QRegion.Ellipse)))

    def follow(self, button: str | None, pos: QPoint) -> None:
        now = time.monotonic()
        if button is not None:
            if button != self.button:
                self.button = button
                self.update()
            self._until = now + self.MIN_SHOW_SECONDS
        elif now >= self._until:
            self.hide()
            return
        self.move(pos - self.rect().center())
        self.show()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        inset = self.RING / 2
        ring = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        p.setPen(QPen(QColor("#111111"), self.RING))     # dark edge: shows on any background
        p.drawEllipse(ring)
        p.setPen(QPen(QColor(self.COLORS[self.button]), self.RING - 3))
        p.drawEllipse(ring)


class _Bar(QWidget):
    def __init__(self, session: "RecordSession", mic_available: bool, mic_on: bool) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | BAR_WINDOW)
        self.setWindowTitle("ClipShot – recording")
        self.setStyleSheet(
            "QWidget{background:#202020;color:white;font:10pt 'Segoe UI';}"
            "QPushButton{background:#3a3a3a;border:none;padding:6px 14px;border-radius:4px;}"
            "QPushButton:hover{background:#505050;}"
            "QPushButton#rec{background:#c42b1c;font-weight:600;}"
            "QPushButton#rec:hover{background:#d83b2b;}"
            "QCheckBox:disabled{color:#888;}"
            "QCheckBox::indicator{width:14px;height:14px;border:1px solid #9a9a9a;"
            "border-radius:3px;background:#2b2b2b;}"
            "QCheckBox::indicator:checked{background:#0067c0;border-color:#4ea3ff;}"
            "QCheckBox::indicator:disabled{border-color:#555;}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        self.size_label = QLabel(f"{session.w} × {session.h}")
        self.size_label.setStyleSheet("color:#bbb;")
        self.time = QLabel("00:00")
        self.time.setStyleSheet("font:600 11pt 'Segoe UI';")
        self.time.setMinimumWidth(52)
        self.time.hide()
        self.mic = QCheckBox("Microphone")
        self.mic.setEnabled(mic_available)
        self.mic.setChecked(mic_on and mic_available)
        self.mic.setToolTip("Record sound from your microphone" if mic_available
                            else "No microphone found")
        self.rec = QPushButton("●  Record")
        self.rec.setObjectName("rec")
        self.rec.clicked.connect(session.toggle)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(session.discard)
        self.mic_on = QLabel("Mic on")
        self.mic_on.setStyleSheet("color:#4ea3ff;")
        self.mic_on.hide()
        self.inputs_on = QLabel("Mouse & keys on")
        self.inputs_on.setStyleSheet("color:#4ea3ff;")
        self.inputs_on.setToolTip("The mouse buttons and keys you press are noted, for the editor "
                                  "to show on the video if you choose.\nTyped text counts too, so "
                                  "don't type passwords while recording.")
        self.inputs_on.hide()
        for w in (self.size_label, self.time, self.mic, self.mic_on, self.inputs_on, self.rec,
                  self.cancel):
            lay.addWidget(w)

    def set_recording(self) -> None:
        self.size_label.hide()
        self.mic_on.setVisible(self.mic.isChecked())
        self.mic.hide()
        self.inputs_on.show()
        self.time.show()
        self.rec.setText("■  Stop")
        self.cancel.setText("Discard")

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self.cancel.click()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.rec.click()
        else:
            super().keyPressEvent(e)


class RecordSession(QObject):
    """Ready -> recording -> stopping. Emits finished(Path), cancelled() or failed(str)."""
    finished = Signal(Path)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, shot: ScreenShot, local_rect: QRect, settings, ffmpeg: str,
                 parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.ffmpeg = ffmpeg
        d = shot.dpr
        x1, y1 = round(local_rect.left() * d), round(local_rect.top() * d)
        x2, y2 = round((local_rect.right() + 1) * d), round((local_rect.bottom() + 1) * d)
        # H.264 needs even sizes
        self.w, self.h = max(2, (x2 - x1) // 2 * 2), max(2, (y2 - y1) // 2 * 2)
        self.x, self.y = shot.phys_origin.x() + x1, shot.phys_origin.y() + y1
        self.shot = shot
        self.global_rect = local_rect.translated(shot.geo.topLeft())
        self.state = READY
        self.out: Path | None = None
        self.proc: QProcess | None = None
        self._stderr = b""
        self.tracker: inputs.Tracker | None = None
        self._launched = self._stopped = 0.0
        self._first_frame: float | None = None
        self.click_mark: _ClickMark | None = None
        self._mark_timer = QTimer(self, interval=15)
        self._mark_timer.timeout.connect(self._update_click_mark)
        self.mics = media.list_microphones(ffmpeg)
        self.frame = _Frame(self.global_rect)
        self.bar = _Bar(self, bool(self.mics), settings.record_mic)
        self.clock = QElapsedTimer()
        self.ticker = QTimer(self, interval=250)
        self.ticker.timeout.connect(self._tick)

    def start(self) -> None:
        self.frame.show()
        self.bar.adjustSize()
        self._place_bar()
        self.bar.show()
        self.bar.activateWindow()
        self.bar.rec.setFocus()
        platform_win.exclude_from_capture(self.frame)
        platform_win.exclude_from_capture(self.bar)

    def _place_bar(self) -> None:
        geo = self.shot.live_screen().geometry()
        bar, r = self.bar, self.global_rect
        x = max(geo.left() + 4, min(r.center().x() - bar.width() // 2, geo.right() - bar.width() - 4))
        y = r.bottom() + 12
        if y + bar.height() > geo.bottom():
            y = r.top() - bar.height() - 12
        if y < geo.top():
            y = r.bottom() - bar.height() - 12     # full screen: sits inside, but is not recorded
        bar.move(x, y)

    def _mic(self) -> str | None:
        if not self.bar.mic.isChecked() or not self.mics:
            return None
        wanted = self.settings.mic_device
        return wanted if wanted in self.mics else self.mics[0]

    # ------------------------------------------------------------ control
    def toggle(self) -> None:
        if self.state == READY:
            self.begin()
        elif self.state == RECORDING:
            self.stop()

    def begin(self) -> None:
        self.settings.record_mic = self.bar.mic.isChecked()
        self.out = self.settings.new_capture_path(".mp4")
        args = media.record_args(self.ffmpeg, self.x, self.y, self.w, self.h, self.out,
                                 mic=self._mic())
        self.tracker = inputs.Tracker((self.x, self.y, self.w, self.h))
        self.tracker.start()
        if self.settings.show_clicks:
            self.click_mark = _ClickMark()
            self._mark_timer.start()
        self._launched = time.time()
        self.proc = QProcess(self)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(self._proc_finished)
        self.proc.start(args[0], args[1:])
        if not self.proc.waitForStarted(5000):
            self._fail("Could not start ffmpeg.")
            return
        self.state = RECORDING
        self.frame.set_recording(True)
        self.bar.set_recording()
        self.bar.adjustSize()
        self._place_bar()
        self.clock.start()
        self.ticker.start()

    def stop(self) -> None:
        """Ask ffmpeg to finish the file; finished() follows once it has."""
        if self.state != RECORDING:
            return
        self.state = STOPPING
        self.ticker.stop()
        self._stopped = time.time()
        self._finish_tracking()
        self.bar.rec.setEnabled(False)
        self.bar.rec.setText("Saving…")
        self.proc.write(b"q")
        self.proc.closeWriteChannel()
        QTimer.singleShot(8000, self._force_kill)

    def stop_blocking(self) -> None:
        """Used when the app quits mid-recording."""
        if self.state == RECORDING:
            self.stop()
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.proc.waitForFinished(8000)

    def discard(self) -> None:
        state, self.state = self.state, "discarded"
        self.ticker.stop()
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.proc.finished.disconnect(self._proc_finished)
            self.proc.kill()
            self.proc.waitForFinished(3000)
        if self.out is not None and state != READY:
            self.out.unlink(missing_ok=True)
        self._close()
        self.cancelled.emit()

    # ------------------------------------------------------------ ffmpeg
    def _tick(self) -> None:
        s = self.clock.elapsed() // 1000
        self.bar.time.setText(f"{s // 60:02d}:{s % 60:02d}")

    def _read_err(self) -> None:
        self._stderr += bytes(self.proc.readAllStandardError())
        if self._first_frame is None:
            self._first_frame = media.first_frame_time(self._stderr)
        self._stderr = self._stderr[-4000:]

    def _errors(self) -> str:
        """What ffmpeg complained about, without the [info] lines record_args asks for."""
        lines = self._stderr.decode(errors="replace").splitlines()
        return "\n".join(line for line in lines if "[info]" not in line).strip()

    def _update_click_mark(self) -> None:
        pos = QCursor.pos()
        # with the whole screen recorded, the bar sits inside the video but isn't in it
        pressed = () if self.bar.geometry().contains(pos) else self.tracker.pressed
        self.click_mark.follow(next((b for b in inputs.MOUSE if b in pressed), None), pos)

    def _finish_tracking(self) -> None:
        if self.tracker is not None:
            self.tracker.finish()
        self._mark_timer.stop()
        if self.click_mark is not None:
            self.click_mark.close()

    def _save_inputs(self) -> None:
        first = self._first_frame
        if first is None or abs(first - self._launched) > 60:   # not a wall-clock time after all
            first = self._launched
        try:
            inputs.save(self.out, (self.w, self.h),
                        inputs.to_video_time(self.tracker.events, first, self._stopped))
        except OSError:
            pass                   # the video is what counts: it opens without the labels

    def _force_kill(self) -> None:
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()

    def _proc_finished(self, code: int, _status) -> None:
        if self.state == RECORDING:      # ffmpeg quit on its own: it failed
            self._fail(self._errors() or f"ffmpeg exited ({code}).")
            return
        self._close()
        if self.out is not None and self.out.exists() and self.out.stat().st_size > 0:
            self._save_inputs()
            self.finished.emit(self.out)
        else:
            self.failed.emit(self._errors() or "The recording could not be saved.")

    def _fail(self, message: str) -> None:
        self.state = "failed"
        self.ticker.stop()
        if self.out is not None and self.out.exists() and self.out.stat().st_size == 0:
            self.out.unlink(missing_ok=True)
        self._close()
        self.failed.emit(message)

    def _close(self) -> None:
        self._finish_tracking()
        self.frame.close()
        self.bar.close()
