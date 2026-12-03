"""Screen grabbing and the full-screen selection overlay (region / window / element)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from PySide6.QtCore import (SLOT, QEventLoop, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer,
                            QUrl, Signal, Slot)
from PySide6.QtGui import (QColor, QCursor, QFont, QGuiApplication, QImage, QPainter,
                           QPainterPath, QPen, QPixmap, QRegion, QScreen)
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout, QWidget

from . import platform_mac, platform_win
from .theme import UI_FONT, pt

ACCENT = QColor("#ff7a1a")   # orange crosshair / frame
DIM = QColor(0, 0, 0, 115)
# The always-on-top bars of a recording and a scrolling capture. Windows: a tool window, no
# taskbar button. KDE hides an app's tool ("utility") windows while another app is active,
# so the bar with Stop would vanish when you click into the app you record; elsewhere they
# are normal windows (with a taskbar entry). macOS hides tool windows the same way.
BAR_WINDOW = Qt.Tool if platform_win.IS_WIN else Qt.Window


def exclude_from_capture(widget: QWidget) -> None:
    platform_win.exclude_from_capture(widget)
    platform_mac.exclude_from_capture(widget)


def shape_as_frame(widget: QWidget, border: int) -> None:
    """Cut a frame window (drawn around a recording or scrolling-capture area) down to its
    border ring. Outside Windows only: on X11 without desktop compositing a transparent
    window shows black, and recording or scrolling capture would grab that black. A window
    shape works with and without compositing. Windows and macOS keep the transparent window."""
    if not platform_win.IS_WIN and not platform_mac.IS_MAC:
        r = widget.rect()
        inner = r.adjusted(border, border, -border, -border)
        widget.setMask(QRegion(r).subtracted(QRegion(inner)))


@dataclass
class ScreenShot:
    screen: QScreen      # only valid right away; use live_screen() / geo later
    image: QImage        # device pixels
    pixmap: QPixmap      # same, with devicePixelRatio set
    dpr: float
    phys_origin: QPoint  # top-left in physical virtual-desktop pixels
    geo: QRect           # the screen's logical geometry when it was grabbed
    name: str

    def bar_area(self) -> QRect:
        """Where a bar may go. On a Mac the Dock and the menu bar lie above it and would hide it,
        and with it the only way to go on."""
        screen = self.live_screen()
        return screen.availableGeometry() if platform_mac.IS_MAC else screen.geometry()

    def live_screen(self) -> QScreen:
        """Windows replaces QScreen objects when displays are reconfigured (scaling,
        resolution, a monitor waking up), so look the screen up again by name."""
        for s in QGuiApplication.screens():
            if s.name() == self.name:
                return s
        return QGuiApplication.screenAt(self.geo.center()) or QGuiApplication.primaryScreen()


def _external_grab() -> QImage | None:
    """Wayland fallback: Qt cannot read the screen there, so shell out to a tool, or ask the
    desktop's screenshot portal (GNOME has no screenshot command any more)."""
    fd, out = tempfile.mkstemp(suffix=".png")    # only this person can read it
    os.close(fd)
    try:
        for cmd in (["grim", out], ["gnome-screenshot", "-f", out],
                    ["spectacle", "-b", "-n", "-f", "-o", out]):
            if shutil.which(cmd[0]):
                try:
                    subprocess.run(cmd, check=True, timeout=10)
                    img = QImage(out)
                    if not img.isNull():
                        return img
                except (subprocess.SubprocessError, OSError):
                    pass
    finally:
        os.unlink(out)
    return None if _gnome_would_refuse() else _portal_grab()


class _PortalReply(QObject):
    """The answer to one portal request (its Request object's Response signal)."""
    done = Signal()
    count = 0

    def __init__(self) -> None:
        super().__init__()
        self.code, self.results = None, {}

    @Slot("uint", "QVariantMap")
    def response(self, code, results) -> None:
        self.code, self.results = int(code), dict(results)
        self.done.emit()


PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_WAIT_MS = 120_000    # the first time, the desktop asks whether ClipShot may take screenshots


def _portal_grab() -> QImage | None:
    """All screens, from org.freedesktop.portal.Screenshot. Non-interactive: the desktop asks
    once ("Allow ClipShot to take screenshots?") and remembers the answer. None if there is no
    portal, the answer was no, or nobody answered in time."""
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusMessage
    except ImportError:
        return None
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return None
    _PortalReply.count += 1
    token = f"clipshot{os.getpid()}_{_PortalReply.count}"
    # the request's path is known beforehand, so the answer can't come before we listen
    sender = bus.baseService().lstrip(":").replace(".", "_")
    path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
    reply = _PortalReply()
    signal = (PORTAL, path, "org.freedesktop.portal.Request", "Response")
    if not bus.connect(*signal, reply, SLOT("response(uint,QVariantMap)")):
        return None
    try:
        call = QDBusMessage.createMethodCall(PORTAL, "/org/freedesktop/portal/desktop",
                                             "org.freedesktop.portal.Screenshot", "Screenshot")
        call.setArguments(["", {"handle_token": token, "interactive": False}])
        if bus.call(call).type() != QDBusMessage.ReplyMessage:
            return None                 # no portal, or it has no Screenshot
        if reply.code is None:
            loop = QEventLoop()
            reply.done.connect(loop.quit)
            QTimer.singleShot(PORTAL_WAIT_MS, loop.quit)
            loop.exec(QEventLoop.ExcludeUserInputEvents)
        if reply.code is None:          # nobody answered: take the question away
            bus.call(QDBusMessage.createMethodCall(PORTAL, path, "org.freedesktop.portal.Request",
                                                   "Close"))
            return None
        if reply.code != 0:
            return None
        file = QUrl(str(reply.results.get("uri", ""))).toLocalFile()
        if not file:
            return None
        img = QImage(file)
        try:
            os.unlink(file)             # the portal made it for this request only
        except OSError:
            pass
        return None if img.isNull() else img
    finally:
        bus.disconnect(*signal, reply, SLOT("response(uint,QVariantMap)"))



# how desktops name the systemd unit they start an app in, as the portal reads it:
# app-gnome-clipshot-1234.scope, app-gnome-clipshot-autostart.service, app-clipshot@1.service
_UNIT = re.compile(r"app-(?:[0-9A-Za-z]+-)?(.+?)(?:-autostart)?(?:@[0-9A-Za-z]*)?\.service"
                   r"|app-(?:[0-9A-Za-z]+-)?(.+?)-[0-9A-Za-z]*\.scope")
STORE = ("org.freedesktop.impl.portal.PermissionStore",
         "/org/freedesktop/impl/portal/PermissionStore",
         "org.freedesktop.impl.portal.PermissionStore")


def _portal_app_id() -> str:
    """The name the screenshot portal knows ClipShot by: "clipshot" when the menu entry or the
    sign-in started it, "" when something else did (a terminal, for example)."""
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as f:
            unit = f.read().strip().splitlines()[-1].rsplit("/", 1)[-1]
    except (OSError, IndexError):
        return ""
    m = _UNIT.fullmatch(unit)
    if not m:
        return ""
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda h: chr(int(h[1], 16)), m[1] or m[2])


def _store_call(method: str, *args):
    """A call to the desktop's permission store, where the portal keeps its answers; None if
    it fails."""
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusMessage
    except ImportError:
        return None
    call = QDBusMessage.createMethodCall(*STORE, method)
    call.setArguments(list(args))
    reply = QDBusConnection.sessionBus().call(call)
    return reply.arguments() if reply.type() == QDBusMessage.ReplyMessage else None


def screenshot_answer() -> str | None:
    """What the desktop remembers about ClipShot taking screenshots: "yes", "no", or None."""
    reply = _store_call("GetPermission", "screenshot", "screenshot", _portal_app_id())
    values = list(reply[0]) if reply else []
    return str(values[0]) if values else None


