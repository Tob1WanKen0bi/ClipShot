"""Renders the website's screenshots (docs/img) from ClipShot's real widgets.

Everything is drawn from demo content, with a throwaway settings file and save folder, so the
script never reads your screen and leaves your settings, captures and edits alone. Run it
from the project folder after the UI changes:

    .venv\\Scripts\\python.exe tools\\make_docs_screenshots.py
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

# render at a fixed 2x scale, whatever this PC's display scaling is
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
os.environ["QT_SCALE_FACTOR"] = "2"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "img"
TMP = Path(tempfile.mkdtemp(prefix="clipshot-docs-"))

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QLinearGradient,  # noqa: E402
                           QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QRegion)
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication(sys.argv[:1])
app.setApplicationName("ClipShot")
app.setOrganizationName("ClipShot")

from clipshot import capture, document, icons, inputs, media, recorder, scrolling, theme, wintab  # noqa: E402
from clipshot.editor import EditorWindow  # noqa: E402
from clipshot.editor.window import StylePopup  # noqa: E402
from clipshot.settings import Settings  # noqa: E402
from clipshot.settings_dialog import SettingsDialog  # noqa: E402

# keep the editable layers and video thumbnails of the demo captures out of the real app data
document.edits_dir = lambda: (TMP / "edits").mkdir(exist_ok=True) or TMP / "edits"
# and the strip's dates and order of them too
from clipshot import library  # noqa: E402


def _demo_arrangement(self) -> None:
    self.file, self.data = TMP / "captures.json", {}


library._Arrangement.__init__ = _demo_arrangement
# and this PC's tablet out of the pictures
wintab.Reader.open = classmethod(lambda cls, hwnd: None)
wintab.device_name = lambda: "Wacom tablet"
_thumbs = TMP / "thumbs"
_thumbs.mkdir()
media.thumb_path = lambda video: _thumbs / f"{video.stem}.png"

DPR = 2                                   # device pixels per logical pixel in every picture
SHOWN_FOLDER = r"C:\Users\you\Pictures\ClipShot"   # instead of this PC's real path
# the editor is this wide anyway: the video page's controls and hint line need the room
EDITOR_SIZE = (1525, 950)


class DemoSettings(Settings):
    """Settings in a temporary ini file instead of the registry."""

    def __init__(self) -> None:
        self._s = QSettings(str(TMP / "settings.ini"), QSettings.IniFormat)

    start_with_os = property(lambda self: False, lambda self, v: None)


def settle(seconds: float = 0.15) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def offscreen(w: QWidget) -> QWidget:
    w.setAttribute(Qt.WA_DontShowOnScreen)
    return w


def save(img: QImage | QPixmap, name: str, quality: int = 86) -> None:
    img = img.toImage() if isinstance(img, QPixmap) else img
    path = OUT / name
    fmt = "PNG" if name.endswith(".png") else "WEBP"
    if not img.save(str(path), fmt, quality):
        raise SystemExit(f"could not write {path}")
    print(f"{path.relative_to(ROOT)}  {img.width()}x{img.height()}  "
          f"{path.stat().st_size // 1024} KB")


def logical(img: QImage) -> QImage:
    img.setDevicePixelRatio(DPR)
    return img


def new_image(w: float, h: float, fmt=QImage.Format_ARGB32_Premultiplied) -> QImage:
    img = QImage(round(w * DPR), round(h * DPR), fmt)
    img.fill(Qt.transparent)
    return logical(img)


def painter(img: QImage) -> QPainter:
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    return p


def crop(img: QImage, r: QRect | QRectF) -> QImage:
    r = QRectF(r)
    out = img.copy(QRect(round(r.x() * DPR), round(r.y() * DPR),
                         round(r.width() * DPR), round(r.height() * DPR)))
    return logical(out)


def shadow(p: QPainter, r: QRectF, radius: float = 8, depth: int = 14) -> None:
    """Soft drop shadow like a Windows 11 window."""
    p.save()
    p.setPen(Qt.NoPen)
    for i in range(depth, 0, -1):
        p.setBrush(QColor(0, 0, 0, int(5 * (1 - i / depth) ** 1.5) + 1))
        p.drawRoundedRect(r.adjusted(-i, -i + 4, i, i + 4), radius + i, radius + i)
    p.restore()


def grab_at(w: QWidget) -> QImage:
    img = w.grab().toImage()
    return logical(img)


# ---------------------------------------------------------------------- demo content
def font(px: float, weight=QFont.Normal) -> QFont:
    f = QFont("Segoe UI")
    f.setPixelSize(max(1, round(px)))
    f.setWeight(weight)
    return f


def text(p: QPainter, x, y, s: str, px, color, weight=QFont.Normal, w=2000.0,
         align=Qt.AlignLeft | Qt.AlignTop) -> None:
    p.setFont(font(px, weight))
    p.setPen(QColor(color))
    p.drawText(QRectF(x, y, w, px * 1.7), align, s)


def card(p: QPainter, r: QRectF, radius: float = 12) -> None:
    p.setPen(QPen(QColor("#e3e7ef"), 1))
    p.setBrush(QColor("white"))
    p.drawRoundedRect(r, radius, radius)


NAVY, BLUE, INK, MUTED = "#1d2b4f", "#2f6fed", "#1f2937", "#6b7280"
CUSTOMERS = [("Lena Fischer", "lena.fischer@example.com", "Pro"),
             ("Omar Haddad", "omar.haddad@example.com", "Team"),
             ("Sofia Rossi", "s.rossi@example.com", "Pro"),
             ("Jonas Berg", "jonas.berg@example.com", "Free"),
             ("Priya Nair", "priya.nair@example.com", "Team"),
             ("Tom Becker", "tom.becker@example.com", "Pro")]
WEEKS = [6.1, 7.4, 6.8, 8.2, 7.9, 9.6, 8.8, 11.2, 10.1]


def dashboard() -> tuple[QImage, dict[str, QRectF]]:
    """A made-up web app to capture, 1200x760 logical. Returns the picture and the rects of
    its parts (for window/element detection and for placing annotations)."""
    W, H = 1200, 760
    img = new_image(W, H, QImage.Format_RGB32)
    p = painter(img)
    p.fillRect(QRectF(0, 0, W, H), QColor("#f4f6fb"))
    parts: dict[str, QRectF] = {}

    p.fillRect(QRectF(0, 0, W, 56), QColor(NAVY))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#5eead4"))
    p.drawEllipse(QPointF(30, 28), 9, 9)
    text(p, 48, 14, "Harbor", 19, "white", QFont.DemiBold)
    for i, item in enumerate(("Overview", "Reports", "Customers", "Settings")):
        x = 170 + i * 108
        text(p, x, 17, item, 14.5, "white" if i == 0 else "#b9c3e6",
             QFont.DemiBold if i == 0 else QFont.Normal)
        if i == 0:
            p.fillRect(QRectF(x, 52, 66, 4), QColor("#5eead4"))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#93c5fd"))
    p.drawEllipse(QPointF(W - 40, 28), 16, 16)
    text(p, W - 56, 18, "JD", 12.5, NAVY, QFont.Bold, w=32, align=Qt.AlignHCenter | Qt.AlignTop)
    parts["nav"] = QRectF(0, 0, W, 56)

    text(p, 40, 78, "Monthly overview", 28, INK, QFont.Bold)
    text(p, 41, 120, "October 2026  ·  all regions", 14, MUTED)
    btn = QRectF(990, 84, 170, 44)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(BLUE))
    p.drawRoundedRect(btn, 8, 8)
    p.setPen(QPen(QColor("white"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(QPointF(1016, 97), QPointF(1016, 109))
    p.drawPolyline([QPointF(1011, 104), QPointF(1016, 109), QPointF(1021, 104)])
    p.drawLine(QPointF(1010, 114), QPointF(1022, 114))
    text(p, 1032, 95, "Export report", 15, "white", QFont.DemiBold)
    parts["export"] = btn

    kpis = [("Visitors", "48,210", "12%"), ("Sign-ups", "1,935", "8%"),
            ("Revenue", "€24,870", "5%")]
    cw = (1120 - 48) / 3
    for i, (label, value, delta) in enumerate(kpis):
        r = QRectF(40 + i * (cw + 24), 158, cw, 118)
        card(p, r)
        text(p, r.x() + 22, r.y() + 18, label, 14, MUTED)
        text(p, r.x() + 21, r.y() + 40, value, 32, INK, QFont.Bold)
        text(p, r.x() + 22, r.y() + 86, f"▲ {delta} vs September", 13, "#15803d", QFont.DemiBold)
        parts[f"kpi{i}"] = r
        p.setFont(font(32, QFont.Bold))
        parts[f"kpi{i}_value"] = QRectF(r.x() + 21, r.y() + 44,
                                        p.fontMetrics().horizontalAdvance(value), 40)
        p.setFont(font(13, QFont.DemiBold))
        parts[f"kpi{i}_delta"] = QRectF(r.x() + 22, r.y() + 86, p.fontMetrics().horizontalAdvance(
            f"▲ {delta} vs September"), 20)

    chart = QRectF(40, 300, 620, 420)
    card(p, chart)
    parts["chart"] = chart
    text(p, 62, 320, "Visitors per week", 16, INK, QFont.DemiBold)
    text(p, 62, 344, "in thousands", 12.5, MUTED)
    top, bottom, left, right = 384, 676, 96, 640
    for k in range(5):
        y = bottom - (bottom - top) * k / 4
        p.setPen(QPen(QColor("#edf0f5"), 1))
        p.drawLine(QPointF(left, y), QPointF(right, y))
        text(p, 58, y - 9, f"{k * 3}k", 12, MUTED, w=30, align=Qt.AlignRight | Qt.AlignTop)
    step = (right - left) / len(WEEKS)
    for i, v in enumerate(WEEKS):
        h = (bottom - top) * v / 12
        bar = QRectF(left + i * step + step * 0.22, bottom - h, step * 0.56, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(BLUE if v == max(WEEKS) else "#a9c1f7"))
        p.drawRoundedRect(bar, 5, 5)
        p.fillRect(QRectF(bar.x(), bottom - 5, bar.width(), 5), p.brush())
        text(p, bar.x() - 10, bottom + 10, f"W{36 + i}", 12, MUTED, w=bar.width() + 20,
             align=Qt.AlignHCenter | Qt.AlignTop)
        if v == max(WEEKS):
            parts["top_bar"] = bar

    table = QRectF(684, 300, 476, 420)
    card(p, table)
    parts["table"] = table
    text(p, 706, 320, "Newest customers", 16, INK, QFont.DemiBold)
    for x, head in ((706, "NAME"), (850, "EMAIL"), (1086, "PLAN")):
        text(p, x, 360, head, 11.5, MUTED, QFont.DemiBold)
    for i, (name, mail, plan) in enumerate(CUSTOMERS):
        y = 388 + i * 52
        p.setPen(QPen(QColor("#edf0f5"), 1))
        p.drawLine(QPointF(700, y), QPointF(1144, y))
        text(p, 706, y + 16, name, 14, INK, QFont.DemiBold)
        text(p, 850, y + 17, mail, 13.5, "#4b5563")
        pill = QRectF(1082, y + 14, 50, 24)
        colors = {"Pro": ("#e0e9ff", BLUE), "Team": ("#dcfce7", "#15803d"),
                  "Free": ("#f1f5f9", MUTED)}[plan]
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(colors[0]))
        p.drawRoundedRect(pill, 12, 12)
        text(p, pill.x(), pill.y() + 3, plan, 12, colors[1], QFont.DemiBold, w=pill.width(),
             align=Qt.AlignHCenter | Qt.AlignTop)
    parts["emails"] = QRectF(842, 394, 226, 314)
    p.end()
    return img, parts


ARTICLE = [
    ("h1", "Getting started with Harbor"),
    ("p", "Harbor shows how your website is doing at a glance. This guide walks you through "
          "the first week: connecting your site, inviting your team and building your first "
          "report."),
    ("h2", "1. Connect your website"),
    ("p", "Open Settings › Sites and choose Add site. Paste the address of your website and "
          "copy the small tracking snippet into its pages. Visitors show up within minutes."),
    ("img", "#dbe6ff"),
    ("h2", "2. Invite your team"),
    ("p", "Everyone on your team can have their own login. Go to Settings › Team, enter their "
          "email addresses and pick a role: viewers can look at reports, editors can change them."),
    ("list", ["Viewers see every report", "Editors can create and share reports",
              "Owners manage billing and sites"]),
    ("h2", "3. Build your first report"),
    ("p", "Reports collect the numbers you care about on one page. Start from a template or "
          "an empty page, then drag charts in from the library on the left."),
    ("img", "#dcfce7"),
    ("h2", "4. Share it"),
    ("p", "Every report has a Share button. Send a link to colleagues, or schedule an email "
          "that goes out every Monday morning with the latest numbers."),
    ("h2", "Need a hand?"),
    ("p", "Our help center has short videos for every step, and the support team answers "
          "within a working day."),
]


def article(width: float = 640) -> QImage:
    """A long help page for the scrolling capture, its full height as the stitched result."""
    def layout(p: QPainter | None) -> float:
        y = 36.0
        for kind, value in ARTICLE:
            if kind == "h1":
                if p:
                    text(p, 40, y, value, 30, INK, QFont.Bold)
                y += 62
            elif kind == "h2":
                y += 14
                if p:
                    text(p, 40, y, value, 20, INK, QFont.DemiBold)
                y += 40
            elif kind == "p":
                f = font(15.5)
                r = QRectF(40, y, width - 80, 400)
                if p:
                    p.setFont(f)
                    p.setPen(QColor("#374151"))
                    br = p.boundingRect(r, Qt.TextWordWrap, value)
                    p.drawText(r, Qt.TextWordWrap, value)
                    y += br.height() + 16
                else:
                    tmp = QImage(1, 1, QImage.Format_ARGB32)
                    q = QPainter(tmp)
                    q.setFont(f)
                    y += q.boundingRect(r, Qt.TextWordWrap, value).height() + 16
                    q.end()
            elif kind == "img":
                if p:
                    r = QRectF(40, y, width - 80, 180)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(value))
                    p.drawRoundedRect(r, 12, 12)
                    p.setBrush(QColor(255, 255, 255, 170))
                    for k in range(3):
                        p.drawRoundedRect(QRectF(r.x() + 24 + k * 180, r.y() + 30, 156, 120), 8, 8)
                y += 200
            elif kind == "list":
                for line in value:
                    if p:
                        p.setPen(Qt.NoPen)
                        p.setBrush(QColor(BLUE))
                        p.drawEllipse(QPointF(52, y + 12), 3.5, 3.5)
                        text(p, 66, y + 1, line, 15.5, "#374151")
                    y += 30
                y += 8
        return y + 30

    h = layout(None)
    img = new_image(width, h, QImage.Format_RGB32)
    img.fill(QColor("white"))
    p = painter(img)
    layout(p)
    p.end()
    return img


def window(p: QPainter, r: QRectF, title: str, content: QImage | None = None,
           fill: str = "white", dark_title: bool = False) -> QRectF:
    """A Windows 11-like window frame; returns the client area."""
    shadow(p, r)
    path = QPainterPath()
    path.addRoundedRect(r, 8, 8)
    p.save()
    p.setClipPath(path)
    p.fillRect(r, QColor(fill))
    bar = QRectF(r.x(), r.y(), r.width(), 34)
    p.fillRect(bar, QColor("#202020" if dark_title else "#f3f3f3"))
    fg = "#ffffff" if dark_title else "#1a1a1a"
    text(p, r.x() + 14, r.y() + 8, title, 12.5, fg, w=r.width() - 160)
    p.setPen(QPen(QColor(fg), 1))
    x = r.right() - 132
    p.drawLine(QPointF(x + 18, r.y() + 17), QPointF(x + 28, r.y() + 17))
    p.drawRect(QRectF(x + 64, r.y() + 12, 10, 10))
    p.drawLine(QPointF(x + 110, r.y() + 12), QPointF(x + 120, r.y() + 22))
    p.drawLine(QPointF(x + 120, r.y() + 12), QPointF(x + 110, r.y() + 22))
    client = QRectF(r.x(), r.y() + 34, r.width(), r.height() - 34)
    if content is not None:
        p.drawImage(client, content)
    p.restore()
    p.setPen(QPen(QColor(0, 0, 0, 40), 1))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(r, 8, 8)
    return client


DESK_W, DESK_H = 1280, 720


def wallpaper() -> QImage:
    img = new_image(DESK_W, DESK_H, QImage.Format_RGB32)
    p = painter(img)
    g = QLinearGradient(0, 0, DESK_W, DESK_H)
    g.setColorAt(0, QColor("#7aa7e8"))
    g.setColorAt(0.55, QColor("#8f8fe0"))
    g.setColorAt(1, QColor("#c69bd6"))
    p.fillRect(QRectF(0, 0, DESK_W, DESK_H), g)
    for cx, cy, rad, col in ((260, 600, 520, QColor(255, 255, 255, 60)),
                             (1100, 120, 420, QColor(255, 220, 240, 70))):
        rg = QRadialGradient(cx, cy, rad)
        rg.setColorAt(0, col)
        rg.setColorAt(1, QColor(255, 255, 255, 0))
        p.fillRect(QRectF(0, 0, DESK_W, DESK_H), rg)
    # taskbar
    p.fillRect(QRectF(0, DESK_H - 44, DESK_W, 44), QColor(243, 243, 243, 235))
    p.setPen(Qt.NoPen)
    for i, col in enumerate(("#0078d4", "#f2b84b", "#3b82f6", "#22c55e", "#ff7a1a")):
        p.setBrush(QColor(col))
        p.drawRoundedRect(QRectF(DESK_W / 2 - 110 + i * 46, DESK_H - 34, 24, 24), 6, 6)
    text(p, DESK_W - 86, DESK_H - 38, "10:24", 11.5, "#1a1a1a", w=70,
         align=Qt.AlignRight | Qt.AlignTop)
    text(p, DESK_W - 86, DESK_H - 22, "01.11.2026", 11.5, "#1a1a1a", w=70,
         align=Qt.AlignRight | Qt.AlignTop)
    p.end()
    return img


def notes_window(p: QPainter, r: QRectF) -> None:
    client = window(p, r, "Meeting notes – Notepad")
    lines = ["Monday planning", "", "- Ship the October report", "- Check the sign-up numbers",
             "- Screenshot the new dashboard for the team", "- Book room for Thursday"]
    for i, line in enumerate(lines):
        text(p, client.x() + 16, client.y() + 14 + i * 24, line, 14, "#1a1a1a",
             QFont.DemiBold if i == 0 else QFont.Normal)


def desktop(dash: QImage, parts: dict[str, QRectF]):
    """The demo desktop with the dashboard in a window. Returns the picture, the dashboard
    window's rect and its parts in desktop coordinates."""
    img = wallpaper()
    p = painter(img)
    notes_window(p, QRectF(60, 60, 470, 300))
    win = QRectF(250, 48, 920, 34 + 920 * 760 / 1200)
    client = window(p, win, "Harbor – Monthly overview", dash)
    p.end()
    k = client.width() / 1200
    mapped = {n: QRectF(client.x() + r.x() * k, client.y() + r.y() * k, r.width() * k,
                        r.height() * k) for n, r in parts.items()}
    return img, win, mapped


