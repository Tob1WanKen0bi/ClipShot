"""Screen recording: a frame around the chosen area, a small control bar, and ffmpeg.

ffmpeg writes the recording straight to the save folder as MP4. Stopping sends it "q" so
it finishes the file properly. The frame and the bar are excluded from screen capture on
Windows and macOS, so they never show up in the video.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QObject, QPoint, QProcess, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QWidget

from . import icons, inputs, media, platform_mac, system_sound
from .capture import BAR_WINDOW, ScreenShot, exclude_from_capture, shape_as_frame
from .theme import UI_FONT, pt

READY, RECORDING, STOPPING = "ready", "recording", "stopping"
MIN_SIDE = 40          # the smallest area the corners can be dragged to, in screen points
HANDLE = 14            # a corner handle's size
FRAME_COLOR = "#ff7a1a"


class _Frame(QWidget):
    """Frame drawn just outside the recorded area; transparent to the mouse."""

    def __init__(self, rect: QRect) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.recording = False
        self.set_area(rect)

    def set_area(self, rect: QRect) -> None:
        self.setGeometry(rect.adjusted(-4, -4, 4, 4))
        shape_as_frame(self, 4)
        self.update()

    def set_recording(self, on: bool) -> None:
        self.recording = on
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        if self.recording:
            p.setPen(QPen(QColor("#e81123"), 3))
        else:
            p.setPen(QPen(QColor(FRAME_COLOR), 3, Qt.DashLine))
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))


class _Corner(QWidget):
    """A handle on one corner of the frame: drag it to change the area before recording."""
    CURSORS = {"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
               "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor}

    def __init__(self, session: "RecordSession", corner: str) -> None:
        # past the window manager on X11: KWin passes no clicks to a tool window that doesn't
        # take focus, and a normal one would show in the taskbar (Windows and macOS ignore it)
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus | Qt.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.session, self.corner = session, corner
        self.setFixedSize(HANDLE, HANDLE)
        self.setCursor(self.CURSORS[corner])
        self.setToolTip("Drag to change the area")
        self._press: QPoint | None = None
        self._start = QRect()

    def place(self, outer: QRect) -> None:
        """Centred on its corner of the frame's outer edge."""
        point = {"tl": outer.topLeft(), "tr": outer.topRight(), "bl": outer.bottomLeft(),
                 "br": outer.bottomRight()}[self.corner]
        self.move(point - QPoint(HANDLE // 2, HANDLE // 2))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("white"))
        p.setPen(QPen(QColor(FRAME_COLOR), 2))
        p.drawRect(self.rect().adjusted(1, 1, -1, -1))

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._start = QRect(self.session.global_rect)

    def mouseMoveEvent(self, e) -> None:
        if self._press is None:
            return
        d = e.globalPosition().toPoint() - self._press
        s = self._start
        left, top, right, bottom = s.left(), s.top(), s.right(), s.bottom()
        # the dragged corner moves; it stops MIN_SIDE short of the opposite one
        if "l" in self.corner:
            left = min(left + d.x(), right - MIN_SIDE + 1)
        else:
            right = max(right + d.x(), left + MIN_SIDE - 1)
        if "t" in self.corner:
            top = min(top + d.y(), bottom - MIN_SIDE + 1)
        else:
            bottom = max(bottom + d.y(), top + MIN_SIDE - 1)
        self.session.change_area(QRect(QPoint(left, top), QPoint(right, bottom)))

    def mouseReleaseEvent(self, _e) -> None:
        self._press = None


class _Bar(QWidget):
    def __init__(self, session: "RecordSession", mic_available: bool, mic_on: bool,
                 system_available: bool = False, system_on: bool = False) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | BAR_WINDOW)
        self.setWindowTitle("ClipShot – recording")
        self.setStyleSheet(
            f"QWidget{{background:#202020;color:white;font:{pt(10)}pt '{UI_FONT}';}}"
            "QPushButton{background:#3a3a3a;border:none;padding:6px 14px;border-radius:4px;}"
            "QPushButton:hover{background:#505050;}"
            "QPushButton#rec{background:#c42b1c;font-weight:600;}"
            "QPushButton#rec:hover{background:#d83b2b;}"
            "QCheckBox:disabled{color:#888;}"
            "QCheckBox::indicator{width:14px;height:14px;border:1px solid #9a9a9a;"
            "border-radius:3px;background:#2b2b2b;}"
            "QCheckBox::indicator:checked{background:#0067c0;border-color:#4ea3ff;"
            f"image:url({icons.check_mark_file()});}}"
            "QCheckBox::indicator:disabled{border-color:#555;}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        self.size_label = QLabel(f"{session.w} × {session.h}")
        self.size_label.setStyleSheet("color:#bbb;")
        self.time = QLabel("00:00")
        self.time.setStyleSheet(f"font:600 {pt(11)}pt '{UI_FONT}';")
        self.time.setMinimumWidth(52)
        self.time.hide()
        self.mic = QCheckBox("Microphone")
        self.mic.setEnabled(mic_available)
        self.mic.setChecked(mic_on and mic_available)
        self.mic.setToolTip("Record sound from your microphone" if mic_available
                            else "No microphone found")
        self.system = QCheckBox("System sound")
        self.system.setEnabled(system_available)
        self.system.setChecked(system_on and system_available)
        self.system.setToolTip(
            "Record what the computer plays: videos, calls, notifications" if system_available
            else "macOS doesn't let apps record the computer's sound without an extra audio driver"
            if platform_mac.IS_MAC else "No sound output found")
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
        self.allow_keys = QPushButton("Allow keys…")
        self.allow_keys.setToolTip("macOS keeps the keys you press from ClipShot, so a video's notes show "
                                   "only the mouse.\nTurn ClipShot on under Privacy & Security › Input "
                                   "Monitoring, then quit and reopen it.")
        self.allow_keys.clicked.connect(session.allow_keys)
        self.allow_keys.setVisible(not platform_mac.can_read_keys())
        if not platform_mac.can_read_keys():
            self.inputs_on.setText("Mouse on, keys off")
            self.inputs_on.setStyleSheet("color:#ffb020;")
            self.inputs_on.setToolTip(self.allow_keys.toolTip())
        for w in (self.size_label, self.time, self.mic, self.system, self.mic_on, self.inputs_on,
                  self.allow_keys, self.rec, self.cancel):
            lay.addWidget(w)

    def set_recording(self) -> None:
        self.size_label.hide()
        sound = [name for box, name in ((self.mic, "Mic"), (self.system, "sound"))
                 if box.isChecked()]
        self.mic_on.setText(" + ".join(sound).capitalize() + " on")
        self.mic_on.setVisible(bool(sound))
        self.mic.hide()
        self.system.hide()
        self.inputs_on.show()
        self.allow_keys.hide()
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
    reads_inputs = True                  # the mouse buttons and keys pressed while recording
    grab: list[str] | None = None        # see media.record_args

    def __init__(self, shot: ScreenShot, local_rect: QRect, settings, ffmpeg: str,
                 parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.ffmpeg = ffmpeg
        self.shot = shot
        self._set_area(local_rect)
        self.state = READY
        self.out: Path | None = None
        self.proc: QProcess | None = None
        self._stderr = b""
        self.tracker: inputs.Tracker | None = None
        self._launched = self._stopped = 0.0
        self._first_frame: float | None = None
        self._ffmpeg_pid = 0
        self.mics = media.list_microphones(ffmpeg)
        self.loopback: system_sound.Loopback | None = None
        self.frame = _Frame(self.global_rect)
        self.bar = _Bar(self, bool(self.mics), settings.record_mic, system_sound.available(),
                        getattr(settings, "record_system_sound", False))
        self.corners = [_Corner(self, c) for c in ("tl", "tr", "bl", "br")]
        self.clock = QElapsedTimer()
        self.ticker = QTimer(self, interval=250)
        self.ticker.timeout.connect(self._tick)

    def _set_area(self, local_rect: QRect) -> None:
        """The area in the screen's points -> what ffmpeg needs, in physical pixels."""
        d = self.shot.dpr
        x1, y1 = round(local_rect.left() * d), round(local_rect.top() * d)
        x2, y2 = round((local_rect.right() + 1) * d), round((local_rect.bottom() + 1) * d)
        # H.264 needs even sizes
        self.w, self.h = max(2, (x2 - x1) // 2 * 2), max(2, (y2 - y1) // 2 * 2)
        self.x, self.y = self.shot.phys_origin.x() + x1, self.shot.phys_origin.y() + y1
        self.screen_x, self.screen_y = x1, y1
        self.global_rect = local_rect.translated(self.shot.geo.topLeft())

    def change_area(self, rect: QRect) -> None:
        """A corner was dragged: the new area, in desktop points, kept on its screen."""
        if self.state != READY:
            return
        geo = self.shot.geo
        rect = rect.normalized().intersected(geo)
        if rect.width() < MIN_SIDE or rect.height() < MIN_SIDE:
            return
        self._set_area(rect.translated(-geo.topLeft()))
        self.frame.set_area(self.global_rect)
        self.bar.size_label.setText(f"{self.w} × {self.h}")
        self.bar.adjustSize()
        self._place_bar()
        self._place_corners()

    def _place_corners(self) -> None:
        outer = self.global_rect.adjusted(-4, -4, 4, 4)
        for c in self.corners:
            c.place(outer)
            c.raise_()

    def _hide_corners(self) -> None:
        for c in self.corners:
            c.close()

    def start(self) -> None:
        # first: a window shown over an app in full screen would otherwise go to another Space
        platform_mac.keep_in_every_space(self.frame)
        platform_mac.keep_in_every_space(self.bar)
        self.frame.show()
        self._place_corners()
        for c in self.corners:
            platform_mac.keep_in_every_space(c)
            c.show()
            platform_mac.keep_in_every_space(c)
        self.bar.adjustSize()
        self._place_bar()
        self.bar.show()
        self.bar.activateWindow()
        self.bar.rec.setFocus()
        exclude_from_capture(self.frame)
        exclude_from_capture(self.bar)
        platform_mac.keep_in_every_space(self.frame)
        platform_mac.keep_in_every_space(self.bar)
        if not platform_mac.can_read_keys() and not self.settings.asked_key_access:
            # the first time, macOS asks by itself and has a button to the right place
            self.settings.asked_key_access = True
            platform_mac.ask_to_read_keys()
        if media.IS_MAC:
            print(f"recording: area {self.global_rect.getRect()}, bar {self.bar.geometry().getRect()}, "
                  f"room {self.shot.bar_area().getRect()}, scale {self.shot.dpr}, ffmpeg {self.ffmpeg}, "
                  f"{len(self.mics)} microphones, can read keys: {platform_mac.can_read_keys()}", flush=True)

    def allow_keys(self) -> None:
        platform_mac.ask_to_read_keys()            # a new build isn't on the list yet
        platform_mac.open_privacy_settings("ListenEvent")

    def _place_bar(self) -> None:
        geo = self.shot.bar_area()
        bar, r = self.bar, self.global_rect
        x = max(geo.left() + 4, min(r.center().x() - bar.width() // 2, geo.right() - bar.width() - 4))
        y = r.bottom() + 12
        if y + bar.height() > geo.bottom():
            y = r.top() - bar.height() - 12
        if y < geo.top():
            y = min(r.bottom(), geo.bottom()) - bar.height() - 12    # full screen: sits inside, not recorded
        bar.move(x, y)

    def _mic(self) -> str | None:
        if not self.bar.mic.isChecked() or not self.mics:
            return None
        wanted = media.device_name(self.settings.mic_device)    # as chosen with FFmpeg 9.1
        return wanted if wanted in self.mics else self.mics[0]

    # ------------------------------------------------------------ control
    def toggle(self) -> None:
        if self.state == READY:
            self.begin()
        elif self.state == RECORDING:
            self.stop()

    def _system(self) -> list[str] | None:
        """ffmpeg's input options for the computer's own sound, if ticked and it can be had."""
        if not self.bar.system.isChecked():
            return None
        if media.IS_WIN:
            self.loopback = system_sound.Loopback(
                lambda: self._first_frame,
                lambda: self._ffmpeg_pid)       # read from the sound's own thread
            if not self.loopback.start():
                print(f"system sound: {self.loopback.error}", flush=True)
                self.loopback.stop()
                self.loopback = None
                return None
            return self.loopback.ffmpeg_input(self.ffmpeg)
        monitor = system_sound.linux_monitor()
        return [*media.input_queue(self.ffmpeg), "-f", "pulse", "-i", monitor] if monitor else None

    def begin(self) -> None:
        self._hide_corners()               # the area is fixed from here on
        self.settings.record_mic = self.bar.mic.isChecked()
        self.settings.record_system_sound = self.bar.system.isChecked()
        fps = getattr(self.settings, "record_fps", 30)
        self.out = self.settings.new_capture_path(".mp4")
        if media.IS_MAC:
            # one display, in its own pixels; the mouse is reported in points
            args = media.record_args(self.ffmpeg, self.screen_x, self.screen_y, self.w, self.h,
                                     self.out, mic=self._mic(), fps=fps,
                                     screen=platform_mac.display_index(self.shot.geo))
            r = self.global_rect
            area = (r.x(), r.y(), r.width(), r.height())
        else:
            args = media.record_args(self.ffmpeg, self.x, self.y, self.w, self.h, self.out,
                                     mic=self._mic(), fps=fps, system=self._system(), grab=self.grab)
            area = (self.x, self.y, self.w, self.h)
        if self.reads_inputs:
            self.tracker = inputs.Tracker(area)
            self.tracker.start()
        self._launched = time.time()
        self.proc = QProcess(self)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(self._proc_finished)
        self.proc.start(args[0], args[1:])
        if not self.proc.waitForStarted(5000):
            self._fail("Could not start ffmpeg.")
            return
        self._ffmpeg_pid = self.proc.processId()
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
        if self.loopback is not None:
            self.loopback.stop()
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
            found = media.first_frame_time(self._stderr)
            if found is not None:
                now = time.time()
                if abs(found - now) < 60:            # Windows and Linux: the wall clock
                    self._first_frame = found
                elif media.IS_MAC and abs(found - (up := time.clock_gettime(time.CLOCK_UPTIME_RAW))) < 60:
                    # macOS's grabber stamps frames with the host clock, the seconds since the
                    # Mac started, which Python reads as CLOCK_UPTIME_RAW. From FFmpeg 9.1 on it
                    # keeps the frames it took while starting up, so guessing from when it
                    # says so (below) puts the labels half a second late.
                    self._first_frame = now - (up - found)
                else:
                    # a clock of its own: it reports the time once it has read its first
                    # frames, which used to be about 0.17 s worth of them
                    self._first_frame = now - 0.17
        self._stderr = self._stderr[-4000:]

    def _errors(self) -> str:
        """What ffmpeg complained about, without the [info] lines record_args asks for."""
        lines = self._stderr.decode(errors="replace").splitlines()
        return "\n".join(line for line in lines if "[info]" not in line).strip()

    def _finish_tracking(self) -> None:
        if self.tracker is not None:
            self.tracker.finish()

    def _save_inputs(self) -> None:
        if self.tracker is None:
            return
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
        if self.loopback is not None:
            self.loopback.stop()
        self._hide_corners()
        self._finish_tracking()
        self.frame.close()
        self.bar.close()