def _gnome_would_refuse() -> bool:
    """GNOME asks whether ClipShot may take screenshots only while a ClipShot window has the
    focus (when it knows ClipShot by name). Otherwise it refuses, or with no window in focus
    GNOME 46 never answers at all, so ClipShot's own window had better ask."""
    win = QGuiApplication.focusWindow()     # may be the editor, hidden for the capture
    return ("GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
            and (win is None or not win.isVisible())
            and _portal_app_id() != ""
            and screenshot_answer() is None)


def ask_for_screenshots() -> bool:
    """After the person clicked Ask: request a screenshot from the portal again, so that the
    desktop asks its question. An earlier Deny is forgotten first, or it wouldn't ask. Call it
    while a ClipShot window is in front: GNOME asks only the app that has the focus."""
    if screenshot_answer() == "no":
        _store_call("DeletePermission", "screenshot", "screenshot", _portal_app_id())
    return _portal_grab() is not None


class ScreenshotPermission(QDialog):
    """Under Wayland, when the desktop gave no screenshot. GNOME asks once whether ClipShot may
    take screenshots, but only while a ClipShot window has the focus, so a capture started by
    a shortcut over another app gets a refusal instead of the question. This window is in
    front: its Ask button requests a screenshot again. Accepted once the desktop allowed it."""

    INTRO = ("Under Wayland, apps can't read the screen themselves: your desktop decides "
             "whether ClipShot may take screenshots. It asks only once, and only while a "
             "ClipShot window is in front.\n\nClick Ask, then choose Allow.")
    WAITING = "Waiting for your answer in the desktop's window..."
    DENIED = ("You chose Deny, so ClipShot can't take screenshots. Click Ask to be asked again, "
              "then choose Allow.")
    NOTHING = ("Your desktop didn't give ClipShot a screenshot. If it asked nothing, it may have "
               "no screenshot portal: on wlroots desktops such as Sway, install grim. "
               "An X11 session works too.")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ClipShot")
        self._text = QLabel(self.DENIED if screenshot_answer() == "no" else self.INTRO)
        self._text.setWordWrap(True)
        self._text.setMinimumWidth(pt(300))
        buttons = QDialogButtonBox()
        self.ask = buttons.addButton("Ask", QDialogButtonBox.ActionRole)   # keeps the window open
        self.ask.setDefault(True)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.rejected.connect(self.reject)
        self.ask.clicked.connect(self._on_ask)
        layout = QVBoxLayout(self)
        layout.addWidget(self._text)
        layout.addWidget(buttons)

    def text(self) -> str:
        return self._text.text()

    def _on_ask(self) -> None:
        self.ask.setEnabled(False)
        self._text.setText(self.WAITING)
        if ask_for_screenshots():
            self.accept()
            return
        self.ask.setEnabled(True)
        self._text.setText(self.DENIED if screenshot_answer() == "no" else self.NOTHING)

def _mac_grab(screen: QScreen) -> QImage | None:
    """For when Qt's grab fails: macOS has been phasing out the call it relies on."""
    fd, out = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        number = platform_mac.display_index(screen.geometry()) + 1
        subprocess.run(["screencapture", "-x", "-D", str(number), out], check=True, timeout=10)
        img = QImage(out)
        return None if img.isNull() else img
    except (subprocess.SubprocessError, OSError):
        return None
    finally:
        os.unlink(out)


def is_wayland() -> bool:
    return sys.platform.startswith("linux") and bool(os.environ.get("WAYLAND_DISPLAY"))


def _desktop_rect() -> QRect:
    r = QRect()
    for s in QGuiApplication.screens():
        r = r.united(s.geometry())
    return r


