"""Cropping a video: choose the part of the picture an export keeps, on a still of the frame
shown. The recording itself never changes; like trimming, the crop applies to exports."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, QSizeF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

MIN_SIDE = 16          # video pixels
HANDLE = 12            # on screen
ACCENT = QColor("#ff7a1a")


def even(rect: QRect, video: QSize) -> QRect:
    """H.264 needs even sizes: rounded down, inside the video."""
    w, h = max(2, rect.width() // 2 * 2), max(2, rect.height() // 2 * 2)
    x = max(0, min(rect.x(), video.width() - w))
    y = max(0, min(rect.y(), video.height() - h))
    return QRect(x, y, w, h)


class CropView(QWidget):
    """The frame, with the kept part bright and the rest dimmed. Drag a corner to resize the
    part, or inside it to move it."""
    changed = Signal(QRect)

    def __init__(self, frame: QImage, crop: QRect) -> None:
        super().__init__()
        self.frame = frame
        self.video = frame.size()
        self.crop = QRect(crop)
        self._drag: str | None = None
        self._press = QPointF()
        self._start = QRect()
        self.setMouseTracking(True)
        self.setMinimumSize(320, 200)

    def sizeHint(self) -> QSize:
        return self.video.scaled(QSize(960, 600), Qt.KeepAspectRatio)

    # ------------------------------------------------------------ video <-> screen
    def _area(self) -> QRectF:
        size = QSizeF(self.video).scaled(QSizeF(self.size()), Qt.KeepAspectRatio)
        return QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                      size.width(), size.height())

    def _scale(self) -> float:
        return self._area().width() / max(1, self.video.width())

    def to_screen(self, r: QRect) -> QRectF:
        a, s = self._area(), self._scale()
        return QRectF(a.x() + r.x() * s, a.y() + r.y() * s, r.width() * s, r.height() * s)

    def corners(self) -> dict[str, QPointF]:
        r = self.to_screen(self.crop)
        return {"tl": r.topLeft(), "tr": r.topRight(), "bl": r.bottomLeft(), "br": r.bottomRight()}

    def _hit(self, pos: QPointF) -> str | None:
        for name, point in self.corners().items():
            if abs(pos.x() - point.x()) <= HANDLE and abs(pos.y() - point.y()) <= HANDLE:
                return name
        return "move" if self.to_screen(self.crop).contains(pos) else None

    # ------------------------------------------------------------ painting
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        area = self._area()
        p.drawImage(area, self.frame)
        kept = self.to_screen(self.crop)
        shade = QPainterPath()
        shade.addRect(area)
        shade.addRect(kept)
        p.fillPath(shade, QColor(0, 0, 0, 140))       # odd-even: the kept part stays bright
        p.setPen(QPen(ACCENT, 2))
        p.drawRect(kept)
        p.setBrush(QColor("white"))
        for point in self.corners().values():
            p.drawRect(QRectF(point.x() - HANDLE / 2, point.y() - HANDLE / 2, HANDLE, HANDLE))

    # ------------------------------------------------------------ dragging
    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.LeftButton:
            return
        self._drag = self._hit(e.position())
        self._press = e.position()
        self._start = QRect(self.crop)

    def mouseMoveEvent(self, e) -> None:
        if self._drag is None:
            hit = self._hit(e.position())
            self.setCursor({"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
                            "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
                            "move": Qt.SizeAllCursor}.get(hit, Qt.ArrowCursor))
            return
        s = self._scale()
        dx = round((e.position().x() - self._press.x()) / s)
        dy = round((e.position().y() - self._press.y()) / s)
        r, v = self._start, self.video
        if self._drag == "move":
            x = max(0, min(r.x() + dx, v.width() - r.width()))
            y = max(0, min(r.y() + dy, v.height() - r.height()))
            self.set_crop(QRect(x, y, r.width(), r.height()))
            return
        left, top = r.x(), r.y()
        right, bottom = r.x() + r.width(), r.y() + r.height()     # exclusive edges
        if "l" in self._drag:
            left = max(0, min(left + dx, right - MIN_SIDE))
        else:
            right = min(v.width(), max(right + dx, left + MIN_SIDE))
        if "t" in self._drag:
            top = max(0, min(top + dy, bottom - MIN_SIDE))
        else:
            bottom = min(v.height(), max(bottom + dy, top + MIN_SIDE))
        self.set_crop(QRect(left, top, right - left, bottom - top))

    def mouseReleaseEvent(self, _e) -> None:
        self._drag = None

    def set_crop(self, rect: QRect) -> None:
        self.crop = QRect(rect)
        self.update()
        self.changed.emit(self.crop)


class CropDialog(QDialog):
    """Apply keeps the chosen part; Whole picture takes the crop away."""

    def __init__(self, frame: QImage, crop: QRect | None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Crop video")
        whole = QRect(0, 0, frame.width(), frame.height())
        self.view = CropView(frame, crop if crop is not None else whole)
        self.result_crop: QRect | None = crop
        lay = QVBoxLayout(self)
        hint = QLabel("Drag the corners to choose the part to keep, or drag inside to move it. "
                      "Exports keep only that part; the recording itself doesn't change.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:gray;")
        lay.addWidget(hint)
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        self.size_label = QLabel()
        whole_btn = QPushButton("Whole picture")
        whole_btn.setToolTip("Keep the whole picture: no crop")
        whole_btn.clicked.connect(lambda: self.view.set_crop(whole))
        whole_btn.setAutoDefault(False)            # Enter applies
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.apply = buttons.addButton("Apply", QDialogButtonBox.AcceptRole)
        self.apply.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(self.size_label)
        row.addStretch(1)
        row.addWidget(whole_btn)
        row.addWidget(buttons)
        lay.addLayout(row)
        self.view.changed.connect(self._show_size)
        self._show_size(self.view.crop)
        self.apply.setFocus()

    def _show_size(self, r: QRect) -> None:
        e = even(r, self.view.video)
        self.size_label.setText(f"{e.width()} × {e.height()} pixels")

    def accept(self) -> None:
        r = even(self.view.crop, self.view.video)
        whole = r.size() == even(QRect(0, 0, self.view.video.width(), self.view.video.height()),
                                 self.view.video).size()
        self.result_crop = None if whole else r
        super().accept()