# ---------------------------------------------------------------------- annotations
RED = "#E81123"


def st(kind: str, z: float, color: str = RED, size: int = 8, outline: str | None = None,
       **kw) -> dict:
    d = {"kind": kind, "pos": [0, 0], "color": QColor(color).name(QColor.HexArgb),
         "size": size, "z": z,
         "outline": QColor(outline).name(QColor.HexArgb) if outline else None}
    d.update(kw)
    return d


def px(r: QRectF, pad: float = 0) -> list[float]:
    """A logical dashboard rect in capture pixels."""
    return [(r.x() - pad) * DPR, (r.y() - pad) * DPR, (r.width() + 2 * pad) * DPR,
            (r.height() + 2 * pad) * DPR]


def wobbly_ellipse(r: QRectF) -> list[list[float]]:
    pts = []
    cx, cy, rx, ry = r.center().x(), r.center().y(), r.width() / 2, r.height() / 2
    for i in range(96):
        t = -2.2 + i / 95 * (2 * math.pi + 0.5)
        wob = 1 + 0.035 * math.sin(3 * t) + 0.02 * math.sin(7 * t + 1)
        pts.append([(cx + rx * wob * math.cos(t)) * DPR,
                    (cy + ry * wob * math.sin(t) - 2 * math.sin(t / 2)) * DPR])
    return pts