def grab_screen(screen: QScreen, origins: dict | None = None,
                desktop: QImage | None = None) -> ScreenShot:
    """desktop: a Wayland grab of all screens (from Spectacle and co.), if already taken."""
    geo = screen.geometry()
    pm = screen.grabWindow(0)
    img = pm.toImage()
    if (img.isNull() or _looks_black(img)) and is_wayland():
        full = desktop if desktop is not None else _external_grab()
        if full is not None:
            # the tool's image is in device pixels; crop this screen's part at that scale
            box = _desktop_rect()
            sx = full.width() / box.width() if box.width() else 1.0
            sy = full.height() / box.height() if box.height() else 1.0
            img = full.copy(round((geo.x() - box.x()) * sx), round((geo.y() - box.y()) * sy),
                            round(geo.width() * sx), round(geo.height() * sy))
            pm = QPixmap.fromImage(img)
    if img.isNull() and platform_mac.IS_MAC:
        grabbed = _mac_grab(screen)
        if grabbed is not None:
            img = grabbed
            pm = QPixmap.fromImage(img)
    dpr = img.width() / geo.width() if geo.width() else 1.0
    pm.setDevicePixelRatio(dpr)
    img.setDevicePixelRatio(1.0)    # captures are handled in raw device pixels everywhere
    origins = origins if origins is not None else platform_win.monitor_origins()
    ox, oy = origins.get(screen.name(), (geo.x(), geo.y()))
    return ScreenShot(screen, img.convertToFormat(QImage.Format_RGB32), pm, dpr, QPoint(ox, oy),
                      QRect(geo), screen.name())


def to_device(r: QRect, shot: ScreenShot) -> QRect:
    """A rect in the screen's logical coordinates -> the screenshot's device pixels."""
    d = shot.dpr
    x1, y1 = round(r.left() * d), round(r.top() * d)
    x2, y2 = round((r.right() + 1) * d), round((r.bottom() + 1) * d)
    return QRect(x1, y1, x2 - x1, y2 - y1).intersected(shot.image.rect())


def capture_area(area: QRect) -> QImage | None:
    """Screenshot of an area in desktop coordinates, pixel for pixel what selecting the same
    area by hand gives. None if no screen shows it any more."""
    screen = QGuiApplication.screenAt(area.center())
    if screen is None:
        return None
    shot = grab_screen(screen)
    dev = to_device(area.translated(-shot.geo.topLeft()), shot)
    return shot.image.copy(dev) if dev.width() > 1 and dev.height() > 1 else None


def _looks_black(img: QImage) -> bool:
    if img.isNull():                    # Wayland: Qt got nothing at all
        return True
    small = img.scaled(16, 16)
    return all(QColor(small.pixel(x, y)).value() < 3 for x in range(16) for y in range(16))


def grab_all() -> list[ScreenShot]:
    origins = platform_win.monitor_origins()
    screens = QGuiApplication.screens()
    desktop = None
    if is_wayland() and screens and _looks_black(screens[0].grabWindow(0).toImage()):
        desktop = _external_grab()       # one tool run for all screens, not one per screen
    return [grab_screen(s, origins, desktop) for s in screens]


class Countdown(QWidget):
    """Delay before a screenshot. It never takes focus, so a menu opened during the delay
    stays open. Click it to cancel."""
    finished = Signal()
    cancelled = Signal()

    def __init__(self, seconds: int) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setCursor(Qt.PointingHandCursor)
        self.left = seconds
        self.resize(250, 96)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self._tick)

    def start(self) -> None:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        self.move(geo.center().x() - self.width() // 2, geo.top() + 40)
        self.show()
        exclude_from_capture(self)
        platform_mac.float_above_all(self)
        self.timer.start()

    def skip(self) -> None:
        """Capture now instead of waiting for the rest of the delay."""
        self.left = 1
        self._tick()

    def _tick(self) -> None:
        self.left -= 1
        if self.left > 0:
            self.update()
            return
        self.timer.stop()
        self.close()
        # give the window a moment to leave the screen before it is grabbed
        QTimer.singleShot(150, self.finished.emit)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(30, 30, 30, 230))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)
        p.setPen(QColor("#ff7a1a"))
        p.setFont(QFont(UI_FONT, pt(30), QFont.Bold))
        p.drawText(QRect(0, 4, self.width(), 58), Qt.AlignCenter, str(self.left))
        p.setPen(QColor(230, 230, 230))
        p.setFont(QFont(UI_FONT, pt(9)))
        p.drawText(QRect(0, 60, self.width(), 28), Qt.AlignCenter,
                   "Screenshot in… · click here to cancel")

    def mousePressEvent(self, _e) -> None:
        self.timer.stop()
        self.close()
        self.cancelled.emit()


