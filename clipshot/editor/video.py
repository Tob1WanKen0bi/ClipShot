"""Video page of the editor: play a recording, trim it, export it as MP4 or GIF."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QProcess, QRect, QRectF, QSize, QSizeF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel,
                               QMessageBox, QProgressDialog, QPushButton, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    HAVE_PLAYER = True
except ImportError:          # PySide6-Addons missing: export still works, no preview
    HAVE_PLAYER = False

from .. import ffmpeg_setup, icons, inputs, media
from .gif_size import GifSizer, size_text
from .video_crop import CropDialog

GIF_WIDTHS = [("Original size", 0), ("1280 px wide", 1280), ("960 px wide", 960),
              ("800 px wide", 800), ("640 px wide", 640), ("480 px wide", 480)]
GIF_FPS = [10, 15, 20, 25]
GIF_QUALITIES = [("Best quality", "best"), ("Good quality", "good"), ("Small file", "small"),
                 ("Smallest file", "smallest")]


def fmt(ms: int, tenths: bool = False) -> str:
    s, rest = divmod(max(0, ms), 1000)
    out = f"{s // 60:02d}:{s % 60:02d}"
    return out + f".{rest // 100}" if tenths else out


class Timeline(QWidget):
    """Track with a playhead and two trim handles. Drag the handles to trim, click to seek."""
    seek = Signal(int)
    trim_changed = Signal(int, int)
    PAD = 10

    def __init__(self) -> None:
        super().__init__()
        self.duration = 0
        self.position = 0
        self.trim_in = 0
        self.trim_out = 0
        self._drag: str | None = None
        self.setMinimumHeight(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)

    def set_duration(self, ms: int) -> None:
        self.duration = max(0, ms)
        self.trim_in, self.trim_out = 0, self.duration
        self.update()

    def set_position(self, ms: int) -> None:
        self.position = ms
        self.update()

    def _x(self, ms: int) -> float:
        w = self.width() - 2 * self.PAD
        return self.PAD + (w * ms / self.duration if self.duration else 0)

    def _ms(self, x: float) -> int:
        w = max(1, self.width() - 2 * self.PAD)
        return int(min(max((x - self.PAD) / w, 0.0), 1.0) * self.duration)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        mid = self.height() / 2
        track = QRectF(self.PAD, mid - 5, self.width() - 2 * self.PAD, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(pal.color(QPalette.Mid))
        p.drawRoundedRect(track, 5, 5)
        if self.duration:
            hi = pal.color(QPalette.Highlight)
            sel = QRectF(QPointF(self._x(self.trim_in), track.top()),
                         QPointF(self._x(self.trim_out), track.bottom()))
            p.setBrush(hi)
            p.drawRect(sel)
            for ms in (self.trim_in, self.trim_out):
                x = self._x(ms)
                p.setBrush(hi.darker(130))
                p.drawRoundedRect(QRectF(x - 4, mid - 14, 8, 28), 3, 3)
            x = self._x(self.position)
            p.setPen(QPen(pal.color(QPalette.WindowText), 2))
            p.drawLine(QPointF(x, mid - 17), QPointF(x, mid + 17))

    def mousePressEvent(self, e) -> None:
        if not self.duration:
            return
        x = e.position().x()
        if abs(x - self._x(self.trim_in)) <= 8:
            self._drag = "in"
        elif abs(x - self._x(self.trim_out)) <= 8:
            self._drag = "out"
        else:
            self._drag = "seek"
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e) -> None:
        if self._drag is None:
            return
        ms = self._ms(e.position().x())
        if self._drag == "in":
            self.trim_in = min(ms, self.trim_out - 100)
            self.seek.emit(self.trim_in)
            self.trim_changed.emit(self.trim_in, self.trim_out)
        elif self._drag == "out":
            self.trim_out = max(ms, self.trim_in + 100)
            self.seek.emit(self.trim_out)
            self.trim_changed.emit(self.trim_in, self.trim_out)
        else:
            self.seek.emit(ms)
        self.update()

    def mouseReleaseEvent(self, _e) -> None:
        self._drag = None


class HintLabel(QLabel):
    """One line of text that ends in … instead of holding the window wide."""

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        r = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, r.width())
        self.style().drawItemText(p, r, int(self.alignment()), self.palette(), self.isEnabled(),
                                  text, self.foregroundRole())


class InputBadge(QWidget):
    """The mouse buttons and keys over the playing video. A native window of its own, because
    the video plays in one, which would cover an ordinary widget. Its corners stay square:
    cut off with a mask, they leave stray pixels on a paused video, which doesn't redraw."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.text = ""
        self._font = self.font()
        self._placed = None
        self.hide()

    def show_on(self, text: str, video: QSize) -> None:
        """Place the label as an export of a video of this size would have it."""
        placed = (text, video, self.parentWidget().size())
        if placed == self._placed and self.isVisible():
            return                     # called for every frame
        self._placed = placed
        area = QSizeF(video).scaled(QSizeF(self.parentWidget().size()), Qt.KeepAspectRatio)
        scale = area.height() / max(1, video.height())
        font, size, margin = inputs.badge_layout(text, video)
        self._font = font
        self._font.setPixelSize(max(6, round(font.pixelSize() * scale)))
        self.text = text
        w, h = round(size.width() * scale), round(size.height() * scale)
        bottom = (self.parentWidget().height() + area.height()) / 2 - margin * scale
        self.setGeometry(round((self.parentWidget().width() - w) / 2), round(bottom - h), w, h)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(inputs.BADGE_COLOR))
        inputs.paint_badge(p, QRectF(self.rect()), self.text, self._font)