def annotations(parts: dict[str, QRectF]) -> list[dict]:
    value = parts["kpi2_value"]
    delta = parts["kpi0_delta"]
    bar = parts["top_bar"]
    btn = parts["export"]
    hl_y = (delta.center().y() + 1) * DPR
    return [
        st("blur", -900, "#000000", 14, rect=px(parts["emails"])),
        st("highlighter", -500 + 0.001, "#FFF100", 34,
           points=[[(delta.x() - 4 + i * (delta.width() + 8) / 20) * DPR, hl_y + (i % 3 - 1) * 0.6]
                   for i in range(21)], pressures=None),
        st("rect", 1, size=6, rect=px(bar, 7)),
        st("pen", 2, size=7, points=wobbly_ellipse(value.adjusted(-18, -7, 18, 7)),
           pressures=None),
        st("arrow", 3, size=10, p1=[880 * DPR, 106 * DPR], p2=[(btn.x() - 10) * DPR, 106 * DPR]),
        st("text", 4, size=44, pos=[600 * DPR, 88 * DPR], text="Download it here"),
        st("step", 5, size=60, pos=[(parts["kpi0"].right() - 34) * DPR,
                                    (parts["kpi0"].y() + 34) * DPR], number=1),
        st("step", 6, size=60, pos=[(bar.center().x()) * DPR, (bar.y() - 40) * DPR], number=2),
        st("step", 7, size=60, pos=[(btn.right() - 2) * DPR, (btn.y() - 6) * DPR], number=3),
    ]


