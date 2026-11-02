"""Scrolling capture: repeatedly grabs a screen area while it scrolls, and stitches
the frames into one tall image.

On Windows and macOS the area is scrolled automatically with synthetic mouse-wheel input.
Elsewhere (or with auto-scroll off) the user scrolls and the frames are picked up.
"""
from __future__ import annotations

import shutil
import subprocess
import sys

import numpy as np
from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QPushButton, QWidget)

from . import platform_mac, platform_win
from .capture import BAR_WINDOW, ScreenShot, exclude_from_capture, grab_screen, shape_as_frame
from .theme import UI_FONT, pt

MAX_HEIGHT = 40000


def _gray(img: QImage, step: int) -> np.ndarray:
    g = img.convertToFormat(QImage.Format_Grayscale8)
    arr = np.frombuffer(g.constBits(), np.uint8).reshape(g.height(), g.bytesPerLine())
    return arr[:, :g.width():step].astype(np.int16)


def find_scroll_offset(prev: np.ndarray, cur: np.ndarray) -> int | None:
    """How many rows the content moved up between prev and cur.

    0 = no movement, None = could not match (e.g. content changed).
    """
    h = prev.shape[0]
    if h < 40:
        return None
    if np.abs(prev - cur).mean() < 0.5:
        return 0
    band = max(12, min(60, h // 8))
    # choose the most detailed band in the middle of the current frame
    best_t, best_var = None, -1.0
    for t in range(int(h * 0.25), int(h * 0.6) - band, max(4, band // 3)):
        v = float(cur[t:t + band].var())
        if v > best_var:
            best_t, best_var = t, v
    if best_t is None or best_var < 4:
        return None
    tpl = cur[best_t:best_t + band]
    # slide the band over prev: positions p >= best_t mean content moved up by p - best_t
    starts = np.arange(best_t, h - band + 1)
    if starts.size == 0:
        return None
    windows = np.lib.stride_tricks.sliding_window_view(prev, (band, prev.shape[1]))[:, 0]
    diffs = np.abs(windows[starts] - tpl[None]).mean(axis=(1, 2))
    i = int(diffs.argmin())
    if diffs[i] > 6:
        return None
    return int(starts[i] - best_t)


def static_footer(prev: np.ndarray, cur: np.ndarray, offset: int) -> int:
    """Rows at the bottom that did not move (sticky footers/bars)."""
    h = prev.shape[0]
    rows = 0
    detailed = False
    for r in range(h - 1, h // 2, -1):
        if np.abs(prev[r] - cur[r]).mean() > 1.0:
            break
        # blank rows look identical whether or not they moved; only rows with
        # detail prove that something is pinned in place
        if float(cur[r].var()) > 4:
            detailed = True
        rows += 1
    return rows if detailed and rows < h // 3 else 0


class _Frame(QWidget):
    """Thin orange frame drawn *outside* the scroll area, transparent to input."""

    def __init__(self, rect: QRect) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setGeometry(rect.adjusted(-4, -4, 4, 4))
        shape_as_frame(self, 4)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setPen(QPen(QColor("#ff7a1a"), 3))
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))


class _Toolbar(QWidget):
    def __init__(self, ctrl: "ScrollCapture", auto: bool) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | BAR_WINDOW)
        self.setWindowTitle("ClipShot – scrolling capture")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(f"QWidget{{background:#202020;color:white;font:{pt(10)}pt '{UI_FONT}';}}"
                           "QPushButton{background:#3a3a3a;border:none;padding:6px 14px;"
                           "border-radius:4px;} QPushButton:hover{background:#505050;}"
                           "QPushButton#done{background:#0067c0;}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        self.status = QLabel("Starting…")
        self.auto = QCheckBox("Auto-scroll")
        self.auto.setChecked(auto)
        self.auto.setEnabled(ctrl.can_auto_scroll)
        if platform_mac.IS_MAC and not ctrl.can_auto_scroll:
            self.auto.setToolTip("Scroll by hand, or allow ClipShot in System Settings › Privacy & "
                                 "Security › Accessibility and start ClipShot again")
        done = QPushButton("Done")
        done.setObjectName("done")
        cancel = QPushButton("Cancel")
        done.clicked.connect(ctrl.finish)
        cancel.clicked.connect(ctrl.cancel)
        for w in (self.status, self.auto, done, cancel):
            lay.addWidget(w)
        # wide enough for the longest status in this desktop's font (Linux has no Segoe UI)
        self.status.ensurePolished()
        fm = self.status.fontMetrics()
        self.status.setMinimumWidth(6 + max(fm.horizontalAdvance(t) for t in (
            "Captured 88888 px  · scroll the content", "Hold on… (content changing)")))


class ScrollCapture(QObject):
    finished = Signal(QImage)
    cancelled = Signal()

    def __init__(self, shot: ScreenShot, local_rect: QRect, auto_scroll: bool, parent=None):
        super().__init__(parent)
        self.shot = shot
        self.dpr = shot.dpr
        self.local_rect = local_rect
        self.device_rect = QRect(round(local_rect.x() * self.dpr), round(local_rect.y() * self.dpr),
                                 round(local_rect.width() * self.dpr),
                                 round(local_rect.height() * self.dpr))
        self.global_rect = local_rect.translated(shot.geo.topLeft())
        center = local_rect.center()
        self.phys_center = QPoint(shot.phys_origin.x() + round(center.x() * self.dpr),
                                  shot.phys_origin.y() + round(center.y() * self.dpr))
        self.can_auto_scroll = (platform_win.IS_WIN or platform_mac.can_post_events()
                                or bool(shutil.which("xdotool")))
        if platform_mac.IS_MAC and auto_scroll and not self.can_auto_scroll:
            platform_mac.ask_for_accessibility()
        self.pieces: list[QImage] = []
        self.footer = -1
        self.total = 0
        self.last_img: QImage | None = None
        self.last_gray: np.ndarray | None = None
        self.idle_ticks = 0
        self.col_step = max(1, self.device_rect.width() // 320)
        self.notches = 2 if local_rect.height() > 500 else 1

        self.frame = _Frame(self.global_rect)
        self.toolbar = _Toolbar(self, auto_scroll and self.can_auto_scroll)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    def start(self) -> None:
        platform_mac.keep_in_every_space(self.frame)
        platform_mac.keep_in_every_space(self.toolbar)
        self.frame.show()
        self.toolbar.adjustSize()
        self._place_toolbar()
        self.toolbar.show()
        exclude_from_capture(self.frame)
        exclude_from_capture(self.toolbar)
        platform_mac.keep_in_every_space(self.frame)
        platform_mac.keep_in_every_space(self.toolbar)
        QTimer.singleShot(120, lambda: self.timer.start(330))

    def _place_toolbar(self) -> None:
        geo = self.shot.bar_area()
        tb = self.toolbar
        r = self.global_rect
        x = max(geo.left() + 4, min(r.center().x() - tb.width() // 2, geo.right() - tb.width() - 4))
        y = r.bottom() + 10
        if y + tb.height() > geo.bottom():
            y = r.top() - tb.height() - 10
        if y < geo.top():
            y = min(r.bottom(), geo.bottom()) - tb.height() - 10
        tb.move(x, y)

    def _grab(self) -> QImage:
        return grab_screen(self.shot.live_screen()).image.copy(self.device_rect)

    def _scroll(self) -> None:
        if platform_win.IS_WIN:
            platform_win.scroll_wheel_at(self.phys_center.x(), self.phys_center.y(), -self.notches)
        elif platform_mac.IS_MAC:
            c = self.global_rect.center()
            platform_mac.scroll_wheel_at(c.x(), c.y(), -self.notches)
        elif shutil.which("xdotool"):
            c = self.global_rect.center()
            subprocess.run(["xdotool", "mousemove", str(c.x()), str(c.y())], check=False)
            for _ in range(self.notches * 3):
                subprocess.run(["xdotool", "click", "5"], check=False)

    def _tick(self) -> None:
        img = self._grab()
        gray = _gray(img, self.col_step)
        auto = self.toolbar.auto.isChecked()
        if self.last_img is None:
            self.pieces.append(img)
            self.total = img.height()
        else:
            off = find_scroll_offset(self.last_gray, gray)
            if off is None:
                self.toolbar.status.setText("Hold on… (content changing)")
                if auto:
                    self._scroll()
                return
            if off == 0:
                self.idle_ticks += 1
                if auto and self.idle_ticks >= 3:
                    self.finish()
                    return
            else:
                self.idle_ticks = 0
                h = img.height()
                if self.footer < 0:
                    self.footer = static_footer(self.last_gray, gray, off)
                    if self.footer:
                        first = self.pieces[0]
                        self.pieces[0] = first.copy(0, 0, first.width(), h - self.footer)
                        self.total -= self.footer
                f = self.footer
                take = min(off, h - f)
                self.pieces.append(img.copy(0, h - f - take, img.width(), take))
                self.total += take
        self.last_img, self.last_gray = img, gray
        self.toolbar.status.setText(f"Captured {self.total} px"
                                    + ("  · scroll the content" if not auto else ""))
        if self.total >= MAX_HEIGHT:
            self.finish()
            return
        if auto:
            self._scroll()

    def _cleanup(self) -> None:
        self.timer.stop()
        self.frame.close()
        self.toolbar.close()

    def finish(self) -> None:
        self._cleanup()
        if not self.pieces:
            self.cancelled.emit()
            return
        if self.footer > 0 and self.last_img is not None:
            h = self.last_img.height()
            self.pieces.append(self.last_img.copy(0, h - self.footer,
                                                  self.last_img.width(), self.footer))
        width = self.pieces[0].width()
        out = QImage(width, sum(p.height() for p in self.pieces), QImage.Format_RGB32)
        painter = QPainter(out)
        y = 0
        for piece in self.pieces:
            painter.drawImage(0, y, piece)
            y += piece.height()
        painter.end()
        self.finished.emit(out)

    def cancel(self) -> None:
        self._cleanup()
        self.cancelled.emit()