class CaptureOverlay(QWidget):
    """One frozen-screenshot overlay per monitor."""

    def __init__(self, session: "CaptureSession", shot: ScreenShot, windows) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.session = session
        self.shot = shot
        self.windows = windows        # [(QRect window, [QRect children])], local logical
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setMouseTracking(True)
        self.setCursor(Qt.BlankCursor)
        self.press_pos: QPoint | None = None
        self.cursor_pos = self.mapFromGlobal(QCursor.pos())
        self.selection: QRect | None = None
        self.dragging = False
        self.candidates: list[QRect] = []
        self.cand_index = 0
        self._update_hover()

    # --- geometry helpers ----------------------------------------------
    def to_device(self, r: QRect) -> QRect:
        return to_device(r, self.shot)

    def hover_rect(self) -> QRect | None:
        if self.candidates:
            return self.candidates[min(self.cand_index, len(self.candidates) - 1)]
        return None

    def _update_hover(self) -> None:
        p = self.cursor_pos
        prev = self.hover_rect()
        self.candidates = []
        for win, children in self.windows:
            if win.contains(p):
                inner = sorted((c for c in children if c.contains(p)),
                               key=lambda c: c.width() * c.height(), reverse=True)
                self.candidates = [win] + [c for c in inner if c != win]
                break
        if not self.candidates:
            self.candidates = [self.rect()]
        if prev not in self.candidates:
            self.cand_index = 0

    def resizeEvent(self, e) -> None:
        # The first hover was worked out at Qt's default window size. Redo it at the real
        # size: X11 sends no mouse move when a window appears under a mouse that stays still.
        self.cursor_pos = self.mapFromGlobal(QCursor.pos())
        self._update_hover()
        super().resizeEvent(e)

    def active_rect(self) -> QRect | None:
        if self.dragging and self.selection is not None:
            return self.selection
        if self.underMouse() or self.rect().contains(self.cursor_pos):
            return self.hover_rect()
        return None

    # --- painting -------------------------------------------------------
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.drawPixmap(0, 0, self.shot.pixmap)
        rect = self.active_rect()
        dim = QPainterPath()
        dim.addRect(QRectF(self.rect()))
        if rect is not None:
            hole = QPainterPath()
            hole.addRect(QRectF(rect))
            dim = dim.subtracted(hole)
        p.fillPath(dim, DIM)

        if rect is not None:
            p.setPen(QPen(ACCENT, 2))
            p.drawRect(QRectF(rect).adjusted(1, 1, -1, -1))
            dev = self.to_device(rect)
            self._draw_label(p, f"{dev.width()} × {dev.height()}", rect.topLeft() + QPoint(0, -26))

        if not self.rect().contains(self.cursor_pos):
            self._draw_hint(p)
            return
        c = self.cursor_pos
        # crosshair
        p.setPen(QPen(QColor(255, 122, 26, 200), 1, Qt.DashLine))
        p.drawLine(0, c.y(), self.width(), c.y())
        p.drawLine(c.x(), 0, c.x(), self.height())
        self._draw_magnifier(p, c)
        self._draw_hint(p)

    def _draw_label(self, p: QPainter, text: str, pos: QPoint) -> None:
        p.setFont(QFont(UI_FONT, pt(9), QFont.DemiBold))
        fm = p.fontMetrics()
        box = QRect(pos, fm.size(0, text)).adjusted(-6, -3, 6, 3)
        if box.top() < 0:
            box.moveTop(4)
        box.moveLeft(max(2, min(box.left(), self.width() - box.width() - 2)))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(30, 30, 30, 220))
        p.drawRoundedRect(box, 4, 4)
        p.setPen(Qt.white)
        p.drawText(box, Qt.AlignCenter, text)

    def _draw_hint(self, p: QPainter) -> None:
        if self.dragging:
            return
        if self.session.mode == "scroll":
            text = ("Scrolling capture: drag over the area to scroll, or click a window  ·  "
                    "Esc to cancel")
        elif self.session.mode == "video":
            text = ("Record video: drag an area or click a window  ·  Enter for the whole "
                    "screen  ·  Esc to cancel")
        else:
            # only Windows tells what's inside a window
            wheel = "Mouse wheel picks smaller/larger element  ·  " if platform_win.IS_WIN else ""
            text = f"Drag to capture a region  ·  Click to capture a window  ·  {wheel}Esc to cancel"
        if self.screen() is not QGuiApplication.screenAt(QCursor.pos()):
            return
        p.setFont(QFont(UI_FONT, pt(10)))
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(text) + 28
        box = QRect((self.width() - w) // 2, 18, w, fm.height() + 14)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(30, 30, 30, 225))
        p.drawRoundedRect(box, 8, 8)
        p.setPen(Qt.white)
        p.drawText(box, Qt.AlignCenter, text)

    def _draw_magnifier(self, p: QPainter, c: QPoint) -> None:
        d = self.shot.dpr
        dx, dy = int(c.x() * d), int(c.y() * d)
        n, size = 15, 120
        src = self.shot.image.copy(dx - n // 2, dy - n // 2, n, n)
        zoom = QPixmap.fromImage(src.scaled(size, size, Qt.IgnoreAspectRatio, Qt.FastTransformation))
        x, y = c.x() + 22, c.y() + 22
        if x + size + 4 > self.width():
            x = c.x() - size - 22
        if y + size + 40 > self.height():
            y = c.y() - size - 62
        box = QRect(x, y, size, size)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(30, 30, 30, 230))
        p.drawRoundedRect(box.adjusted(-3, -3, 3, 38), 6, 6)
        p.drawPixmap(box, zoom)
        cell = size / n
        p.setPen(QPen(ACCENT, 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(x + cell * (n // 2), y + cell * (n // 2), cell, cell))
        color = QColor(self.shot.image.pixel(min(max(dx, 0), self.shot.image.width() - 1),
                                             min(max(dy, 0), self.shot.image.height() - 1)))
        p.setPen(Qt.white)
        p.setFont(QFont(UI_FONT, pt(8)))
        p.drawText(QRect(x, y + size + 2, size, 16), Qt.AlignCenter, f"{dx}, {dy}")
        p.drawText(QRect(x, y + size + 17, size, 16), Qt.AlignCenter,
                   color.name().upper())

    # --- input ----------------------------------------------------------
    def mouseMoveEvent(self, e) -> None:
        self.cursor_pos = e.position().toPoint()
        if self.press_pos is not None:
            if not self.dragging and (self.cursor_pos - self.press_pos).manhattanLength() > 4:
                self.dragging = True
            if self.dragging:
                a, b = self.press_pos, self.cursor_pos
                self.selection = QRect(min(a.x(), b.x()), min(a.y(), b.y()),
                                       abs(b.x() - a.x()), abs(b.y() - a.y()))
        else:
            self._update_hover()
        self.session.repaint_all()

    def leaveEvent(self, _e) -> None:
        self.cursor_pos = QPoint(-10000, -10000)
        self.update()

    def wheelEvent(self, e) -> None:
        if self.dragging or not self.candidates:
            return
        step = 1 if e.angleDelta().y() < 0 else -1
        self.cand_index = max(0, min(len(self.candidates) - 1, self.cand_index + step))
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.RightButton:
            self.session.cancel()
            return
        if e.button() == Qt.LeftButton:
            self.press_pos = e.position().toPoint()
            self.dragging = False

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.LeftButton or self.press_pos is None:
            return
        rect = self.selection if self.dragging else self.hover_rect()
        self.press_pos = None
        self.dragging = False
        if rect is None or rect.width() < 2 or rect.height() < 2:
            self.selection = None
            self.update()
            return
        self.session.finish(self, rect)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self.session.cancel()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.session.finish(self, self.rect())


class CaptureSession(QObject):
    """Shows overlays on all monitors and reports the user's choice.

    mode "image": emits area_chosen(QRect in desktop coordinates), then captured(QImage)
    mode "scroll" / "video": emits region_selected(ScreenShot, QRect local logical rect)
    """
    captured = Signal(QImage)
    area_chosen = Signal(QRect)
    region_selected = Signal(object, QRect)
    cancelled = Signal()
    failed = Signal()        # Wayland: the desktop gave no screenshot (no tool, or not allowed)

    def __init__(self, mode: str = "image", parent=None) -> None:
        super().__init__(parent)
        self.mode = mode
        self.overlays: list[CaptureOverlay] = []

    def start(self) -> None:
        shots = grab_all()
        if is_wayland() and (not shots or any(s.image.isNull() for s in shots)):
            self.failed.emit()
            return
        wins = platform_mac.list_windows() if platform_mac.IS_MAC else platform_win.list_windows()
        for shot in shots:
            geo = shot.screen.geometry()
            local = []
            for w in wins:
                r = self._phys_to_local(w.rect, shot, geo)
                if r is None:
                    continue
                kids = [k for k in (self._phys_to_local(c, shot, geo) for c in w.children)
                        if k is not None]
                local.append((r, kids))
            ov = CaptureOverlay(self, shot, local)
            ov.winId()
            ov.windowHandle().setScreen(shot.screen)
            ov.setGeometry(geo)
            self.overlays.append(ov)
        for ov in self.overlays:
            if platform_win.IS_WIN or platform_mac.IS_MAC:
                ov.show()          # (full screen on a Mac is a Space of its own, sliding in)
                platform_mac.float_above_all(ov)
            else:
                # Wayland ignores window positions; on X11 the desktop's panel stays above
                # a normal window. A full-screen window is placed on its screen and on top.
                ov.showFullScreen()
            ov.raise_()
        target = next((o for o in self.overlays
                       if o.shot.screen is QGuiApplication.screenAt(QCursor.pos())),
                      self.overlays[0] if self.overlays else None)
        if target:
            target.activateWindow()
            target.setFocus()
            target.grabKeyboard()

    @staticmethod
    def _phys_to_local(r, shot: ScreenShot, geo: QRect) -> QRect | None:
        d = 1.0 if platform_mac.IS_MAC else shot.dpr      # macOS lists windows in points
        ox, oy = shot.phys_origin.x(), shot.phys_origin.y()
        x1, y1 = (r[0] - ox) / d, (r[1] - oy) / d
        x2, y2 = (r[2] - ox) / d, (r[3] - oy) / d
        rect = QRect(round(x1), round(y1), round(x2 - x1), round(y2 - y1))
        clipped = rect.intersected(QRect(0, 0, geo.width(), geo.height()))
        return clipped if clipped.width() > 4 and clipped.height() > 4 else None

    def repaint_all(self) -> None:
        for ov in self.overlays:
            ov.update()

    def _close(self) -> None:
        for ov in self.overlays:
            ov.releaseKeyboard()
            ov.close()
        self.overlays = []

    def cancel(self) -> None:
        self._close()
        self.cancelled.emit()

    def finish(self, overlay: CaptureOverlay, rect: QRect) -> None:
        shot = overlay.shot
        if self.mode in ("scroll", "video"):
            self._close()
            # let the overlay disappear before the scroller / recorder starts grabbing
            QTimer.singleShot(150, lambda: self.region_selected.emit(shot, rect))
            return
        img = shot.image.copy(overlay.to_device(rect))
        self._close()
        self.area_chosen.emit(rect.translated(shot.geo.topLeft()))
        self.captured.emit(img)