# ---------------------------------------------------------------------- shots
def make_demo_folder(settings, dash, parts, desk, scroll_img) -> dict[str, Path]:
    folder = TMP / "Pictures" / "ClipShot"
    folder.mkdir(parents=True)
    settings.save_dir = folder
    files = {
        "dash": "ClipShot_2026-11-01_10-24-31.png",
        "video": "ClipShot_2026-11-01_10-12-08.mp4",
        "scroll": "ClipShot_2026-11-01_09-58-40.png",
        "chart": "ClipShot_2026-10-31_16-40-12.png",
        "notes": "ClipShot_2026-10-31_15-02-55.png",
        "kpi": "ClipShot_2026-10-30_11-20-03.png",
        "desk": "ClipShot_2026-10-30_09-45-19.png",
        "table": "ClipShot_2026-10-29_14-08-37.png",
    }
    paths = {k: folder / v for k, v in files.items()}
    dash.save(str(paths["dash"]))
    scroll_img.save(str(paths["scroll"]))
    crop(dash, parts["chart"].adjusted(-12, -12, 12, 12)).save(str(paths["chart"]))
    crop(desk, QRectF(60, 60, 470, 300).adjusted(-10, -10, 10, 10)).save(str(paths["notes"]))
    crop(dash, parts["kpi1"].adjusted(-12, -12, 12, 12)).save(str(paths["kpi"]))
    desk.save(str(paths["desk"]))
    crop(dash, parts["table"].adjusted(-12, -12, 12, 12)).save(str(paths["table"]))
    ffmpeg = media.find_ffmpeg("")
    frame = TMP / "frame.png"
    desk.save(str(frame))
    if ffmpeg:
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-loop", "1",
                        "-i", str(frame), "-t", "1", "-r", "10", "-vf", "scale=1280:-2",
                        "-pix_fmt", "yuv420p", str(paths["video"])], check=True)
    else:
        print("ffmpeg not found: the tray shows no recording")
    now = time.time()
    for i, k in enumerate(files):
        if paths[k].exists():
            os.utime(paths[k], (now - i * 3600, now - i * 3600))
    return paths


