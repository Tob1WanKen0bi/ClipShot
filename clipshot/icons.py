"""Line icons drawn from inline SVG so the app needs no image assets."""
from __future__ import annotations

import getpass
import math
import tempfile
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QStandardPaths, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QImage, QLinearGradient, QPainter, \
    QPainterPath, QPen, QPixmap, QPalette
from PySide6.QtSvg import QSvgRenderer

_S = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
      'stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')

ICONS = {
    "select": '<path d="M5 3l14 8-6.5 1.5L9.5 19z"/>',
    "pen": '<path d="M16.5 3.5l4 4L8 20l-5 1 1-5z"/><path d="M14 6l4 4"/>',
    "highlighter": '<path d="M15 4l5 5-8.5 8.5h-4v-4z"/><path d="M7.5 17.5L5 20h-3"/>'
                   '<path d="M12.5 6.5l5 5"/>',
    "eraser": '<path d="M8 20h12"/><path d="M4.5 15.5l9-9a2 2 0 012.8 0l3.2 3.2a2 2 0 010 2.8'
              'L12 20H8.5l-4-4a.4.4 0 010-.5z"/><path d="M9 11l5.5 5.5"/>',
    "arrow": '<path d="M5 19L19 5"/><path d="M9 5h10v10"/>',
    "line": '<path d="M5 19L19 5"/>',
    "rect": '<rect x="3.5" y="5.5" width="17" height="13" rx="1.5"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="9" ry="7"/>',
    "text": '<path d="M5 6V4.5h14V6"/><path d="M12 4.5v15"/><path d="M9 19.5h6"/>',
    "step": '<circle cx="12" cy="12" r="9"/><path d="M10.5 9l2-1.5v9"/>',
    "blur": '<rect x="3.5" y="3.5" width="17" height="17" rx="1.5"/><path d="M3.5 9.2h17M3.5 '
            '14.8h17M9.2 3.5v17M14.8 3.5v17"/>',
    "crop": '<path d="M6 2v16h16"/><path d="M2 6h16v16"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 010 11H11"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9.5a5.5 5.5 0 000 11H13"/>',
    "copy": '<rect x="8.5" y="8.5" width="12" height="12" rx="2"/><path d="M15.5 8.5V5a1.5 1.5 0 '
            '00-1.5-1.5H5A1.5 1.5 0 003.5 5v9A1.5 1.5 0 005 15.5h3.5"/>',
    "capture": '<path d="M3 8V4.5A1.5 1.5 0 014.5 3H8M16 3h3.5A1.5 1.5 0 0121 4.5V8M21 16v3.5a1.5 '
               '1.5 0 01-1.5 1.5H16M8 21H4.5A1.5 1.5 0 013 19.5V16"/><circle cx="12" cy="12" '
               'r="3.5"/>',
    "scroll": '<rect x="5" y="2.5" width="14" height="19" rx="2"/><path d="M12 7v10"/>'
              '<path d="M9 14l3 3 3-3"/>',
    "folder": '<path d="M3 6.5A1.5 1.5 0 014.5 5H9l2 2.5h8.5A1.5 1.5 0 0121 9v9.5a1.5 1.5 0 01-'
              '1.5 1.5h-15A1.5 1.5 0 013 18.5z"/>',
    "zoomfit": '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    "zoom100": '<circle cx="11" cy="11" r="7"/><path d="M20.5 20.5L16 16M8 11h6M11 8v6"/>',
    "check": '<path d="M4.5 12.5l5 5L19.5 7"/>',
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "trash": '<path d="M4 6.5h16M9.5 6.5V4h5v2.5M6 6.5l1 14h10l1-14"/>',
    "record": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4" fill="{c}"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
    "play": '<path d="M7.5 4.5v15l11.5-7.5z"/>',
    "pause": '<path d="M8.5 5v14M15.5 5v14"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0013 0'
           'M12 17.5V21M8.5 21h7"/>',
    "export": '<path d="M12 15V3.5M7.5 8L12 3.5 16.5 8"/><path d="M4.5 13v5.5A1.5 1.5 0 006 20h12'
              'a1.5 1.5 0 001.5-1.5V13"/>',
    "pin": '<path d="M12 16.5V22"/><path d="M8 3h8M9.5 3v7l-3 3.5v3h11v-3l-3-3.5V3"/>',
    "theme": '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 000 17z" fill="{c}"/>',
}