class VideoPage(QWidget):
    exported = Signal(Path)

    def __init__(self, editor) -> None:
        super().__init__()
        self.editor = editor
        self.path: Path | None = None
        self._primed = False
        self._span: tuple[float, float] | None = None     # frame on screen, in ms
        self.inputs_log: inputs.Log | None = None
        self.crop: QRect | None = None          # the part of the picture exports keep
        self._size_ffmpeg: str | None = None    # looked up once per video, not per trim step
        self._overlay_dir: str | None = None
        self.setFocusPolicy(Qt.ClickFocus)       # a click here takes the keys from the tray
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 10)
        lay.setSpacing(10)

        if HAVE_PLAYER:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            self.screen = QVideoWidget()
            self.screen.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            self.player.setVideoOutput(self.screen)
            self.screen.videoSink().videoFrameChanged.connect(self._frame_shown)
            self.player.durationChanged.connect(self._duration)
            self.player.positionChanged.connect(self._position)
            self.player.playbackStateChanged.connect(self._state)
            self.player.mediaStatusChanged.connect(self._status)
            lay.addWidget(self.screen, 1)
            self.badge = InputBadge(self.screen)
            self.screen.installEventFilter(self)     # the badge follows the video's size
        else:
            self.player = None
            self.badge = None
            note = QLabel("Install PySide6-Addons to preview videos here.\n"
                          "Trimming and exporting still work.")
            note.setAlignment(Qt.AlignCenter)
            lay.addWidget(note, 1)

        row = QHBoxLayout()
        self.play = QToolButton()
        self.play.setIconSize(QSize(22, 22))
        self.play.setAutoRaise(True)
        self.play.clicked.connect(self.toggle_play)
        self.timeline = Timeline()
        self.timeline.seek.connect(self._seek)
        self.timeline.trim_changed.connect(self._trimmed)
        self.time = QLabel("00:00 / 00:00")
        self.time.setMinimumWidth(100)
        row.addWidget(self.play)
        row.addWidget(self.timeline, 1)
        row.addWidget(self.time)
        lay.addLayout(row)
        self.seek_row = row

        row2 = QHBoxLayout()
        self.trim_label = HintLabel()
        self.trim_label.setStyleSheet("color:gray;")
        self.set_in = set_in = QPushButton()          # their texts: show_keys
        set_in.clicked.connect(self.set_in_here)
        self.set_out = set_out = QPushButton()
        set_out.clicked.connect(self.set_out_here)
        self.reset = reset = QPushButton()
        reset.clicked.connect(self.reset_trim)
        self.crop_btn = QPushButton("Crop…")
        self.crop_btn.setToolTip("Choose the part of the picture the exports keep")
        self.crop_btn.clicked.connect(self.choose_crop)
        self.crop_btn.setEnabled(self.player is not None)
        for w in (set_in, set_out, reset, self.crop_btn):
            w.setFocusPolicy(Qt.NoFocus)      # keep Space and the arrows for the player
        row2.addWidget(set_in)
        row2.addWidget(set_out)
        row2.addWidget(reset)
        row2.addWidget(self.crop_btn)
        settings = editor.settings
        self.show_inputs = QCheckBox("Show mouse && keys")
        self.show_inputs.setToolTip("Show the mouse buttons and keys pressed during this "
                                    "recording.\nExports include them while this is on; the "
                                    "recording itself never changes.")
        self.show_inputs.setFocusPolicy(Qt.NoFocus)
        self.show_inputs.setChecked(settings.show_inputs)
        self.show_inputs.hide()
        self.show_inputs.toggled.connect(self._show_inputs_toggled)
        row2.addSpacing(8)
        row2.addWidget(self.show_inputs)
        row2.addSpacing(8)
        row2.addWidget(self.trim_label)
        row2.addStretch(1)
        self.gif_fps = QComboBox()
        for f in GIF_FPS:
            self.gif_fps.addItem(f"{f} fps", f)
        self.gif_fps.setCurrentIndex(max(0, self.gif_fps.findData(settings.gif_fps)))
        self.gif_fps.currentIndexChanged.connect(
            lambda _i: setattr(settings, "gif_fps", self.gif_fps.currentData()))
        self.gif_width = QComboBox()
        for label, w in GIF_WIDTHS:
            self.gif_width.addItem(label, w)
        self.gif_width.setCurrentIndex(max(0, self.gif_width.findData(settings.gif_width)))
        self.gif_width.currentIndexChanged.connect(
            lambda _i: setattr(settings, "gif_width", self.gif_width.currentData()))
        self.gif_width.setToolTip("GIFs get big quickly; a smaller width keeps them light")
        self.gif_quality = QComboBox()
        for label, q in GIF_QUALITIES:
            self.gif_quality.addItem(label, q)
        self.gif_quality.setCurrentIndex(
            max(0, self.gif_quality.findData(getattr(settings, "gif_quality", "best"))))
        self.gif_quality.currentIndexChanged.connect(
            lambda _i: setattr(settings, "gif_quality", self.gif_quality.currentData()))
        self.gif_quality.setToolTip("Fewer colours make much smaller GIFs. Text in screenshots of "
                                    "apps stays sharp even with the smallest file;\nonly gentle "
                                    "shades and photos lose detail")
        self.gif_size = QLabel()
        self.gif_size.setStyleSheet("color:gray;")
        self.gif_size.setToolTip("How big the GIF will be with these settings. Up to 12 seconds "
                                 "it is exact, and Export GIF… saves that GIF straight away;\n"
                                 "for longer parts it is estimated from three short pieces.")
        self.gif_sizer = GifSizer(self._gif_part_args, self)
        self.gif_sizer.sized.connect(self._show_gif_size)
        for box in (self.gif_fps, self.gif_width, self.gif_quality):
            box.currentIndexChanged.connect(self._refresh_gif_size)
        self.mp4_btn = QPushButton("Export MP4…")
        self.gif_btn = QPushButton("Export GIF…")
        self.mp4_btn.clicked.connect(lambda: self.export("mp4"))
        self.gif_btn.clicked.connect(lambda: self.export("gif"))
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("GIF:"))
        row3.addWidget(self.gif_fps)
        row3.addWidget(self.gif_width)
        row3.addWidget(self.gif_quality)
        row3.addWidget(self.gif_size)
        row3.addSpacing(12)
        row3.addWidget(self.mp4_btn)
        row3.addWidget(self.gif_btn)
        # trim and export controls side by side; in a narrow window export goes below
        self.controls = QBoxLayout(QBoxLayout.LeftToRight)
        self.controls.addLayout(row2, 1)
        self.controls.addLayout(row3)
        self.controls.setAlignment(row3, Qt.AlignRight)
        self.trim_row, self.export_row = row2, row3
        lay.addLayout(self.controls)
        self.refresh_icons()
        self._trimmed(0, 0)

    def minimumSizeHint(self) -> QSize:
        # as narrow as with export below, even while it is beside: the page shares a stack
        # with the canvas, so its minimum width holds the editor wide while an image is open
        size = super().minimumSizeHint()
        lay = self.layout()
        m = lay.contentsMargins()
        rows = (lay.itemAt(0), self.seek_row, self.trim_row, self.export_row)
        size.setWidth(max(r.minimumSize().width() for r in rows) + m.left() + m.right())
        return size

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_controls()

    def eventFilter(self, watched, e) -> bool:
        if watched is self.screen and e.type() == QEvent.Resize:
            self._refresh_badge()
        return super().eventFilter(watched, e)

    def _fit_controls(self) -> None:
        m = self.layout().contentsMargins()
        room = self.width() - m.left() - m.right()
        need = (self.trim_row.sizeHint().width() + self.controls.spacing()
                + self.export_row.sizeHint().width())
        direction = QBoxLayout.LeftToRight if room >= need else QBoxLayout.TopToBottom
        if self.controls.direction() != direction:
            self.controls.setDirection(direction)
            self.layout().activate()           # now, not after a frame with overlapping rows

    def show_keys(self, keys: dict[str, str]) -> None:
        """Name the shortcuts, as they are set now, on the buttons and in the tips."""
        for b, name, text, tip in (
                (self.set_in, "trim_in", "Start here",
                 "Make the frame on screen the first frame of the export"),
                (self.set_out, "trim_out", "End here",
                 "Make the frame on screen the last frame of the export"),
                (self.reset, "trim_reset", "Reset trim", "Export the whole recording again")):
            key = keys[name]
            b.setText(f"{text} ({key})" if len(key) == 1 else text)
            b.setToolTip(f"{tip} ({key})" if key else tip)
        play = "Play / pause" + (f" ({keys['play']})" if keys["play"] else "")
        rows = [" / ".join(filter(None, (keys[f"{unit}_back"], keys[f"{unit}_forward"])))
                + f": one {unit}" for unit in ("frame", "second")
                if keys[f"{unit}_back"] or keys[f"{unit}_forward"]]
        self.play.setToolTip("\n".join([play] + rows))
        trim = " and ".join(filter(None, (keys["trim_in"], keys["trim_out"])))
        self.timeline.setToolTip("Click to jump · drag the bars at the ends to trim"
                                 + (f", or press {trim}" if trim else ""))

    def refresh_icons(self) -> None:
        playing = self.player is not None and \
            self.player.playbackState() == QMediaPlayer.PlayingState
        self.play.setIcon(icons.icon("pause" if playing else "play"))
        self.mp4_btn.setIcon(icons.icon("export"))
        self.gif_btn.setIcon(icons.icon("export"))

    # ------------------------------------------------------------ loading
    def load(self, path: Path) -> None:
        self.path = path
        self.crop = None
        self._size_ffmpeg = None
        self._primed = False
        self._span = None
        self.timeline.set_duration(0)
        self.timeline.set_position(0)
        self.inputs_log = inputs.load(path)
        self.show_inputs.setVisible(self.inputs_log is not None and bool(self.inputs_log.segments))
        self._refresh_badge()
        if self.player is not None:      # without a player, exports cover the whole video
            self.player.setSource(QUrl.fromLocalFile(str(path)))

    def unload(self) -> None:
        """Release the file (Windows keeps it locked while the player has it open)."""
        self.gif_sizer.cancel()
        self.gif_size.clear()
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())
        self.path = None
        self.inputs_log = None
        self._refresh_badge()

    # ------------------------------------------------------------ playback
    def toggle_play(self) -> None:
        if self.player is None or self.path is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            return
        tl = self.timeline
        if not tl.trim_in <= self.player.position() < tl.trim_out - 50:
            self.player.setPosition(tl.trim_in)
        self.player.play()

    def frame_ms(self) -> float:
        """Length of one frame; recordings are 30 fps unless the file says otherwise."""
        fps = 0.0
        if self.player is not None:
            try:
                fps = float(self.player.metaData().value(QMediaMetaData.Key.VideoFrameRate) or 0)
            except (TypeError, ValueError):
                pass
        return 1000.0 / (fps if fps > 1 else 30.0)

    def _frame_shown(self, frame) -> None:
        if frame.isValid() and frame.endTime() > frame.startTime() >= 0:
            self._span = (frame.startTime() / 1000, frame.endTime() / 1000)
            self._refresh_badge()

    def _inputs_on(self) -> bool:
        return self.inputs_log is not None and self.show_inputs.isChecked()

    def _refresh_badge(self) -> None:
        if self.badge is None:
            return
        start = self._span[0] if self._span else 0
        text = self.inputs_log.text_at(start) if self._inputs_on() else ""
        if text:
            self.badge.show_on(text, self.inputs_log.video)
        else:
            self.badge.hide()

    def _show_inputs_toggled(self, on: bool) -> None:
        self.editor.settings.show_inputs = on
        self._refresh_badge()
        self._refresh_gif_size()               # the labels are part of the GIF

    def step(self, frames: int = 0, ms: int = 0) -> None:
        """Pause and move by whole frames (arrow keys) or by milliseconds (Shift+arrows)."""
        if self.player is None or self.path is None or not self.timeline.duration:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        last = self.timeline.duration - 1
        pos = self.player.position()
        if frames:
            # aim for the middle of the neighbouring frame, measured from the frame on
            # screen: recordings report an average rate (29.6 fps) that drifts off the
            # real 30 fps frame grid after a few dozen steps
            start, end = self._span or (0.0, 0.0)
            if start <= pos < end:
                length = end - start
                pos = (end if frames > 0 else start) + (frames - (0.5 if frames > 0 else -0.5)) * length
            else:
                fd = self.frame_ms()
                pos = (int(pos // fd) + frames + 0.5) * fd
        else:
            pos += ms
        pos = int(min(max(0, pos), last))
        self.player.setPosition(pos)
        self._position(pos)

    def _shown_frame(self) -> tuple[float, float] | None:
        """(start, end) in ms of the frame on screen, if it is the one at the playhead."""
        if self._span and self._span[0] <= self.player.position() < self._span[1]:
            return self._span
        return None

    def set_in_here(self) -> None:
        """The frame on screen becomes the first frame of the export."""
        tl = self.timeline
        if self.player is None or not tl.duration:
            return
        frame = self._shown_frame()
        # the frame's own start, so ffmpeg's accurate seek keeps this frame
        pos = int(frame[0]) if frame else self.player.position()
        tl.trim_in = max(0, min(pos, tl.duration - 100))
        if tl.trim_out <= tl.trim_in + 50:
            tl.trim_out = tl.duration
        tl.update()
        self._trimmed(tl.trim_in, tl.trim_out)

    def set_out_here(self) -> None:
        """The frame on screen becomes the last frame of the export."""
        tl = self.timeline
        if self.player is None or not tl.duration:
            return
        frame = self._shown_frame()
        # halfway through the frame: it is kept, the next one is not
        pos = int((frame[0] + frame[1]) / 2) if frame else self.player.position()
        tl.trim_out = max(50, min(pos, tl.duration))
        if tl.trim_in >= tl.trim_out - 50:
            tl.trim_in = 0
        tl.update()
        self._trimmed(tl.trim_in, tl.trim_out)

    def _duration(self, ms: int) -> None:
        self.timeline.set_duration(ms)
        self._trimmed(0, ms)
        self._position(self.player.position())

    def _position(self, ms: int) -> None:
        self.timeline.set_position(ms)
        self.time.setText(f"{fmt(ms)} / {fmt(self.timeline.duration)}")
        if self.player.playbackState() == QMediaPlayer.PlayingState and \
                ms >= self.timeline.trim_out and self.timeline.trim_out < self.timeline.duration:
            self.player.pause()             # play only the trimmed part

    def _state(self, _s) -> None:
        self.refresh_icons()

    def _status(self, status) -> None:
        if status == QMediaPlayer.LoadedMedia and not self._primed:
            # show the first frame instead of a black box (once: this re-emits LoadedMedia)
            self._primed = True
            self.player.play()
            self.player.pause()
            self.player.setPosition(0)

    def _seek(self, ms: int) -> None:
        if self.player is not None:
            self.player.setPosition(ms)

    def _trimmed(self, a: int, b: int) -> None:
        parts = []
        if self.timeline.duration and (a > 0 or b < self.timeline.duration):
            parts.append(f"Trimmed to {fmt(a, True)} – {fmt(b, True)}  ({fmt(b - a, True)})")
        if self.crop is not None:
            parts.append(f"cropped to {self.crop.width()} × {self.crop.height()}")
        if parts:
            text = "  ·  ".join(parts)
            self.trim_label.setText(text[0].upper() + text[1:])
        else:
            self.trim_label.setText("Space play/pause  ·  ← → one frame  ·  Shift+← → one second"
                                    "  ·  [ ] set start and end")
        self.crop_btn.setText("Crop ✓…" if self.crop is not None else "Crop…")
        self._refresh_gif_size()
        self._fit_controls()                   # the text's length decides if export fits beside

    def choose_crop(self) -> None:
        """On a still of the frame shown: the player can't have anything drawn over it."""
        if self.player is None or self.path is None:
            return
        self.player.pause()
        frame = self.screen.videoSink().videoFrame().toImage()
        if frame.isNull():
            return
        dlg = CropDialog(frame, self.crop, self)
        if dlg.exec():
            self.crop = dlg.result_crop
            self._trimmed(self.timeline.trim_in, self.timeline.trim_out)
        dlg.deleteLater()                  # with its still of the frame, not kept by the page

    def reset_trim(self) -> None:
        self.timeline.set_duration(self.timeline.duration)
        self._trimmed(0, self.timeline.duration)

    # ------------------------------------------------------------ export
    def export(self, kind: str) -> None:
        if self.path is None:
            return
        ffmpeg = ffmpeg_setup.ensure_ffmpeg(self.editor.settings, self, "export videos")
        if not ffmpeg:
            return
        suffix = ".gif" if kind == "gif" else ".mp4"
        plain = kind == "gif" and self.path.suffix.lower() != ".gif"
        default = self.path.with_name(self.path.stem + ("" if plain else "_export") + suffix)
        name, _ = QFileDialog.getSaveFileName(
            self, f"Export {kind.upper()}", str(default),
            "GIF animation (*.gif)" if kind == "gif" else "MP4 video (*.mp4)")
        if not name:
            return
        out = Path(name)
        if out.suffix.lower() != suffix:
            out = out.with_suffix(suffix)
        if out.resolve() == self.path.resolve():
            QMessageBox.warning(self, "ClipShot", "Choose a different file than the recording.")
            return
        tl = self.timeline
        start = tl.trim_in
        end = tl.trim_out if tl.duration else 24 * 3600 * 1000
        overlay = None
        crop = self.crop.getRect() if self.crop is not None else None
        if self._inputs_on():
            self._overlay_dir = tempfile.mkdtemp(prefix="clipshot-")
            overlay = self.inputs_log.write_overlay(
                Path(self._overlay_dir), start, end,
                self.crop.size() if self.crop is not None else None)
        if kind == "gif":
            if self._overlay_dir is not None:          # the GIF makes its own labels below
                shutil.rmtree(self._overlay_dir, ignore_errors=True)
                self._overlay_dir = None
            ready = self.gif_sizer.file_for(self._gif_key())
            if ready is not None:              # the size shown was this very GIF: save it
                try:
                    shutil.copyfile(ready, out)
                except OSError as err:
                    QMessageBox.warning(self, "ClipShot", f"Export failed:\n\n{err}")
                    return
                self.exported.emit(out)
                return
            self._overlay_dir = tempfile.mkdtemp(prefix="clipshot-")
            args = self._gif_part_args(out, start, end, Path(self._overlay_dir), ffmpeg)
        else:
            args = media.export_mp4_args(ffmpeg, self.path, out, start, end, overlay=overlay,
                                         crop=crop)
        if self.player is not None:
            self.player.pause()
        self._run(args, out, end - start if tl.duration else 0)

    # ------------------------------------------------------------ GIF size
    def _gif_part_args(self, out: Path, start: int, end: int, folder: Path,
                       ffmpeg: str | None = None) -> list[str]:
        """The GIF export's command line for this part; the size estimate runs the same one."""
        ffmpeg = ffmpeg or self._size_ffmpeg or media.find_ffmpeg(self.editor.settings.ffmpeg_path)
        if not ffmpeg:
            raise ValueError("no ffmpeg")
        overlay = None
        if self._inputs_on():
            overlay = self.inputs_log.write_overlay(
                folder, start, end, self.crop.size() if self.crop is not None else None)
        return media.export_gif_args(ffmpeg, self.path, out, start, end,
                                     fps=self.gif_fps.currentData(),
                                     width=self.gif_width.currentData(), overlay=overlay,
                                     crop=self.crop.getRect() if self.crop is not None else None,
                                     quality=self.gif_quality.currentData())

    def _gif_key(self) -> tuple:
        """Everything that makes one GIF export different from another."""
        tl = self.timeline
        return (str(self.path), tl.trim_in, tl.trim_out, self.gif_fps.currentData(),
                self.gif_width.currentData(), self.gif_quality.currentData(),
                self.crop.getRect() if self.crop is not None else None, self._inputs_on())

    def _refresh_gif_size(self, *_args) -> None:
        if not hasattr(self, "gif_sizer"):
            return                             # still being built
        tl = self.timeline
        if self._size_ffmpeg is None and self.path is not None:
            self._size_ffmpeg = media.find_ffmpeg(self.editor.settings.ffmpeg_path) or ""
        if self.path is None or not tl.duration or not self._size_ffmpeg:
            self.gif_sizer.cancel()
            self.gif_size.clear()
            return
        if not self.gif_sizer.file_for(self._gif_key()):
            self.gif_size.setText("Size: working it out…")
        self.gif_sizer.request(self._gif_key(), tl.trim_in, tl.trim_out)

    def _show_gif_size(self, size, exact: bool) -> None:
        if size is None:
            self.gif_size.clear()
        else:
            self.gif_size.setText(f"Size: {'' if exact else 'about '}{size_text(size)}")
        self._fit_controls()

    def _run(self, args: list[str], out: Path, length_ms: int) -> None:
        dlg = QProgressDialog(f"Exporting {out.name}…", "Cancel", 0, 1000, self)
        dlg.setWindowTitle("ClipShot")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        proc = QProcess(self)
        err = bytearray()

        def progress() -> None:
            for line in bytes(proc.readAllStandardOutput()).decode(errors="ignore").splitlines():
                if line.startswith("out_time_us=") and length_ms:
                    try:
                        us = int(line.split("=", 1)[1])
                    except ValueError:
                        continue
                    dlg.setValue(min(999, int(us / 1000 / length_ms * 1000)))

        def done(code: int, _status) -> None:
            dlg.reset()
            if self._overlay_dir is not None:
                shutil.rmtree(self._overlay_dir, ignore_errors=True)
                self._overlay_dir = None
            if dlg.wasCanceled():
                out.unlink(missing_ok=True)
                return
            if code == 0 and out.exists():
                self.exported.emit(out)
            else:
                QMessageBox.warning(self, "ClipShot", "Export failed:\n\n"
                                    + bytes(err).decode(errors="replace")[-1500:])

        proc.readyReadStandardOutput.connect(progress)
        proc.readyReadStandardError.connect(lambda: err.extend(bytes(proc.readAllStandardError())))
        proc.finished.connect(done)
        dlg.canceled.connect(proc.kill)
        proc.start(args[0], args[1:])
        self._export_proc = proc       # keep alive