def open_editor(settings, doc) -> EditorWindow:
    ed = offscreen(EditorWindow(settings))
    ed.resize(*EDITOR_SIZE)
    ed.show()
    ed.open_doc(doc)
    for _ in range(40):                 # thumbnails (and ffmpeg's video poster) load async
        settle(0.1)
        if not ed.tray._thumb_queue and ed.tray._video_proc is None:
            break
    ed.view.fit()
    settle()
    return ed


def shot_editor(ed: EditorWindow, path_text: str, name: str) -> QImage:
    ed.path_label.setText(path_text)
    ed.resize(*EDITOR_SIZE)
    ed.view.fit()
    settle(0.3)
    img = grab_at(ed)
    save(img, name)
    return img


def shot_popup(ed: EditorWindow) -> None:
    ed.select_tool("pen")
    settle()
    base = grab_at(ed)
    color, size = ed._styles["pen"]
    popup = offscreen(StylePopup(ed, "pen", color, size, lambda c, s: None,
                                 ed.tool_outline("pen"), lambda c: None,
                                 ed._smoothing.get("pen"), lambda v: None,
                                 pressure=ed.pen_pressure()))
    popup.adjustSize()
    popup.show()
    settle()
    pop = grab_at(popup)
    popup.close()
    btn = ed.tool_buttons["pen"]
    at = btn.mapTo(ed, QPoint(btn.width() + 6, 0))
    out = QImage(base)
    p = painter(out)
    shadow(p, QRectF(at.x(), at.y(), pop.width() / DPR, pop.height() / DPR), 6, 10)
    p.drawImage(QPointF(at), pop)
    p.end()
    save(crop(out, QRectF(0, 0, at.x() + pop.width() / DPR + 70,
                          at.y() + pop.height() / DPR + 90)), "editor-pen-style.webp")


