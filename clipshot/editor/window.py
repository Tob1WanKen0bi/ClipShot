"""The main window. Capture buttons along the top, drawing tools down the left (like
Photoshop), the open capture in the middle and every capture in a tray along the bottom."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import shiboken6
from PySide6.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer,
                            QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont,
                           QGuiApplication, QImage, QKeySequence, QPainter, QPalette, QPen,
                           QPixmap, QUndoStack)
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QButtonGroup, QColorDialog,
                               QFileDialog, QFrame, QGraphicsPixmapItem, QGraphicsScene,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QPushButton, QSizePolicy, QSlider, QStackedWidget,
                               QToolBar, QToolButton, QVBoxLayout, QWidget)

from .. import document, icons, media, platform_mac, shortcuts, theme, wintab
from ..document import Doc
from ..library import TRAY_LIMIT, CaptureList, copy_file_to_clipboard, show_in_folder
from .canvas import CanvasView
from .commands import AddCommand, CropCommand, EraseCommand, MoveCommand, RemoveCommand, StateCommand
from .items import OUTLINE_KINDS, PEN_PRESSURE, ImageItem, StepItem, StrokeItem, item_from_state
from .video import VideoPage

INK_COLORS = ["#000000", "#FFFFFF", "#7A7574", "#E81123", "#FF8C00", "#FFE100",
              "#16C60C", "#00B7C3", "#0063B1", "#886CE4", "#E3008C", "#8E562E"]
HIGHLIGHT_COLORS = ["#FFF100", "#FFB900", "#FF4F4F", "#FF66FF", "#B4A0FF",
                    "#00E5FF", "#7CFC00", "#2BFFA8"]
OUTLINE_COLORS = ["#FFFFFF", "#000000", "#7A7574", "#FFE100"]
SMOOTH_TOOLS = ("pen", "highlighter")      # tools with a Smoothing slider
FILE_APP = "Finder" if media.IS_MAC else "Explorer"
DEFAULT_SMOOTHING = 3                      # gentle

# name, tooltip ({key}: its shortcut), default color, default size, (min, max) -- None = no style popup
TOOLS = [
    ("select", "Select & move{key}", None),
    ("pen", "Ballpoint pen{key}", ("#E81123", 4, (1, 30), "Thickness")),
    ("highlighter", "Highlighter{key}", ("#FFF100", 18, (6, 48), "Thickness")),
    ("eraser", "Eraser{key} – rubs out pen and highlighter strokes, removes other marks whole",
     ("#000000", 20, (4, 120), "Size")),
    None,
    ("arrow", "Arrow{key} – Shift snaps to 45°", ("#E81123", 5, (1, 20), "Thickness")),
    ("line", "Line{key} – Shift snaps to 45°", ("#E81123", 4, (1, 20), "Thickness")),
    ("rect", "Rectangle{key} – Shift for square", ("#E81123", 4, (1, 20), "Thickness")),
    ("ellipse", "Ellipse{key} – Shift for circle", ("#E81123", 4, (1, 20), "Thickness")),
    None,
    ("text", "Text{key}", ("#E81123", 28, (10, 120), "Font size")),
    ("step", "Step number{key}", ("#E81123", 36, (16, 96), "Size")),
    ("blur", "Pixelate{key}", ("#000000", 12, (3, 40), "Block size")),
    None,
    ("crop", "Crop or enlarge the canvas{key}", None),
]
TOOL_INFO = {t[0]: t for t in TOOLS if t}
COLORLESS = {"blur", "eraser"}             # these only have a size
PAGES = {"image": 0, "video": 1, "empty": 2}


def _canvas(img: QImage, rect: QRect) -> QImage:
    """The part of img inside rect. Where rect reaches past img, the canvas is transparent."""
    if img.rect().contains(rect):
        return img.copy(rect)
    out = QImage(rect.size(), QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.drawImage(-rect.x(), -rect.y(), img)
    p.end()
    return out


def _opaque(img: QImage) -> bool:
    """No pixel of this ARGB32_Premultiplied picture is transparent."""
    px = np.frombuffer(img.constBits(), np.uint32).reshape(img.height(), img.bytesPerLine() // 4)
    return bool((px[:, :img.width()] >> 24 == 255).all())


class PressurePreview(QWidget):
    """A pen stroke from the lightest touch to full pressure."""

    def __init__(self, color: QColor, size: int, pressure: tuple[int, int]) -> None:
        super().__init__()
        self.color, self.thickness, self.pressure = color, size, pressure
        self.setFixedHeight(52)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # sizes that don't fit are shown smaller
        scale = min(1.0, (self.height() - 14) / max(1.0, self.thickness * self.pressure[1] / 100))
        p.scale(scale, scale)
        w, h = self.width() / scale, self.height() / scale
        edge = 4 / scale + self.thickness
        stroke = StrokeItem(self.color, self.thickness, pressure=True)
        stroke.pressure_range = self.pressure
        n = 60
        stroke.points = [QPointF(edge + (w - 2 * edge) * i / n,
                                 h / 2 + 5 / scale * math.sin(i / n * 2 * math.pi)) for i in range(n + 1)]
        stroke.pressures = [i / n for i in range(n + 1)]
        stroke.set_style(self.color, self.thickness)
        p.fillPath(stroke.path(), self.color)


class StylePopup(QFrame):
    """Flyout with colour swatches and a size slider, the pen's menu."""

    def __init__(self, parent, tool: str, color: QColor, size: int, on_change,
                 outline: QColor | None = None, on_outline=None,
                 smoothing: int | None = None, on_smoothing=None,
                 pressure: tuple[int, int] | None = None, on_pressure=None) -> None:
        super().__init__(parent, Qt.Popup)
        _, label, (dcol, dsize, (lo, hi), size_label) = TOOL_INFO[tool]
        self.on_change = on_change
        self.on_outline = on_outline
        self.on_smoothing = on_smoothing
        self.on_pressure = on_pressure
        self.color = QColor(color)
        self.outline = outline
        self.setFrameShape(QFrame.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        title = QLabel(label.split("{")[0])
        title.setStyleSheet("font-weight:600;")
        lay.addWidget(title)

        if tool not in COLORLESS:
            grid = QGridLayout()
            grid.setSpacing(6)
            colors = HIGHLIGHT_COLORS if tool == "highlighter" else INK_COLORS
            for i, c in enumerate(colors):
                b = QToolButton()
                b.setFixedSize(28, 28)
                ring = "#0078d4" if QColor(c) == self.color else "rgba(128,128,128,0.6)"
                b.setStyleSheet(f"QToolButton{{background:{c};border:2px solid {ring};"
                                "border-radius:14px;}QToolButton:hover{border-color:#0078d4;}")
                b.clicked.connect(lambda _=False, c=c: self._pick(QColor(c)))
                grid.addWidget(b, i // 6, i % 6)
            lay.addLayout(grid)
            more = QToolButton()
            more.setText("More colours…")
            more.setAutoRaise(True)
            more.clicked.connect(self._custom)
            lay.addWidget(more, 0, Qt.AlignLeft)

        row = QHBoxLayout()
        row.addWidget(QLabel(size_label))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(lo, hi)
        self.slider.setValue(size)
        self.slider.setMinimumWidth(170)
        self.value = QLabel(str(size))
        self.value.setMinimumWidth(26)
        self.slider.valueChanged.connect(self._sized)
        row.addWidget(self.slider)
        row.addWidget(self.value)
        lay.addLayout(row)

        # how much shaky input is evened out while drawing
        self.smooth_slider: QSlider | None = None
        if smoothing is not None:
            srow = QHBoxLayout()
            srow.addWidget(QLabel("Smoothing"))
            self.smooth_slider = QSlider(Qt.Horizontal)
            self.smooth_slider.setRange(0, 10)
            self.smooth_slider.setValue(smoothing)
            self.smooth_slider.setMinimumWidth(170)
            self.smooth_slider.setToolTip("Evens out shaky lines while you draw (new strokes)")
            self.smooth_value = QLabel()
            self.smooth_value.setMinimumWidth(26)
            self._show_smoothing(smoothing)
            self.smooth_slider.valueChanged.connect(self._smoothed)
            srow.addWidget(self.smooth_slider)
            srow.addWidget(self.smooth_value)
            lay.addLayout(srow)

        # how much a pen's pressure changes the width
        self.preview: PressurePreview | None = None
        if pressure is not None:
            grid = QGridLayout()
            grid.setVerticalSpacing(6)
            self.pressure_sliders, self.pressure_values = [], []
            for i, (text, ends, tip) in enumerate((
                    ("Pressure start", (0, 100), "Line width at the lightest touch, in % of the thickness"),
                    ("Pressure end", (100, 200), "Line width at full pressure, in % of the thickness"))):
                slider = QSlider(Qt.Horizontal)
                slider.setRange(*ends)
                slider.setPageStep(10)
                slider.setValue(pressure[i])
                slider.setMinimumWidth(130)
                slider.setToolTip(tip)
                value = QLabel(f"{pressure[i]}%")
                value.setMinimumWidth(38)
                slider.valueChanged.connect(self._pressed)
                name = QLabel(text)
                name.setToolTip(tip)
                for column, widget in enumerate((name, slider, value)):
                    grid.addWidget(widget, i, column)
                self.pressure_sliders.append(slider)
                self.pressure_values.append(value)
            lay.addLayout(grid)
            self.preview = PressurePreview(self.color, size, pressure)
            self.preview.setToolTip("From the lightest touch to full pressure, with a pen or tablet")
            lay.addWidget(self.preview)

        self.outline_buttons: list[tuple[QToolButton, str | None]] = []
        if tool in OUTLINE_KINDS:
            # a second colour around the strokes keeps them readable on any background
            orow = QHBoxLayout()
            orow.setSpacing(6)
            orow.addWidget(QLabel("Outline"))
            orow.addSpacing(4)
            for c in [None] + OUTLINE_COLORS:
                b = QToolButton()
                b.setFixedSize(24, 24)
                b.setToolTip("No outline" if c is None else "Outline colour")
                if c is None:
                    b.setText("✕")
                b.clicked.connect(lambda _=False, c=c: self._pick_outline(
                    None if c is None else QColor(c)))
                orow.addWidget(b)
                self.outline_buttons.append((b, c))
            more_outline = QToolButton()
            more_outline.setText("…")
            more_outline.setToolTip("Other outline colour")
            more_outline.setAutoRaise(True)
            more_outline.clicked.connect(self._custom_outline)
            orow.addWidget(more_outline)
            orow.addStretch(1)
            lay.addLayout(orow)
            self._mark_outline()

    def _show_smoothing(self, v: int) -> None:
        self.smooth_value.setText("Off" if v == 0 else str(v))

    def _smoothed(self, v: int) -> None:
        self._show_smoothing(v)
        if self.on_smoothing:
            self.on_smoothing(v)

    def _pressed(self) -> None:
        start, end = (s.value() for s in self.pressure_sliders)
        for label, v in zip(self.pressure_values, (start, end)):
            label.setText(f"{v}%")
        self.preview.pressure = (start, end)
        self.preview.update()
        if self.on_pressure:
            self.on_pressure(start, end)

    def _mark_outline(self) -> None:
        current = self.outline.name().upper() if self.outline is not None else None
        for b, c in self.outline_buttons:
            ring = "#0078d4" if c == current else "rgba(128,128,128,0.6)"
            bg = c if c is not None else "transparent"
            b.setStyleSheet(f"QToolButton{{background:{bg};border:2px solid {ring};"
                            "border-radius:12px;}QToolButton:hover{border-color:#0078d4;}")

    def _pick_outline(self, c: QColor | None) -> None:
        self.outline = c
        self._mark_outline()
        if self.on_outline:
            self.on_outline(c)

    def _custom_outline(self) -> None:
        c = QColorDialog.getColor(self.outline or QColor("white"), self, "Pick an outline colour")
        if c.isValid():
            self._pick_outline(c)

    def _pick(self, c: QColor) -> None:
        self.color = c
        self.on_change(self.color, self.slider.value())
        self.close()

    def _custom(self) -> None:
        c = QColorDialog.getColor(self.color, self, "Pick a colour")
        if c.isValid():
            self._pick(c)

    def _sized(self, v: int) -> None:
        self.value.setText(str(v))
        if self.preview is not None:
            self.preview.thickness = v
            self.preview.update()
        self.on_change(self.color, v)


class SwatchButton(QToolButton):
    """Colour and size of the current tool at the foot of the tool bar, like Photoshop's
    colour chips. Click it to change them."""

    def __init__(self, editor: "EditorWindow") -> None:
        super().__init__()
        self.editor = editor
        self.setFixedSize(46, 54)
        self.setAutoRaise(True)
        self.clicked.connect(lambda: editor.show_style_popup(editor.view.tool, self))

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        style = self.editor.current_style()
        if style is None:
            return
        color, size = style
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        text = self.palette().color(QPalette.WindowText)
        if self.editor.view.tool not in COLORLESS:
            center = QPointF(self.width() / 2, 19)
            outline = self.editor.tool_outline(self.editor.view.tool)
            if outline is not None:
                p.setPen(QPen(self.palette().color(QPalette.Mid), 1))
                p.setBrush(outline)
                p.drawEllipse(center, 15, 15)
            p.setPen(QPen(self.palette().color(QPalette.Mid), 1.5))
            p.setBrush(color)
            p.drawEllipse(center, 11, 11)
        f = QFont(self.font())
        f.setPointSizeF(theme.pt(8))
        p.setFont(f)
        p.setPen(text)
        p.drawText(QRectF(0, 33, self.width(), 16), Qt.AlignCenter, f"{size} px")


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


class EmptyPage(QWidget):
    """Shown when there is nothing to edit yet."""

    def __init__(self, editor: "EditorWindow") -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        title = QLabel("No capture open")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet(f"font-size:{theme.pt(20)}pt;font-weight:600;")
        self.hint = QLabel()
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setStyleSheet(f"color:gray;font-size:{theme.pt(11)}pt;")
        lay.addWidget(title)
        lay.addSpacing(6)
        lay.addWidget(self.hint)
        lay.addSpacing(18)
        row = QHBoxLayout()
        row.addStretch(1)
        self.buttons = []
        for mode, name, label in (("image", "capture", "Capture"),
                                  ("scroll", "scroll", "Scrolling capture"),
                                  ("video", "record", "Record video")):
            b = QPushButton(label)
            b.setIconSize(QSize(22, 22))
            b.setMinimumHeight(40)
            b.setMinimumWidth(150)
            b.clicked.connect(lambda _=False, m=mode: editor.capture_requested.emit(m))
            row.addWidget(b)
            self.buttons.append((b, name))
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def update_text(self, s) -> None:
        keys = [s.hotkey_capture, s.hotkey_scroll, s.hotkey_video]
        text = "Take a screenshot or record your screen."
        if any(keys):
            text += (f" Hotkeys: {keys[0] or '–'} capture · {keys[1] or '–'} scrolling · "
                     f"{keys[2] or '–'} video")
        elif media.IS_WIN:
            text += " Set hotkeys in Settings."
        else:
            # Linux: KDE shortcuts run the menu actions; Settings explains how to add them
            text += " Settings shows how to add keyboard shortcuts."
        self.hint.setText(text)


class EditorWindow(QMainWindow):
    """One window: the open capture in the middle, all captures in the tray.

    Clicking another capture in the tray switches to it; its annotations stay editable.
    """
    saved = Signal(Path)
    capture_requested = Signal(str)        # "image" | "scroll" | "video"
    settings_requested = Signal()
    delay_changed = Signal()

    def __init__(self, settings, doc: Doc | None = None) -> None:
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowIcon(icons.app_icon())
        self.settings = settings
        self.mode = "empty"
        self.path: Path | None = None
        self._digest: str | None = None
        # PySide does not keep scene items alive: undo commands hold the ones drawn, this list
        # holds the rest (loaded from disk, or text still being typed)
        self._kept_items: list = []
        self._icon_targets: list = []      # (widget or action, icon name), redone on theme change
        self._theme_pending = False
        self._z = 0
        self._styles: dict[str, tuple[QColor, int]] = {}
        self._outlines: dict[str, QColor] = {}
        self._smoothing = {t: settings.tool_smoothing(t, DEFAULT_SMOOTHING) for t in SMOOTH_TOOLS}
        self._pen_pressure = settings.pen_pressure(PEN_PRESSURE)
        for name, info in TOOL_INFO.items():
            if info[2]:
                col, size = settings.tool_style(name, info[2][0], info[2][1])
                self._styles[name] = (QColor(col), size)
            if name in OUTLINE_KINDS and QColor.isValidColorName(settings.tool_outline(name)):
                self._outlines[name] = QColor(settings.tool_outline(name))
        self._prev_tool = "pen"

        self.scene = QGraphicsScene(self)
        self.bg_item = QGraphicsPixmapItem()
        self.bg_item.setZValue(-1000)
        self.bg_item.setTransformationMode(Qt.SmoothTransformation)
        self.scene.addItem(self.bg_item)
        blank = QImage(800, 500, QImage.Format_RGB32)
        blank.fill(Qt.white)
        self.set_base_image(blank)
        self.home = self.base_rect()       # the canvas without what it grew by itself

        self.undo = QUndoStack(self)
        self.undo.cleanChanged.connect(lambda _c: self._update_title())
        self.view = CanvasView(self)
        self.view.zoomChanged.connect(lambda z: self.zoom_label.setText(f"{round(z * 100)}%"))
        self.video = VideoPage(self)
        self.video.exported.connect(self._exported)
        self.empty = EmptyPage(self)
        self.stack = QStackedWidget()
        for page in (self.view, self.video, self.empty):
            self.stack.addWidget(page)

        self.tray = CaptureList(settings)
        self.tray.open_requested.connect(self.open_path)
        self.tray.insert_requested.connect(self._insert_file)
        self.tray.renamed.connect(self.file_renamed)
        self.tray.deleted.connect(self.files_deleted)
        self.tray.before_drag = self._save_if_dragged
        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.stack, 1)
        lay.addWidget(self.tray)
        self.setCentralWidget(central)

        self._build_topbar()
        self._build_toolbox()
        self._build_statusbar()
        self._build_shortcuts()
        self.update_hotkey_tips()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self.settings.always_on_top)
        last = self.settings.last_tool
        self.select_tool(last if last in TOOL_INFO and last != "crop" else "pen")
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _s: self._schedule_theme())
        QApplication.instance().installEventFilter(self)      # see eventFilter
        if doc is not None:
            self._load(doc)
        else:
            self._show_empty()
        self._refresh_theme()
        self._initial_size()
        self.apply_tablet_input()

    def set_always_on_top(self, on: bool) -> None:
        self.settings.always_on_top = on
        # straight to the native window: setWindowFlag would hide the editor and show it again
        flags = self.windowFlags() | Qt.WindowStaysOnTopHint
        if not on:
            # not "& ~": PySide's ~ on window flags also drops the close button's, which greys it
            flags ^= Qt.WindowStaysOnTopHint
        self.overrideWindowFlags(flags)
        if self.windowHandle() is not None:
            self.windowHandle().setFlags(self.windowFlags())

    def focus_capture(self) -> None:
        """Keys act on the open capture, not on the tray, where Del deletes files."""
        self.stack.currentWidget().setFocus()

    def keyPressEvent(self, e) -> None:
        if self.tray.hasFocus() and self.mode == "image":
            self.view.keyPressEvent(e)           # what the tray left: tools, nudging, ...
        else:
            super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:
        if self.tray.hasFocus() and self.mode == "image":
            self.view.keyReleaseEvent(e)
        else:
            super().keyReleaseEvent(e)

    def apply_tablet_input(self) -> None:
        """Open or close the Wintab reader to match Settings › Pen tablet."""
        want = getattr(self.settings, "tablet_input", "ink") == "wintab"
        if want and self.view.wintab is None:
            self.view.wintab = wintab.Reader.open(int(self.winId()))
        elif not want and self.view.wintab is not None:
            self.view.wintab.close()
            self.view.wintab = None

    def changeEvent(self, e) -> None:
        if e.type() == QEvent.ActivationChange and self.isActiveWindow() \
                and self.view.wintab is not None:
            self.view.wintab.to_front()      # our Wintab context gets the pen while active
        super().changeEvent(e)

    # ----------------------------------------------------------- UI building
    def _set_icon(self, obj, name: str) -> None:
        obj.setIcon(icons.icon(name))
        self._icon_targets.append((obj, name))

    def _action(self, tb: QToolBar, icon_name: str, text: str, slot, tip: str | None = None,
                with_text: bool = False) -> QAction:
        a = QAction(text, self)
        self._set_icon(a, icon_name)
        a.setToolTip(platform_mac.key_text(tip or text))
        a.triggered.connect(slot)
        tb.addAction(a)
        if with_text:
            tb.widgetForAction(a).setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        return a

    @staticmethod
    def _spacer(vertical: bool = False) -> QWidget:
        w = QWidget()
        w.setSizePolicy(QSizePolicy.Preferred if vertical else QSizePolicy.Expanding,
                        QSizePolicy.Expanding if vertical else QSizePolicy.Preferred)
        return w

    def _build_topbar(self) -> None:
        tb = QToolBar("Capture", self)
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(22, 22))
        tb.setContextMenuPolicy(Qt.PreventContextMenu)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self.topbar = tb
        self.act_capture = self._action(tb, "capture", "Capture",
                                        lambda: self.capture_requested.emit("image"),
                                        with_text=True)
        # the arrow beside Capture: the same area as last time, and a delay (to open a menu
        # before the screenshot)
        btn = tb.widgetForAction(self.act_capture)
        btn.setPopupMode(QToolButton.MenuButtonPopup)
        delay_menu = QMenu(btn)
        self.act_previous = delay_menu.addAction(icons.icon("capture"), "Capture previous area")
        self.act_previous.triggered.connect(lambda: self.capture_requested.emit("previous"))
        delay_menu.addSeparator()
        delay_group = QActionGroup(delay_menu)
        self.delay_actions = {}
        for n in range(6):
            a = delay_menu.addAction("No delay" if n == 0 else f"{n} second delay")
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, n=n: self.set_capture_delay(n))
            delay_group.addAction(a)
            self.delay_actions[n] = a
        btn.setMenu(delay_menu)
        self.act_scroll = self._action(tb, "scroll", "Scrolling capture",
                                       lambda: self.capture_requested.emit("scroll"),
                                       with_text=True)
        self.act_record = self._action(tb, "record", "Record video",
                                       lambda: self.capture_requested.emit("video"),
                                       with_text=True)
        tb.addSeparator()
        self.act_undo = self._action(tb, "undo", "Undo", self.do_undo)
        self.act_redo = self._action(tb, "redo", "Redo", self.do_redo)
        self.undo.canUndoChanged.connect(lambda ok: self.act_undo.setEnabled(ok and self.mode == "image"))
        self.undo.canRedoChanged.connect(lambda ok: self.act_redo.setEnabled(ok and self.mode == "image"))
        self.act_undo.setEnabled(False)
        self.act_redo.setEnabled(False)

        # crop confirm buttons (only visible while cropping)
        self.crop_sep = tb.addSeparator()
        self.act_crop_ok = self._action(tb, "check", "Apply crop", self.apply_crop,
                                        "Apply crop (Enter)", with_text=True)
        self.act_crop_cancel = self._action(tb, "close", "Cancel", self.cancel_crop,
                                            "Cancel crop (Esc)")
        for a in (self.crop_sep, self.act_crop_ok, self.act_crop_cancel):
            a.setVisible(False)

        tb.addWidget(self._spacer())
        # no Save, Save as or drag handle: captures are saved as they're taken and edits when
        # switching or closing; Ctrl+S and Ctrl+Shift+S still work, and thumbnails drag out
        self.act_copy = self._action(tb, "copy", "Copy", self.copy_to_clipboard)
        tb.addSeparator()
        self._action(tb, "folder", "Open folder", self.open_folder,
                     "Open the captures folder")
        self._action(tb, "settings", "Settings", self.settings_requested.emit, "Settings")
        self.act_on_top = self._action(tb, "pin", "Always on top", self.set_always_on_top,
                                       "Keep this window above other windows")
        self.act_on_top.setCheckable(True)
        self.act_on_top.setChecked(self.settings.always_on_top)
        self.theme_btn = QToolButton()
        self._set_icon(self.theme_btn, "theme")
        self.theme_btn.setAutoRaise(True)
        self.theme_btn.setIconSize(QSize(22, 22))
        self.theme_btn.setToolTip("Theme: light or dark")
        self.theme_btn.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.theme_btn)
        group = QActionGroup(menu)
        self.theme_actions = {}
        for key, label in theme.THEMES.items():
            a = menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self.settings.theme == key)
            a.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            group.addAction(a)
            self.theme_actions[key] = a
        self.theme_btn.setMenu(menu)
        tb.addWidget(self.theme_btn)

    def _build_toolbox(self) -> None:
        tb = QToolBar("Tools", self)
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(22, 22))
        tb.setContextMenuPolicy(Qt.PreventContextMenu)
        self.addToolBar(Qt.LeftToolBarArea, tb)
        self.toolbox = tb
        self.tool_buttons: dict[str, QToolButton] = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for t in TOOLS:
            if t is None:
                tb.addSeparator()
                continue
            name = t[0]
            b = QToolButton()
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setIconSize(QSize(22, 22))
            b.setMinimumSize(42, 38)
            b.clicked.connect(lambda _=False, n=name: self._tool_clicked(n))
            self.group.addButton(b)
            tb.addWidget(b)
            self.tool_buttons[name] = b
            self._refresh_tool_icon(name)
        tb.addWidget(self._spacer(vertical=True))
        self.swatch = SwatchButton(self)
        tb.addWidget(self.swatch)

    def _build_statusbar(self) -> None:
        sb = self.statusBar()
        self.size_label = QLabel()
        self.path_label = QLabel()
        self.path_label.setStyleSheet("color:gray;")
        self.zoom_label = QLabel("100%")
        self.fit_btn = QToolButton()
        self._set_icon(self.fit_btn, "zoomfit")
        self.fit_btn.setAutoRaise(True)
        self.fit_btn.clicked.connect(self.view.fit)
        self.one_btn = QToolButton()
        self._set_icon(self.one_btn, "zoom100")
        self.one_btn.setAutoRaise(True)
        self.one_btn.clicked.connect(lambda: self.view.set_zoom(1.0))
        self.tray_btn = QToolButton()
        self.tray_btn.setAutoRaise(True)
        self.tray_btn.setToolTip(f"Show or hide the tray of your {TRAY_LIMIT} newest captures")
        self.tray_btn.clicked.connect(lambda: self._toggle_tray(not self.tray.isVisibleTo(self)))
        self._toggle_tray(self.settings.show_tray)
        sb.addWidget(self.path_label, 1)
        sb.addPermanentWidget(self.tray_btn)
        for w in (self.size_label, self.fit_btn, self.one_btn, self.zoom_label):
            sb.addPermanentWidget(w)
        self._update_status()

    def _build_shortcuts(self) -> None:
        slots = {
            "undo": self.do_undo, "redo": self.do_redo,
            "copy": self._copy_shortcut, "paste": self._paste_shortcut,
            "select_all": self._select_all, "save": self.save, "save_as": self.save_as,
            "zoom_in": lambda: self.view.zoom_by(1.25), "zoom_out": lambda: self.view.zoom_by(0.8),
            "fit": self.view.fit, "actual_size": lambda: self.view.set_zoom(1.0),
            "close": self.close,
            "thinner": lambda: self.step_size(-1), "thicker": lambda: self.step_size(1),
            "trim_in": self.video.set_in_here, "trim_out": self.video.set_out_here,
            "trim_reset": self.video.reset_trim, "play": self.video.toggle_play,
            "frame_back": lambda: self.video.step(frames=-1),
            "frame_forward": lambda: self.video.step(frames=1),
            "second_back": lambda: self.video.step(ms=-1000),
            "second_forward": lambda: self.video.step(ms=1000),
        }
        for name in TOOL_INFO:
            slots[f"tool_{name}"] = lambda n=name: self.select_tool(n)
        self.shortcuts: dict[str, QAction] = {}
        for name, slot in slots.items():          # the tray has "newer" and "older"
            a = QAction(self)
            a.triggered.connect(lambda _=False, f=slot: f())
            self.addAction(a)
            self.shortcuts[name] = a
        self._enable_shortcuts()
        self.apply_shortcuts()

    def _enable_shortcuts(self) -> None:
        """Drawing keys only work in images and the player's only in videos, so both can use the
        same ones, and in images Space still pans and the arrows still nudge."""
        for name, a in self.shortcuts.items():
            a.setEnabled(shortcuts.SCOPE[name] in ("editor", self.mode))

    def apply_shortcuts(self) -> None:
        """Use the keys chosen in Settings, and name them in the tips."""
        keys = shortcuts.active(self.settings)
        for name, a in self.shortcuts.items():
            a.setShortcuts([QKeySequence(k) for k in keys[name]])
        self._keys = {name: shortcuts.native(k[0]) if k else "" for name, k in keys.items()}
        for name, b in self.tool_buttons.items():
            _, tip, style = TOOL_INFO[name]
            b.setToolTip(tip.format(key=self._key_tip(f"tool_{name}"))
                         + ("" if not style else "\nClick again for the size" if name in COLORLESS
                            else "\nClick again for colour & size"))
        sizes = " and ".join(filter(None, (self._keys["thinner"], self._keys["thicker"])))
        self.swatch.setToolTip("Colour and size of the current tool\n"
                               + (f"{sizes} make it smaller or larger · " if sizes else "")
                               + "hold Alt and click to pick a colour")
        self.act_undo.setToolTip("Undo" + self._key_tip("undo"))
        self.act_redo.setToolTip("Redo" + self._key_tip("redo"))
        self.fit_btn.setToolTip("Fit to window" + self._key_tip("fit"))
        self.one_btn.setToolTip("Actual size" + self._key_tip("actual_size"))
        self._show_copy_tip()
        self.video.show_keys(self._keys)

    def _key_tip(self, name: str) -> str:
        return f" ({self._keys[name]})" if self._keys[name] else ""

    def _show_copy_tip(self) -> None:
        self.act_copy.setToolTip(("Copy the file" if self.mode == "video" else
                                  "Copy with all annotations") + self._key_tip("copy"))

    def set_capture_delay(self, seconds: int) -> None:
        self.settings.capture_delay = seconds
        self.update_hotkey_tips()
        self.delay_changed.emit()

    def update_hotkey_tips(self) -> None:
        s = self.settings
        delay = s.capture_delay
        self.delay_actions[delay].setChecked(True)
        self.act_capture.setText(f"Capture ({delay} s)" if delay else "Capture")
        capture_tip = "Capture a region or window" + (f" after {delay} s" if delay else "")
        for a, label, key in ((self.act_capture, capture_tip, s.hotkey_capture),
                              (self.act_scroll, "Scrolling capture", s.hotkey_scroll),
                              (self.act_record, "Record a video of your screen", s.hotkey_video)):
            a.setToolTip(platform_mac.key_text(f"{label} ({key})") if key else label)
        self.act_capture.setToolTip(self.act_capture.toolTip()
                                    + "\nArrow: the previous area again, or a delay of 1–5 s")
        key = s.hotkey_previous
        self.act_previous.setText(f"Capture previous area\t{key}" if key else
                                  "Capture previous area")
        self.act_previous.setToolTip("Capture exactly the same area as the last screenshot"
                                     if s.last_area is not None else
                                     "No screenshot yet: you pick the area this time")
        self.empty.update_text(s)

    def _toggle_tray(self, on: bool) -> None:
        self.settings.show_tray = on
        self.tray.setVisible(on)
        # say what a click does: a checked toggle looked like a label once it was off
        self.tray_btn.setText("▾ Hide recent captures" if on else "▸ Show recent captures")

    def _initial_size(self) -> None:
        screen = QGuiApplication.screenAt(self.cursor().pos()) or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        img = self.base_rect()
        dpr = screen.devicePixelRatio()
        w = min(int(avail.width() * 0.85), max(1100, int(img.width() / dpr) + 160))
        h = min(int(avail.height() * 0.85), max(760, int(img.height() / dpr) + 300))
        self.resize(w, h)
        self.move(avail.center() - QPoint(w // 2, h // 2))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, self.view.fit)

    def eventFilter(self, obj, e) -> bool:
        # A key no shortcut has taken. Qt misses signs typed with AltGr, such as [ (AltGr+8) and
        # ] (AltGr+9) on German keyboards, so compare what was typed.
        if e.type() == QEvent.KeyPress and isinstance(obj, QWidget) and obj.window() is self \
                and not isinstance(obj, (QLineEdit, QAbstractSpinBox)) and not self.view.typing():
            for name in shortcuts.pressed(e):
                for a in self.shortcuts.values():
                    if a.isEnabled() and any(k.toString() == name for k in a.shortcuts()):
                        a.trigger()
                        return True
        return super().eventFilter(obj, e)

    # ----------------------------------------------------------- theme
    def set_theme(self, key: str) -> None:
        self.settings.theme = key
        theme.apply(key)
        self.theme_actions[key].setChecked(True)

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            self._schedule_theme()

    def _schedule_theme(self) -> None:
        if not self._theme_pending:
            self._theme_pending = True
            QTimer.singleShot(0, self._refresh_theme)

    def _refresh_theme(self) -> None:
        """Icons are drawn in the palette's text colour, so redraw them for the new theme."""
        if not shiboken6.isValid(self):
            return                  # closed since this was scheduled
        self._theme_pending = False
        for obj, name in self._icon_targets:
            obj.setIcon(icons.icon(name))
        for name in self.tool_buttons:
            self._refresh_tool_icon(name)
        for b, name in self.empty.buttons:
            b.setIcon(icons.icon(name))
        self.tray.apply_style()
        self.view.update_background()
        self.video.refresh_icons()
        self.swatch.update()

    # ----------------------------------------------------------- documents
    def open_path(self, path: Path) -> bool:
        if self.path is not None and path == self.path:
            return True
        if media.is_video(path):
            if not self._settle():
                self.tray.select_path(self.path)
                return False
            self._load_video(path)
            return True
        doc = document.load(path)
        if doc is None:
            QMessageBox.warning(self, "ClipShot", f"Could not open\n{path}")
            self.tray.select_path(self.path)
            return False
        return self.open_doc(doc)

    def open_doc(self, doc: Doc) -> bool:
        """Switch to another capture, saving (or asking about) the current one first."""
        if not self._settle():
            self.tray.select_path(self.path)
            return False
        self._load(doc)
        QTimer.singleShot(0, self.view.fit)
        return True

    def open_latest(self) -> None:
        paths = self.tray.paths()
        if paths:
            self.open_path(paths[0])
        else:
            self._show_empty()

    def _clear_document(self) -> None:
        if self.view.tool == "crop":
            self.cancel_crop()
        self.scene.clearSelection()
        self.undo.clear()
        for it in self.annotations():
            self.scene.removeItem(it)
        self._kept_items = []
        self._z = 0
        self._digest = None

    def _set_mode(self, mode: str) -> None:
        if mode != "video" and self.video.path is not None:
            self.video.unload()
        self.mode = mode
        self.stack.setCurrentIndex(PAGES[mode])
        image = mode == "image"
        self.toolbox.setEnabled(image)
        self.act_undo.setEnabled(image and self.undo.canUndo())
        self.act_redo.setEnabled(image and self.undo.canRedo())
        self.act_copy.setEnabled(mode != "empty")
        self._show_copy_tip()
        for w in (self.size_label, self.fit_btn, self.one_btn, self.zoom_label):
            w.setVisible(image)
        self._enable_shortcuts()

    def _load(self, doc: Doc) -> None:
        self._clear_document()
        alpha = doc.base.hasAlphaChannel()
        self.set_base_image(doc.base.convertToFormat(
            QImage.Format_ARGB32_Premultiplied if alpha else QImage.Format_RGB32))
        home = QRect(*doc.home) if doc.home else QRect()
        self.home = home if not home.isEmpty() and self.base_rect().contains(home) else self.base_rect()
        for st in doc.items:
            item = item_from_state(st, doc.images.get(st.get("image", "")))
            if item is None:
                continue
            self._kept_items.append(item)
            self.scene.addItem(item)
            z = st["z"]
            if st["kind"] == "highlighter":
                self._z = max(self._z, round((z + 500) * 1000))
            elif st["kind"] != "blur":
                self._z = max(self._z, int(z))
            if hasattr(item, "start_editing"):
                self.register_new_text(item, already_added=True)
        self.path = doc.path
        self._digest = doc.digest
        self._set_mode("image")
        self.undo.setClean()
        self._after_switch()

    def _load_video(self, path: Path) -> None:
        self._clear_document()
        self.path = path
        self._set_mode("video")
        self.video.load(path)
        self._after_switch()

    def _show_empty(self) -> None:
        self._clear_document()
        self.path = None
        self._set_mode("empty")
        self._after_switch()

    def _after_switch(self) -> None:
        self._update_title()
        self._update_status()
        self.tray.refresh()
        self.tray.select_path(self.path)

    def _settle(self) -> bool:
        """Save or discard pending edits. Returns False if the user cancelled."""
        if self.mode != "image":
            return True
        self.commit_text_edits()
        if self.undo.isClean():
            return True
        if self.settings.autosave_edits and self.path is not None:
            return self.save()
        r = QMessageBox.question(self, "ClipShot", "Save changes to this capture?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        return r == QMessageBox.Discard or (r == QMessageBox.Save and self.save())

    def to_doc(self) -> Doc:
        items, images = [], {}
        for it in sorted(self.annotations(), key=lambda i: i.zValue()):
            st = dict(it.get_state(), kind=it.kind)
            if isinstance(it, ImageItem):
                st["image"] = f"img{len(images)}.png"
                images[st["image"]] = it.image
            items.append(st)
        return Doc(base=self.scene.base_image, path=self.path, items=items, images=images,
                   home=list(self.home.getRect()) if self.home != self.base_rect() else None,
                   digest=self._digest)

    def file_renamed(self, old: Path, new: Path) -> None:
        """Called just before the tray renames a file (and again to undo a failed rename)."""
        if self.path != old:
            return
        if self.mode == "video":
            self.video.unload()           # Windows can't rename a file the player holds
        self.path = new
        self._update_title()
        self._update_status()

        def reselect() -> None:
            if self.path != new or not new.exists():
                return
            if self.mode == "video":
                self.video.load(new)
            self.tray.select_path(new)
        QTimer.singleShot(0, reselect)

    def files_deleted(self, paths: list[Path]) -> None:
        """Called just before the tray moves files to the recycle bin."""
        if self.path not in paths:
            return
        # the open capture is going away: on to its neighbour, as in Explorer, so Del pressed
        # again carries on from here instead of going back to the newest
        if self.mode == "video":
            self.video.unload()
        listed = self.tray.paths()
        kept_before = (sum(p not in paths for p in listed[:listed.index(self.path)])
                       if self.path in listed else 0)
        self.undo.clear()
        self.path = None
        rest = [p for p in listed if p not in paths]
        if rest:
            self.open_path(rest[min(kept_before, len(rest) - 1)])
        else:
            self._show_empty()

    def _exported(self, out: Path) -> None:
        self.statusBar().showMessage(f"Exported {out.name}  ·  {out.parent}", 8000)
        show_in_folder(out)

    def open_folder(self) -> None:
        folder = self.settings.save_dir
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ----------------------------------------------------------- insert images
    def insert_image(self, img: QImage, center: QPointF | None = None) -> None:
        """Place a picture on the capture as a movable, resizable object."""
        if img.isNull() or self.mode != "image":
            return
        img = img.convertToFormat(QImage.Format_ARGB32)
        img.setDevicePixelRatio(1.0)
        base = QRectF(self.base_rect())
        w, h = float(img.width()), float(img.height())
        scale = min(1.0, base.width() * 0.6 / w, base.height() * 0.6 / h)
        w, h = max(4.0, w * scale), max(4.0, h * scale)
        c = center if center is not None else base.center()
        rect = QRectF(c.x() - w / 2, c.y() - h / 2, w, h)
        self.commit_text_edits()
        if self.view.tool == "crop":
            self.cancel_crop()
        item = ImageItem(img, rect)
        item.setZValue(self.next_z("image"))
        self.scene.addItem(item)
        self.push(AddCommand(self.scene, [item], "Insert image"))
        self.scene.clearSelection()
        item.setSelected(True)
        self.select_tool("select")
        self.view.setFocus()

    def _insert_file(self, path: Path) -> None:
        if self.mode != "image":
            self.statusBar().showMessage("Open a screenshot first to insert an image into it", 3000)
            return
        img = QImage(str(path))
        if img.isNull():
            QMessageBox.warning(self, "ClipShot", f"Could not open\n{path}")
            return
        self.insert_image(img)

    def _paste_shortcut(self) -> None:
        if self.mode != "image":
            return
        focus = self.scene.focusItem()
        if focus is not None and hasattr(focus, "textCursor") and \
                focus.textInteractionFlags() & Qt.TextEditorInteraction:
            focus.textCursor().insertText(QApplication.clipboard().text())
            return
        mime = QApplication.clipboard().mimeData()
        img = CanvasView._dropped_image(mime) if mime is not None else None
        if img is None:
            self.statusBar().showMessage("The clipboard has no image to paste", 2500)
            return
        self.insert_image(img)

    # ----------------------------------------------------------- tools & styles
    def _tool_clicked(self, name: str) -> None:
        if name == self.view.tool and TOOL_INFO[name][2]:
            self.show_style_popup(name)
            return
        self._set_tool(name)

    def select_tool(self, name: str) -> None:
        self.tool_buttons[name].setChecked(True)
        self._set_tool(name)

    def _set_tool(self, name: str) -> None:
        if self.view.tool != "crop":
            self._prev_tool = self.view.tool
        self.tool_buttons[name].setChecked(True)
        self.view.set_tool(name)
        cropping = name == "crop"
        if not cropping and name != self.settings.last_tool:
            self.settings.last_tool = name
        for a in (self.crop_sep, self.act_crop_ok, self.act_crop_cancel):
            a.setVisible(cropping)
        if cropping:
            self.statusBar().showMessage("Drag the edges inward to crop, or outward to make "
                                         "the canvas larger. Enter applies, Esc cancels.", 8000)
        self.swatch.update()
        self.view.setFocus()

    def current_style(self) -> tuple[QColor, int] | None:
        return self._styles.get(self.view.tool)

    def show_style_popup(self, name: str, anchor: QWidget | None = None) -> None:
        if name not in self._styles:
            return
        color, size = self._styles[name]
        popup = StylePopup(self, name, color, size, lambda c, s: self._style_changed(name, c, s),
                           self.tool_outline(name), lambda c: self._outline_changed(name, c),
                           self._smoothing.get(name), lambda v: self._smoothing_changed(name, v),
                           self._pen_pressure if name == "pen" else None, self._pressure_changed)
        btn = anchor or self.tool_buttons[name]
        popup.adjustSize()
        pos = btn.mapToGlobal(QPoint(btn.width() + 6, 0))
        avail = (btn.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        pos.setY(min(pos.y(), avail.bottom() - popup.height() - 4))
        popup.move(pos)
        popup.show()

    def step_size(self, direction: int) -> None:
        """Make the current tool one step thinner or thicker (and the selected elements of it)."""
        tool = self.view.tool
        if tool not in self._styles:
            return
        color, size = self._styles[tool]
        _, _, (_, _, (lo, hi), label) = TOOL_INFO[tool]
        new = max(lo, min(hi, size + direction * max(1, round(size * 0.1))))
        if new != size:
            self._style_changed(tool, color, new)
        self.statusBar().showMessage(f"{label}: {new} px", 1500)

    def pick_color(self, pos: QPointF) -> None:
        """Alt-click: the colour under the cursor, annotations included, becomes the colour
        of the current tool (and of its selected elements)."""
        tool = self.view.tool
        if tool not in self._styles:
            return
        x, y = math.floor(pos.x()), math.floor(pos.y())
        color = QColor()
        if self.base_rect().contains(x, y):
            selected = self.scene.selectedItems()
            self.scene.clearSelection()         # no selection frames in the sample
            px = QImage(1, 1, QImage.Format_ARGB32)
            px.fill(Qt.transparent)
            p = QPainter(px)
            self.scene.render(p, QRectF(0, 0, 1, 1), QRectF(x, y, 1, 1))
            p.end()
            for it in selected:
                it.setSelected(True)
            color = px.pixelColor(0, 0)
        if not color.isValid() or color.alpha() == 0:
            self.statusBar().showMessage("No colour there to pick", 2000)
            return
        color.setAlpha(255)
        self._style_changed(tool, color, self._styles[tool][1])
        name = TOOL_INFO[tool][1].split("{")[0]
        self.statusBar().showMessage(f"Picked {color.name().upper()} for {name}", 2500)

    def _style_changed(self, tool: str, color: QColor, size: int) -> None:
        self._styles[tool] = (QColor(color), size)
        self.settings.set_tool_style(tool, color.name(), size)
        self._refresh_tool_icon(tool)
        self.swatch.update()
        if tool == self.view.tool:
            self.view.refresh_cursor()        # the brush circle shows the new size
        targets = [it for it in self.scene.selectedItems()
                   if getattr(it, "is_annotation", False) and it.kind == tool]
        if targets:
            old = [it.get_state() for it in targets]
            for it in targets:
                it.set_style(color, size)
            self.push(StateCommand(targets, old, [it.get_state() for it in targets], "Style"))

    def _outline_changed(self, tool: str, outline: QColor | None) -> None:
        if outline is None:
            self._outlines.pop(tool, None)
        else:
            self._outlines[tool] = QColor(outline)
        self.settings.set_tool_outline(tool, outline.name(QColor.HexArgb) if outline else "")
        self.swatch.update()
        targets = [it for it in self.scene.selectedItems()
                   if getattr(it, "is_annotation", False) and it.kind == tool]
        if targets:
            old = [it.get_state() for it in targets]
            for it in targets:
                it.set_outline(outline)
            self.push(StateCommand(targets, old, [it.get_state() for it in targets], "Outline"))

    def _smoothing_changed(self, tool: str, level: int) -> None:
        self._smoothing[tool] = level        # for new strokes; drawn ones stay as they are
        self.settings.set_tool_smoothing(tool, level)

    def _pressure_changed(self, start: int, end: int) -> None:
        self._pen_pressure = (start, end)
        self.settings.set_pen_pressure(start, end)
        targets = [it for it in self.scene.selectedItems()
                   if isinstance(it, StrokeItem) and it.pressures is not None]
        if targets:
            old = [it.get_state() for it in targets]
            for it in targets:
                it.set_pressure_range(start, end)
            self.push(StateCommand(targets, old, [it.get_state() for it in targets], "Pen pressure"))

    def _refresh_tool_icon(self, name: str) -> None:
        underline = self._styles[name][0] if name in self._styles and name not in COLORLESS else None
        self.tool_buttons[name].setIcon(icons.icon(name, underline=underline))

    # ----------------------------------------------------------- canvas API
    def tool_style(self, tool: str) -> tuple[QColor, int]:
        return self._styles[tool]

    def tool_outline(self, tool: str) -> QColor | None:
        return self._outlines.get(tool)

    def tool_smoothing(self, tool: str) -> int:
        return self._smoothing.get(tool, 0)

    def pen_pressure(self) -> tuple[int, int]:
        return self._pen_pressure

    def next_z(self, tool: str) -> float:
        self._z += 1
        return -500 + self._z * 0.001 if tool == "highlighter" else float(self._z)

    def next_step_number(self) -> int:
        nums = [it.number for it in self.scene.items() if isinstance(it, StepItem)]
        return max(nums, default=0) + 1

    def push(self, cmd) -> None:
        rect = self._canvas_rect(cmd)
        if rect is None:
            self.undo.push(cmd)
            return
        # an element reaches past the edge: grow the canvas (transparent) so it stays fully
        # visible. Or it no longer does: take that part away again. All in the same undo step,
        # with the view where it was
        anchor = self.view.mapToScene(self.view.viewport().rect().center())
        img = self.scene.base_image
        new, offset = _canvas(img, rect), QPointF(rect.topLeft())
        home = self.home.translated(-rect.topLeft())
        if new.hasAlphaChannel() and home == new.rect() and _opaque(new):
            new = new.convertToFormat(QImage.Format_RGB32)      # a plain screenshot again
        self.undo.beginMacro(cmd.text())
        self.undo.push(cmd)
        self.undo.push(CropCommand(self, img, new, offset, home, "Fit canvas"))
        self.undo.endMacro()
        self.view.centerOn(anchor - offset)

    def _canvas_rect(self, cmd) -> QRect | None:
        """The canvas that fits after this command, or None if the current one does. It grows
        to show what the command adds, moves or changes, and gives up what it grew before once
        nothing is there any more. A manual crop is left alone until those elements change."""
        if self.mode != "image" or self.view.tool == "crop":
            return None
        if isinstance(cmd, MoveCommand):
            moved = zip(cmd.items, cmd.new)
        elif isinstance(cmd, (AddCommand, StateCommand)):
            moved = ((it, it.pos()) for it in cmd.items)
        elif isinstance(cmd, (RemoveCommand, EraseCommand)):
            moved = ()
        else:
            return None
        base = self.base_rect()
        need, changed = QRectF(self.home), set()
        for it, pos in moved:
            changed.add(it)
            if it.kind != "blur":     # pixelating empty canvas shows nothing
                need = need.united(it.paint_rect().translated(pos - it.pos()))
        if self.home != base:
            # what the others show of themselves now keeps its place
            gone = set(cmd.items if isinstance(cmd, RemoveCommand) else getattr(cmd, "removed", ()))
            for it in self.annotations():
                if it not in changed and it not in gone and it.kind != "blur":
                    need = need.united(it.paint_rect() & QRectF(base))
        rect = need.toAlignedRect()
        return None if rect == base else rect

    def base_rect(self):
        return self.scene.base_image.rect()

    def set_base_image(self, img: QImage) -> None:
        img.setDevicePixelRatio(1.0)    # one scene unit = one image pixel
        self.scene.base_image = img
        self.bg_item.setPixmap(QPixmap.fromImage(img))
        self.scene.setSceneRect(QRectF(img.rect()))
        if hasattr(self, "size_label"):
            self._update_status()
        self.scene.update()

    def annotations(self) -> list:
        return [it for it in self.scene.items()
                if it.parentItem() is None and getattr(it, "is_annotation", False)]

    def shift_annotations(self, offset: QPointF) -> None:
        for it in self.annotations():
            it.moveBy(offset.x(), offset.y())

    def register_new_text(self, item, already_added: bool = False) -> None:
        item.on_edit_finished = self._text_edit_finished
        item._pending_add = not already_added
        if not already_added:
            self._kept_items.append(item)    # nothing else holds it until typing ends

    def _text_edit_finished(self, item, before: dict | None) -> None:
        if item.scene() is None:
            return
        after = item.get_state()
        pending = getattr(item, "_pending_add", False)
        item._pending_add = False
        if item.kind == "text" and not after["text"].strip():
            if pending:
                self.scene.removeItem(item)
            else:
                self.push(RemoveCommand(self.scene, [item], "Delete text"))
            return
        if pending:
            self.push(AddCommand(self.scene, [item], "Add text"))
        elif before is not None and before != after:
            self.push(StateCommand([item], [before], [after], "Edit text"))

    def commit_text_edits(self) -> None:
        for it in self.annotations():
            if hasattr(it, "is_editing") and it.is_editing():
                it.stop_editing()
        focus = self.scene.focusItem()
        if focus is not None:
            focus.clearFocus()

    def delete_selected(self) -> None:
        sel = [it for it in self.scene.selectedItems() if getattr(it, "is_annotation", False)]
        if sel:
            self.push(RemoveCommand(self.scene, sel))

    def _select_all(self) -> None:
        for it in self.annotations():
            it.setSelected(True)

    # ----------------------------------------------------------- crop
    def apply_crop(self) -> None:
        r = self.view.crop_rect
        img = self.scene.base_image
        if r is not None:
            rect = r.toAlignedRect()
            if rect.width() >= 2 and rect.height() >= 2 and rect != img.rect():
                self.push(CropCommand(self, img, _canvas(img, rect), QPointF(rect.topLeft()),
                                      QRect(QPoint(0, 0), rect.size())))
        self._leave_crop()

    def cancel_crop(self) -> None:
        self._leave_crop()

    def _leave_crop(self) -> None:
        self.select_tool(self._prev_tool if self._prev_tool != "crop" else "select")
        QTimer.singleShot(0, self.view.fit)

    # ----------------------------------------------------------- undo
    def do_undo(self) -> None:
        if self.mode == "image":
            self.commit_text_edits()
            self.undo.undo()

    def do_redo(self) -> None:
        if self.mode == "image":
            self.commit_text_edits()
            self.undo.redo()

    # ----------------------------------------------------------- output
    def render_image(self) -> QImage:
        self.commit_text_edits()
        selected = self.scene.selectedItems()
        self.scene.clearSelection()
        base = self.scene.base_image
        out = QImage(base.size(), QImage.Format_ARGB32)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        src = QRectF(base.rect())
        self.scene.render(p, src, src)
        p.end()
        for it in selected:
            it.setSelected(True)
        if not base.hasAlphaChannel():
            return out.convertToFormat(QImage.Format_RGB32)
        # keep the transparency of an enlarged canvas or a transparent PNG. Fully transparent
        # pixels are stored as transparent white: the PNG looks the same, but apps that paste
        # the clipboard's plain bitmap (it has no transparency) show white there, not black
        px = np.frombuffer(out.bits(), np.uint32).reshape(out.height(), out.bytesPerLine() // 4)
        px[(px >> 24) == 0] = 0x00FFFFFF
        return out

    def _copy_shortcut(self) -> None:
        focus = self.scene.focusItem()
        if self.mode == "image" and focus is not None and hasattr(focus, "textCursor") \
                and focus.textCursor().hasSelection():
            QApplication.clipboard().setText(focus.textCursor().selectedText())
            return
        self.copy_to_clipboard()

    def copy_to_clipboard(self) -> None:
        if self.mode == "video" and self.path is not None:
            copy_file_to_clipboard(self.path)
            self.statusBar().showMessage(f"File copied – paste it into a chat, mail or {FILE_APP}",
                                         3000)
        elif self.mode == "image":
            QApplication.clipboard().setImage(self.render_image())
            self.statusBar().showMessage("Copied to clipboard", 2000)

    def save(self) -> bool:
        if self.mode != "image":
            return False
        if self.path is None:
            return self.save_as()
        return self._write(self.path)

    def save_as(self) -> bool:
        if self.mode != "image":
            return False
        start = str(self.path or (self.settings.save_dir / "Snap.png"))
        name, _ = QFileDialog.getSaveFileName(self, "Save image as", start, "PNG image (*.png)")
        if not name:
            return False
        path = Path(name)
        if path.suffix.lower() != ".png":
            path = path.with_suffix(".png")
        return self._write(path)

    def _write(self, path: Path) -> bool:
        flat = self.render_image()
        try:
            digest = document.save(path, flat, self.to_doc())
        except OSError as err:
            QMessageBox.warning(self, "ClipShot", f"Could not save\n{path}\n\n{err}")
            return False
        if path == self.path and self._digest not in (None, digest):
            document.forget(self._digest)    # the old version of this file is gone
        self.path = path
        self._digest = digest
        self.undo.setClean()
        self._update_title()
        self._update_status()
        self.statusBar().showMessage(f"Saved {path.name}", 2500)
        self.saved.emit(path)
        self.tray.refresh()
        self.tray.select_path(path)
        return True

    def _save_if_dragged(self, paths: list[Path]) -> None:
        """The open capture, dragged out of the strip into another app: with its latest edits."""
        if self.mode == "image" and self.path is not None and not self.undo.isClean() \
                and any(_same_file(p, self.path) for p in paths):
            self.save()

    def ensure_saved(self) -> Path | None:
        if self.mode == "video":
            return self.path
        if self.path is None or not self.undo.isClean():
            if not self.save():
                return None
        return self.path

    def _update_title(self) -> None:
        if self.mode == "empty":
            self.setWindowTitle("ClipShot")
            return
        name = self.path.name if self.path else "Untitled"
        dirty = "" if self.mode != "image" or self.undo.isClean() else " •"
        self.setWindowTitle(f"{name}{dirty} – ClipShot")

    def _update_status(self) -> None:
        img = self.scene.base_image
        self.size_label.setText(f"{img.width()} × {img.height()} px")
        if self.mode == "empty":
            self.path_label.setText("")
        else:
            self.path_label.setText(str(self.path) if self.path else "Not saved yet")

    def closeEvent(self, e) -> None:
        if not self._settle():
            e.ignore()
            return
        self.video.unload()
        if self.view.wintab is not None:
            self.view.wintab.close()
            self.view.wintab = None
        super().closeEvent(e)