def _gear(teeth: int = 8, r_out: float = 9.6, r_in: float = 7.2) -> str:
    """Gear outline for the settings icon (a plain ring of rays read as a sun)."""
    step = 2 * math.pi / teeth
    pts = []
    for i in range(teeth):
        a = i * step
        for frac, r in ((-0.27, r_in), (-0.14, r_out), (0.14, r_out), (0.27, r_in)):
            pts.append(f"{12 + r * math.cos(a + frac * step):.2f} "
                       f"{12 + r * math.sin(a + frac * step):.2f}")
    return f'<path d="M{" L".join(pts)}Z"/><circle cx="12" cy="12" r="3"/>'


ICONS["settings"] = _gear()


def text_color() -> QColor:
    return QGuiApplication.palette().color(QPalette.WindowText)


@lru_cache(maxsize=256)
def _render(name: str, color: str, size: int) -> QImage:
    svg = _S.format(c=color, body=ICONS[name].replace("{c}", color))   # {c}: filled parts
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    renderer.render(p)
    p.end()
    return img


def icon(name: str, color: QColor | str | None = None, underline: QColor | str | None = None) -> QIcon:
    """Icon in the palette text color, optionally with a colored bar (current tool color)."""
    c = QColor(color) if color is not None else text_color()
    ic = QIcon()
    for size in (20, 24, 32, 40, 48):
        img = _render(name, c.name(), size).copy()
        if underline is not None:
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(underline))
            h = max(2, size // 9)
            p.drawRoundedRect(QRectF(size * 0.15, size - h, size * 0.7, h), h / 2, h / 2)
            p.end()
        ic.addPixmap(QPixmap.fromImage(img))
    return ic


CHECK = '<path d="M5.5 12.5l4.2 4.2L18.5 7.5" stroke-width="3.2"/>'


@lru_cache(maxsize=1)
def check_mark_file() -> str:
    """A white tick for style sheets (QCheckBox::indicator:checked), which only take images
    from files: check.png and check@2x.png, which Qt uses on high-resolution screens."""
    # ClipShot's own cache, not /tmp: on Linux everyone shares that, and another user could
    # put a folder or a link there first
    cache = QStandardPaths.writableLocation(QStandardPaths.CacheLocation)
    folder = Path(cache) / "icons" if cache else \
        Path(tempfile.gettempdir()) / f"clipshot-icons-{getpass.getuser()}"
    svg = _S.format(c="#ffffff", body=CHECK)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name, size in (("check.png", 14), ("check@2x.png", 28)):
            img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            p = QPainter(img)
            QSvgRenderer(QByteArray(svg.encode())).render(p)
            p.end()
            img.save(str(folder / name))
    except OSError:
        pass          # the box is still blue when ticked
    return (folder / "check.png").as_posix()


APP_ICON_SIZES = (16, 20, 24, 32, 48, 64, 128, 256)     # 20: tray and title bar at 125 %


def app_icon() -> QIcon:
    ic = QIcon()
    for size in APP_ICON_SIZES:
        ic.addPixmap(QPixmap.fromImage(app_icon_image(size)))
    return ic


def app_icon_image(size: int) -> QImage:
    """Frameless viewfinder: gradient corner brackets around a lens dot."""
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64.0
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0, QColor("#ffb020"))
    grad.setColorAt(1, QColor("#f0441e"))
    if size <= 24:
        # tray sizes: whole-pixel strokes and square corners stay sharp
        w = max(2, round(8 * s))
        lo, hi, arm, bend = w / 2, size - w / 2, max(4, round(17 * s)), 0
        pen = QPen(grad, w, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
        r = max(3.0, 11 * s)
    else:
        lo, hi, arm, bend = 8 * s, 56 * s, 16 * s, 8 * s
        pen = QPen(grad, 8 * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        r = 11 * s
    path = QPainterPath()
    for x, y, dx, dy in ((lo, lo, 1, 1), (hi, lo, -1, 1), (hi, hi, -1, -1), (lo, hi, 1, -1)):
        path.moveTo(x, y + dy * arm)
        path.lineTo(x, y + dy * bend)
        path.quadTo(x, y, x + dx * bend, y)
        path.lineTo(x + dx * arm, y)
    p.strokePath(path, pen)
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawEllipse(QRectF(size / 2 - r, size / 2 - r, 2 * r, 2 * r))
    p.end()
    return img