def shot_capture_menu(ed: EditorWindow) -> None:
    btn = ed.topbar.widgetForAction(ed.act_capture)
    menu = offscreen(btn.menu())
    at = btn.mapTo(ed, QPoint(0, btn.height()))
    menu.popup(ed.mapToGlobal(at))
    settle()
    m = grab_at(menu)
    menu.hide()
    base = grab_at(ed)
    p = painter(base)
    shadow(p, QRectF(at.x(), at.y(), m.width() / DPR, m.height() / DPR), 6, 10)
    p.drawImage(QPointF(at), m)
    p.end()
    save(crop(base, QRectF(0, 0, max(at.x() + m.width() / DPR + 80, 560),
                           at.y() + m.height() / DPR + 40)), "capture-menu.webp")


def shot_video(ed: EditorWindow, video_path: Path, frame: QImage) -> None:
    ed._clear_document()
    ed.path = video_path
    ed._set_mode("video")
    ed._after_switch()
    v = ed.video
    v.timeline.set_duration(14_200)
    v.timeline.trim_in, v.timeline.trim_out = 1_800, 11_600
    v.timeline.set_position(5_400)
    v._trimmed(1_800, 11_600)
    v.time.setText("00:05 / 00:14")
    v.show_inputs.show()
    v.show_inputs.setChecked(True)
    v.gif_quality.setCurrentIndex(v.gif_quality.findData("good"))
    v.gif_sizer.cancel()                   # the demo video isn't loaded: show a plausible size
    v.gif_size.setText("Size: 2.4 MB")
    ed.path_label.setText(f"{SHOWN_FOLDER}\\{video_path.name}")
    ed.resize(*EDITOR_SIZE)
    settle(0.3)
    img = grab_at(ed)
    # the video picture itself is drawn by the platform's video output, which a widget grab
    # leaves black: paint the recording's frame where the player shows it
    screen = v.screen
    top_left = screen.mapTo(ed, QPoint(0, 0))
    area = QRectF(top_left.x(), top_left.y(), screen.width(), screen.height())
    size = QRectF(0, 0, frame.width(), frame.height()).size()
    size.scale(area.size() * DPR, Qt.KeepAspectRatio)
    target = QRectF(0, 0, size.width() / DPR, size.height() / DPR)
    target.moveCenter(area.center())
    p = painter(img)
    p.fillRect(area, QColor("black"))
    p.drawImage(target, frame)
    # the label, like the video's frame, is another native window a widget grab can't see
    text = "Alt + Left Mouse"
    font, label, margin = inputs.badge_layout(text, frame.size())
    scale = target.height() / frame.height()
    font.setPixelSize(round(font.pixelSize() * scale))
    label = QRectF(0, 0, label.width() * scale, label.height() * scale)
    label.moveCenter(QPointF(target.center().x(), target.bottom() - margin * scale - label.height() / 2))
    inputs.paint_badge(p, label, text, font)
    p.end()
    save(img, "video-editor.webp")


def shot_settings(settings) -> None:
    media.list_microphones = lambda exe: ["Microphone (USB Audio)"]    # whatever this PC has
    dlg = offscreen(SettingsDialog(settings))
    dlg.folder.setText(SHOWN_FOLDER)
    dlg.adjustSize()
    dlg.show()
    settle(0.3)
    # make room for the wrapped hint lines, which adjustSize() measures too narrow
    dlg.resize(dlg.width(), dlg.layout().totalHeightForWidth(dlg.width()))
    settle(0.3)
    save(grab_at(dlg), "settings.webp")
    dlg.tabs.setCurrentIndex(1)
    settle(0.3)
    save(grab_at(dlg), "settings-shortcuts.webp")
    dlg.close()


def shot_overlay(desk: QImage, win: QRectF, mapped: dict[str, QRectF]) -> None:
    screen = QGuiApplication.primaryScreen()
    raw = QImage(desk)
    raw.setDevicePixelRatio(1.0)
    pm = QPixmap.fromImage(raw)
    pm.setDevicePixelRatio(DPR)
    shot = capture.ScreenShot(screen, raw.convertToFormat(QImage.Format_RGB32), pm, DPR,
                              QPoint(0, 0), QRect(0, 0, DESK_W, DESK_H), screen.name())
    chart = mapped["chart"]
    cursor = QPoint(round(chart.x() + 300), round(chart.y() + 150))

    class Cursor:      # the hint is drawn on the screen with the mouse on it
        @staticmethod
        def pos():
            return screen.geometry().center()

    capture.QCursor = Cursor
    session = SimpleNamespace(mode="image", repaint_all=lambda: None, cancel=lambda: None,
                              finish=lambda *a: None)
    children = [mapped[k].toRect() for k in ("nav", "export", "kpi0", "kpi1", "kpi2", "chart",
                                             "table")]
    ov = offscreen(capture.CaptureOverlay(session, shot, [(win.toRect(), children)]))
    ov.setGeometry(0, 0, DESK_W, DESK_H)
    ov.show()
    ov.cursor_pos = cursor
    ov._update_hover()
    ov.cand_index = 1                    # one wheel notch: the chart card instead of the window
    settle()
    save(grab_at(ov), "capture-overlay.webp")
    ov.close()


def place_below(r: QRectF, w: float, h: float, gap: float) -> QPointF:
    """Where the recording and scrolling bars go (see _place_bar and _place_toolbar)."""
    x = max(4, min(r.center().x() - w / 2, DESK_W - w - 4))
    y = r.bottom() + gap
    if y + h > DESK_H:
        y = r.top() - h - gap
    if y < 0:
        y = r.bottom() - h - gap
    return QPointF(x, y)


def draw_widget(p: QPainter, w: QWidget, at: QPointF) -> None:
    p.save()
    p.setBrush(Qt.NoBrush)          # the widget paints with this painter's state
    w.render(p, at.toPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    p.restore()


def shot_record(desk: QImage, mapped: dict[str, QRectF]) -> QImage:
    area = QRectF(mapped["nav"].x(), mapped["nav"].y(), mapped["nav"].width(), 520)
    rect = area.toRect()
    frame = offscreen(recorder._Frame(rect))
    fake = SimpleNamespace(w=rect.width() * DPR, h=rect.height() * DPR,
                           toggle=lambda: None, discard=lambda: None, allow_keys=lambda: None)
    bar = offscreen(recorder._Bar(fake, True, True, True, False))
    bar.adjustSize()
    bar.show()
    settle()
    bar_img = grab_at(bar)
    out = QImage(desk)
    p = painter(out)
    frame.resize(rect.adjusted(-4, -4, 4, 4).size())
    draw_widget(p, frame, QPointF(rect.x() - 4, rect.y() - 4))
    at = place_below(area, bar.width(), bar.height(), 12)
    shadow(p, QRectF(at.x(), at.y(), bar.width(), bar.height()), 4, 10)
    p.drawImage(at, bar_img)
    p.end()
    save(out, "record.webp")
    # the bar while recording
    bar.set_recording()
    bar.time.setText("00:07")
    bar.adjustSize()
    settle()
    save(grab_at(bar), "record-bar.webp")
    bar.close()
    return crop(desk, area)


def shot_scroll(scroll_img: QImage) -> None:
    out = wallpaper()
    p = painter(out)
    notes_window(p, QRectF(890, 110, 360, 260))
    win = QRectF(170, 26, 700, 620)
    client = window(p, win, "Getting started – Harbor Help")
    # a simple browser bar, then the page; the scroll area is the page below the bar
    p.fillRect(QRectF(client.x(), client.y(), client.width(), 40), QColor("#f7f7f8"))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("white"))
    p.drawRoundedRect(QRectF(client.x() + 12, client.y() + 7, client.width() - 24, 26), 13, 13)
    text(p, client.x() + 28, client.y() + 11, "help.harbor.example/getting-started", 12.5,
         "#4b5563")
    page = QRectF(client.x(), client.y() + 40, client.width(), client.height() - 40)
    total = scroll_img.height() / DPR
    offset = max(0.0, min(700.0, total - page.height()))      # scrolled this far so far
    p.drawImage(page, crop(scroll_img, QRectF(0, offset, scroll_img.width() / DPR,
                                              page.height())))
    # scroll bar
    p.setBrush(QColor(0, 0, 0, 60))
    thumb_h = page.height() * page.height() / total
    thumb_y = page.y() + page.height() * offset / total
    p.drawRoundedRect(QRectF(page.right() - 9, thumb_y, 5, thumb_h), 2.5, 2.5)
    rect = page.adjusted(0, 0, -12, 0).toRect()
    frame = offscreen(scrolling._Frame(rect))
    frame.resize(rect.adjusted(-4, -4, 4, 4).size())
    draw_widget(p, frame, QPointF(rect.x() - 4, rect.y() - 4))
    ctrl = SimpleNamespace(can_auto_scroll=True, finish=lambda: None, cancel=lambda: None)
    tb = offscreen(scrolling._Toolbar(ctrl, True))
    tb.status.setText(f"Captured {round((offset + page.height()) * DPR)} px")
    tb.adjustSize()
    tb.show()
    settle()
    tb_img = grab_at(tb)
    tb.close()
    at = place_below(QRectF(rect), tb.width(), tb.height(), 10)
    shadow(p, QRectF(at.x(), at.y(), tb.width(), tb.height()), 4, 10)
    p.drawImage(at, tb_img)
    p.end()
    save(out, "scroll.webp")
    save(scroll_img.scaledToWidth(900, Qt.SmoothTransformation), "scroll-result.webp", 82)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "assets").mkdir(parents=True, exist_ok=True)
    theme.apply("light")
    settle()
    settings = DemoSettings()
    dash, parts = dashboard()
    desk, win, mapped = desktop(dash, parts)
    scroll_img = article()
    paths = make_demo_folder(settings, dash, parts, desk, scroll_img)

    shot_overlay(desk, win, mapped)
    rec_frame = shot_record(desk, mapped)
    shot_scroll(scroll_img)

    doc = document.Doc(base=dash.convertToFormat(QImage.Format_RGB32), path=paths["dash"],
                       items=annotations(parts))
    doc.base.setDevicePixelRatio(1.0)
    ed = open_editor(settings, doc)
    # the tray shows the capture as saved, annotations and all
    ed.render_image().save(str(paths["dash"]))
    os.utime(paths["dash"])
    ed.tray._thumb_queue = [ed.tray.item(i) for i in range(ed.tray.count())]
    ed.tray.refresh()
    settle(0.5)
    ed.select_tool("arrow")
    shown = f"{SHOWN_FOLDER}\\{paths['dash'].name}"
    light = shot_editor(ed, shown, "editor-light.webp")
    tray_top = ed.tray.mapTo(ed, QPoint(0, 0)).y()
    save(crop(light, QRectF(0, tray_top - 36, 640, EDITOR_SIZE[1] - tray_top + 36)),
         "library.webp")
    shot_capture_menu(ed)
    shot_popup(ed)
    ed.select_tool("arrow")
    shot_settings(settings)

    theme.apply("dark")
    settle(0.5)
    shot_editor(ed, shown, "editor-dark.webp")
    theme.apply("light")
    settle(0.5)

    if paths["video"].exists():
        shot_video(ed, paths["video"], rec_frame)
    ed._settle = lambda: True
    ed.undo.setClean()
    ed.close()

    icons.app_icon_image(256).save(str(ROOT / "docs" / "assets" / "logo.png"))
    print("docs/assets/logo.png")
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
