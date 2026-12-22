"""The drawing canvas: tool handling, selection handles, zoom/pan and the crop overlay."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QImage, QPainter, QPainterPath, \
    QPainterPathStroker, QPen, QPixmap, QPointingDevice, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsView

from ..theme import IS_MAC
from .commands import AddCommand, EraseCommand, MoveCommand, StateCommand
from .items import BlurItem, EllipseItem, LineItem, RectItem, StepItem, StrokeItem, TextItem

ACCENT = QColor(0, 120, 212)
CHECKER_PX = 8                     # transparency checkerboard square, in screen pixels
HANDLE_PX = 9
BOX_TOOLS = {"rect": RectItem, "ellipse": EllipseItem, "blur": BlurItem}
# tools whose colour the Alt colour picker sets
COLOR_TOOLS = {"pen", "highlighter", "arrow", "line", "rect", "ellipse", "text", "step"}
BRUSH_TOOLS = {"pen", "highlighter", "eraser"}      # these show a cursor circle the size of the brush
SCRUB_DOUBLE_PX = 120              # scrubby zoom: dragging this far doubles or halves the zoom
# held with Space for it. On a Mac Qt calls ⌘ "Control", and ⌘Space is Spotlight's unless Space
# is pressed first, so ⌥ and ⌃ ("Meta" to Qt) work there too
SCRUB_KEYS = Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier if IS_MAC else Qt.ControlModifier
CROP_EDGES = [("l", "t"), ("t",), ("r", "t"), ("r",), ("r", "b"), ("b",), ("l", "b"), ("l",)]


@dataclass
class Marquee:
    """Select tool: a press that becomes a rectangle once the mouse moves."""
    start: QPointF                 # in the scene
    press: QPoint                  # in the view
    hit: object                    # what was under the mouse
    mode: str                      # "new", "add" (Shift) or "remove" (Ctrl)
    before: set                    # what was selected
    rect: QRectF | None = None     # None: hardly moved, so it's a click


def annotation_of(item):
    while item is not None and item.parentItem() is not None:
        item = item.parentItem()
    return item if getattr(item, "is_annotation", False) else None


def _picker_cursor() -> QCursor:
    """An eyedropper with its tip at the bottom left, dark with a light rim."""
    pm = QPixmap(24, 24)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    for color, extra in ((QColor(255, 255, 255, 230), 2.5), (QColor(20, 20, 20), 0)):
        p.setPen(QPen(color, 2.5 + extra, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(2.5, 21.5), QPointF(13, 11))           # glass tube
        p.setPen(QPen(color, 2 + extra, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(10.5, 8.5), QPointF(15.5, 13.5))        # collar
        p.setPen(QPen(color, extra) if extra else Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(17, 7), 4.2, 4.2)                    # rubber bulb
    p.end()
    return QCursor(pm, 2, 21)


class CanvasView(QGraphicsView):
    zoomChanged = Signal(float)

    def __init__(self, editor) -> None:
        super().__init__(editor.scene)
        self.editor = editor
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setMouseTracking(True)
        self.setAlignment(Qt.AlignCenter)
        self.update_background()
        self.tool = "pen"
        self._drawing = None
        self._handle = None          # (item, index, state_before)
        self._move_old: dict | None = None
        self._group_from: QPointF | None = None   # moving the selection by a spot between its items
        self._group_moved = False
        self._marquee: Marquee | None = None      # the selection rectangle being dragged
        self._erased: list = []
        self._cut: dict = {}         # pen strokes the eraser is on -> their cuts before
        self._erase_last = QPointF()
        self._pan: QPoint | None = None
        self._space = False
        self._scrub: tuple[QPoint, float, QPointF, Qt.MouseButton] | None = None   # where, zoom, button
        self.crop_rect: QRectF | None = None
        self._crop_drag = None       # ("new", origin) | ("move", offset) | ("edge", index)
        self._picker_cursor = _picker_cursor()
        self._picking = False        # Alt is held: clicks pick a colour
        self._brush = (None, None)   # (size key, cursor) of the brush circle
        self._tablet_stroke = False  # a pressure stroke driven by tablet events
        self._pen_erasing = False    # the stylus' eraser end is down
        self.wintab = None           # wintab.Reader: pen pressure with Windows Ink turned off
        self._wt_stroke = False      # a pressure stroke from mouse events plus Wintab pressure
        self._wt_erasing = False     # the pen's eraser end, seen through Wintab
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def update_background(self) -> None:
        dark = self.palette().window().color().lightness() < 128
        self.setBackgroundBrush(QColor("#1b1b1b" if dark else "#e8e8e8"))
        # checkerboard shown behind transparent parts of the image
        light, shade = (QColor("#3c3c3c"), QColor("#2c2c2c")) if dark \
            else (QColor("white"), QColor("#d4d4d4"))
        tile = QPixmap(2 * CHECKER_PX, 2 * CHECKER_PX)
        tile.fill(light)
        p = QPainter(tile)
        p.fillRect(0, 0, CHECKER_PX, CHECKER_PX, shade)
        p.fillRect(CHECKER_PX, CHECKER_PX, CHECKER_PX, CHECKER_PX, shade)
        p.end()
        self._checker_tile = tile
        self.viewport().update()

    def _checker(self) -> QBrush:
        """The checkerboard brush in scene units, so its squares keep their size when zooming."""
        brush = QBrush(self._checker_tile)
        s = 1 / self.transform().m11()
        brush.setTransform(QTransform.fromScale(s, s))
        return brush

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        base = getattr(self.editor.scene, "base_image", None)
        if base is not None and base.hasAlphaChannel():
            painter.fillRect(QRectF(base.rect()), self._checker())

    # ------------------------------------------------------------- zoom
    def dpr(self) -> float:
        return self.devicePixelRatioF() or 1.0

    def zoom(self) -> float:
        """Zoom where 1.0 means one image pixel per physical screen pixel."""
        return self.transform().m11() * self.dpr()

    def set_zoom(self, z: float) -> None:
        z = max(0.05, min(z, 32.0))
        s = z / self.dpr()
        self.setTransform(QTransform.fromScale(s, s))
        self.zoomChanged.emit(self.zoom())
        if self.tool in BRUSH_TOOLS:
            self._update_cursor(None)      # the brush circle follows the zoom

    def zoom_by(self, factor: float) -> None:
        self.set_zoom(self.zoom() * factor)

    def _scrub_to(self, pos: QPoint) -> None:
        """Up zooms in, down zooms out, and what was under the pen when it came down stays there."""
        start, zoom, anchor, _button = self._scrub
        self.set_zoom(zoom * 2 ** ((start.y() - pos.y()) / SCRUB_DOUBLE_PX))
        off = self.mapFromScene(anchor) - start
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + off.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + off.y())

    def fit(self) -> None:
        r = QRectF(self.editor.base_rect())
        if self.crop_rect is not None:
            # leave room around the image so the frame can be dragged outward
            r = r.adjusted(-r.width() * 0.2, -r.height() * 0.2, r.width() * 0.2,
                           r.height() * 0.2).united(self.crop_rect)
        vp = self.viewport().size()
        if r.isEmpty() or vp.width() < 10:
            return
        dpr = self.dpr()
        fit = min((vp.width() - 40) / r.width(), (vp.height() - 40) / r.height()) * dpr
        self.set_zoom(min(1.0, fit))
        self.centerOn(r.center())

    def wheelEvent(self, e) -> None:
        if e.modifiers() & Qt.ControlModifier:
            self.zoom_by(1.15 ** (e.angleDelta().y() / 120))
            return
        super().wheelEvent(e)

    # ------------------------------------------------------------- tools
    def set_tool(self, tool: str) -> None:
        self.editor.commit_text_edits()
        self._cancel_marquee()
        self._cancel_group_move()
        self.tool = tool
        if tool == "crop":
            self.scene().clearSelection()
            self.crop_rect = QRectF(self.editor.base_rect())
            self.scene().setSceneRect(self.crop_bounds())
            QTimer.singleShot(0, self.fit)
        else:
            if self.crop_rect is not None:
                self.scene().setSceneRect(QRectF(self.editor.base_rect()))
            self.crop_rect = None
        self._update_cursor(None)
        self.viewport().update()

    def _update_cursor(self, view_pos: QPoint | None) -> None:
        # (asked of the system: while a modifier's own key is handled, X11 reports the state before it)
        if self._scrub is not None or (self._space and QApplication.queryKeyboardModifiers() & SCRUB_KEYS):
            self.viewport().setCursor(Qt.SizeVerCursor)
            return
        if self._space or self._pan is not None:
            self.viewport().setCursor(Qt.ClosedHandCursor if self._pan else Qt.OpenHandCursor)
            return
        if self._picking and self.tool in COLOR_TOOLS:
            self.viewport().setCursor(self._picker_cursor)
            return
        if view_pos is not None:
            if self.tool == "crop":
                idx = self._crop_handle_at(view_pos)
                if idx is not None:
                    shapes = [Qt.SizeFDiagCursor, Qt.SizeVerCursor, Qt.SizeBDiagCursor,
                              Qt.SizeHorCursor]
                    self.viewport().setCursor(shapes[idx % 4])
                    return
                if self.crop_rect and self.crop_rect.contains(self.mapToScene(view_pos)):
                    self.viewport().setCursor(Qt.SizeAllCursor)
                    return
            if self._handle_at(view_pos):
                self.viewport().setCursor(Qt.SizeAllCursor)
                return
            hit = self._annotation_at(view_pos)
            if hit is not None and self.tool not in ("pen", "highlighter", "eraser", "crop"):
                self.viewport().setCursor(Qt.SizeAllCursor)
                return
            if self.tool == "select" and self._group_from is None and self._marquee is None \
                    and self._in_selection(self.mapToScene(view_pos)) \
                    and not QApplication.queryKeyboardModifiers() & (Qt.ShiftModifier | Qt.ControlModifier):
                self.viewport().setCursor(Qt.SizeAllCursor)
                return
        cursors = {"select": Qt.ArrowCursor, "text": Qt.IBeamCursor, "crop": Qt.CrossCursor}
        if self.tool in BRUSH_TOOLS:
            self.viewport().setCursor(self._brush_cursor())
        else:
            self.viewport().setCursor(cursors.get(self.tool, Qt.CrossCursor))

    def _brush_cursor(self) -> QCursor:
        """A circle as wide as the brush draws at the current zoom, like Photoshop."""
        _color, size = self.editor.tool_style(self.tool)
        dpr = self.dpr()
        d = size * self.transform().m11() * dpr          # brush diameter in device pixels
        key = (round(d * 2), dpr)
        if self._brush[0] == key:
            return self._brush[1]
        if d > 240:
            cursor = QCursor(Qt.CrossCursor)              # beyond what a cursor can show
        else:
            side = int(d) + 8
            side += side % 2 == 0                         # odd, so the centre is a pixel
            pm = QPixmap(side, side)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            c = QPointF(side / 2, side / 2)
            r = max(d / 2, 2.0)
            # dark and light rings so the circle shows on any background
            p.setPen(QPen(QColor(255, 255, 255, 220), 3 * dpr))
            p.drawEllipse(c, r, r)
            p.setPen(QPen(QColor(0, 0, 0, 220), 1.2 * dpr))
            p.drawEllipse(c, r, r)
            if r < 4:                                     # tiny brush: mark the centre too
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, 220))
                p.drawEllipse(c, 0.8 * dpr, 0.8 * dpr)
            p.end()
            pm.setDevicePixelRatio(dpr)
            cursor = QCursor(pm)                          # hot spot in the middle
        self._brush = (key, cursor)
        return cursor

    def refresh_cursor(self) -> None:
        self._update_cursor(None)

    # ------------------------------------------------------------- hit tests
    def _handle_px(self) -> float:
        return HANDLE_PX / self.transform().m11()

    def _handle_at(self, view_pos: QPoint):
        for it in self.scene().selectedItems():
            if not getattr(it, "is_annotation", False):
                continue
            for i, h in enumerate(it.handles()):
                vp = self.mapFromScene(it.mapToScene(h))
                if abs(vp.x() - view_pos.x()) <= HANDLE_PX and abs(vp.y() - view_pos.y()) <= HANDLE_PX:
                    return it, i
        return None

    def _annotation_at(self, view_pos: QPoint):
        for it in self.items(view_pos):
            top = annotation_of(it)
            if top is not None:
                return top
        return None

    # ------------------------------------------------------------- stylus
    def viewportEvent(self, e) -> bool:
        if e.type() in (QEvent.TabletPress, QEvent.TabletMove, QEvent.TabletRelease):
            if self._tablet(e):
                e.accept()
                return True
            e.ignore()           # Qt turns it into mouse events for the other tools
            return False
        return super().viewportEvent(e)

    def _tablet(self, e) -> bool:
        """Pen strokes with pressure and the stylus eraser, like Windows Ink.

        Everything else (other tools, the barrel button) falls through to the mouse handlers.
        """
        t = e.type()
        pos = e.position()
        vp = pos.toPoint()
        if t == QEvent.TabletPress:
            if e.button() != Qt.LeftButton or self._space or self._pan is not None \
                    or self.tool == "crop" or e.modifiers() & Qt.AltModifier:
                return False       # Alt + tap picks a colour, through the mouse handler
            if e.pointerType() == QPointingDevice.PointerType.Eraser:
                self._pen_erasing = True
                self._begin_erase(pos)
                return True
            if self.tool != "pen" or self._handle_at(vp):
                return False
            hit = self._annotation_at(vp)
            if hit is not None and getattr(hit, "is_editing", lambda: False)():
                return False
            if self._drawing is not None and not self._tablet_stroke:
                # a mouse copy of this tap arrived first and started a plain stroke; the
                # pressure stroke replaces it
                self.scene().removeItem(self._drawing)
                self._drawing = None
            self.editor.commit_text_edits()
            self.scene().clearSelection()
            color, size = self.editor.tool_style("pen")
            item = StrokeItem(color, size, pressure=True)
            item.pressure_range = self.editor.pen_pressure()
            item.set_outline(self.editor.tool_outline("pen"))
            item.set_smoothing(self.editor.tool_smoothing("pen"))
            item.set_live(True)
            item.setZValue(self.editor.next_z("pen"))
            self.scene().addItem(item)
            item.add_point(self._scene_pos(pos), e.pressure())
            self._drawing = item
            self._tablet_stroke = True
            return True
        if t == QEvent.TabletMove:
            if self._pen_erasing:
                self._erase(pos)
                return True
            if self._tablet_stroke and self._drawing is not None:
                self._drawing.add_point(self._scene_pos(pos), e.pressure())
                return True
            return False
        # release
        if self._pen_erasing:
            self._pen_erasing = False
            self._end_erase()
            return True
        if self._tablet_stroke:
            self._tablet_stroke = False
            if self._drawing is not None:
                self._finish_drawing()
            return True
        return False

    def _scene_pos(self, view_pos: QPointF) -> QPointF:
        """Sub-pixel mapping (mapToScene only takes integer points)."""
        inv, _ok = self.viewportTransform().inverted()
        return inv.map(QPointF(view_pos))

    # ------------------------------------------------------------- drop images
    @staticmethod
    def _dropped_image(mime) -> QImage | None:
        for url in mime.urls():
            if url.isLocalFile():
                img = QImage(url.toLocalFile())
                if not img.isNull():
                    return img
        if mime.hasImage():
            img = QImage(mime.imageData())
            if not img.isNull():
                return img
        return None

    def _accepts(self, mime) -> bool:
        if mime.hasImage():
            return True
        return any(u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in
                   (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp") for u in mime.urls())

    def dragEnterEvent(self, e) -> None:
        if self._accepts(e.mimeData()):
            e.setDropAction(Qt.CopyAction)
            e.accept()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        if self._accepts(e.mimeData()):
            e.setDropAction(Qt.CopyAction)
            e.accept()
        else:
            e.ignore()

    def dropEvent(self, e) -> None:
        img = self._dropped_image(e.mimeData())
        if img is None:
            e.ignore()
            return
        e.setDropAction(Qt.CopyAction)
        e.accept()
        self.editor.insert_image(img, self._scene_pos(e.position()))

    # ------------------------------------------------------------- mouse
    def _pen_busy(self) -> bool:
        """A pen stroke or pen eraser is running from tablet events; a mouse copy of the pen
        arriving meanwhile must not draw a second time."""
        return self._tablet_stroke or self._pen_erasing

    def mousePressEvent(self, e) -> None:
        if self._pen_busy():
            return
        pos = e.position().toPoint()
        sp = self.mapToScene(pos)
        # (on a Mac, Qt turns ⌃+click into a right click)
        if self._space and e.modifiers() & SCRUB_KEYS \
                and (e.button() == Qt.LeftButton or (IS_MAC and e.button() == Qt.RightButton)):
            self._scrub = (pos, self.zoom(), sp, e.button())
            self._update_cursor(pos)
            return
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton and self._space):
            self._pan = pos
            self._update_cursor(pos)
            return
        if e.button() != Qt.LeftButton:
            super().mousePressEvent(e)
            return
        if self.tool == "crop":
            self._crop_press(pos, sp)
            return
        if e.modifiers() & Qt.AltModifier and self.tool in COLOR_TOOLS:
            self.editor.pick_color(self._scene_pos(e.position()))
            return
        # With Windows Ink off the pen arrives as a mouse; Wintab tells whether it is the pen
        # touching the tablet, how hard, and whether it is the eraser end
        sample = None
        if self.wintab is not None:
            self.wintab.to_front()
            sample = self.wintab.pen_down()
        if sample is not None and sample.eraser:
            self._wt_erasing = True
            self._begin_erase(e.position())
            return
        remove = self.tool == "select" and bool(e.modifiers() & Qt.ControlModifier)
        h = None if remove else self._handle_at(pos)      # Ctrl+click on a handle deselects
        if h:
            self._handle = (h[0], h[1], h[0].get_state())
            return
        hit = self._annotation_at(pos)
        if hit is not None and getattr(hit, "is_editing", lambda: False)():
            super().mousePressEvent(e)
            return
        if hit is not None and hit.kind == "blur" and self.tool not in ("select", "blur"):
            hit = None      # blurred areas fill their whole rect; let other tools draw on top
        self.editor.commit_text_edits()
        scene = self.scene()
        tool = self.tool

        if tool == "select":
            add = bool(e.modifiers() & Qt.ShiftModifier)
            if hit is None and not (add or remove) and self._in_selection(sp):
                self._group_from, self._group_moved, self._group_press = sp, False, pos
                self._begin_move()
                return
            if hit is None or add or remove:
                before = set(scene.selectedItems())
                if not (add or remove):
                    scene.clearSelection()
                self._marquee = Marquee(sp, pos, hit, "remove" if remove else "add" if add else "new",
                                        before)
                return
        if tool == "select" or (hit is not None and tool not in ("pen", "highlighter", "eraser")):
            super().mousePressEvent(e)
            self._begin_move()
            return
        if tool in ("pen", "highlighter"):
            scene.clearSelection()
            color, size = self.editor.tool_style(tool)
            self._wt_stroke = tool == "pen" and sample is not None
            item = StrokeItem(color, size, highlighter=(tool == "highlighter"),
                              pressure=self._wt_stroke)
            item.pressure_range = self.editor.pen_pressure()
            item.set_outline(self.editor.tool_outline(tool))
            item.set_smoothing(self.editor.tool_smoothing(tool))
            item.set_live(True)
            item.setZValue(self.editor.next_z(tool))
            scene.addItem(item)
            if self._wt_stroke:
                item.add_point(self._scene_pos(e.position()), sample.pressure)
            else:
                item.add_point(sp)
            self._drawing = item
            return
        if tool == "eraser":
            self._begin_erase(e.position())
            return

        scene.clearSelection()
        color, size = self.editor.tool_style(tool)
        if tool == "text":
            item = TextItem(color, size)
            item.set_outline(self.editor.tool_outline(tool))
            item.setPos(sp - QPointF(4, size * 0.75))
            item.setZValue(self.editor.next_z(tool))
            scene.addItem(item)
            self.editor.register_new_text(item)
            item.start_editing()
            return
        if tool == "step":
            item = StepItem(color, size, self.editor.next_step_number())
            item.set_outline(self.editor.tool_outline(tool))
            item.setPos(sp)
            item.setZValue(self.editor.next_z(tool))
            scene.addItem(item)
            self.editor.push(AddCommand(scene, [item], "Add step"))
            return
        if tool in ("arrow", "line"):
            item = LineItem(color, size, sp, arrow=(tool == "arrow"))
        else:
            item = BOX_TOOLS[tool](color, size, sp)
        item.set_outline(self.editor.tool_outline(tool))
        if tool != "blur":
            item.setZValue(self.editor.next_z(tool))
        scene.addItem(item)
        self._drawing = item

    def mouseMoveEvent(self, e) -> None:
        if self._pen_busy():
            return
        # read Wintab on every move, even hovering: its small queue must not fill up
        sample = self.wintab.poll() if self.wintab is not None else None
        pos = e.position().toPoint()
        sp = self.mapToScene(pos)
        shift = bool(e.modifiers() & Qt.ShiftModifier)
        if self._wt_erasing:
            self._erase(e.position())
            return
        if self._scrub is not None:
            self._scrub_to(pos)
            return
        if self._pan is not None:
            d = pos - self._pan
            self._pan = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - d.y())
            return
        if self._crop_drag is not None:
            self._crop_move(sp, shift)
            return
        if self._handle is not None:
            item, idx, _ = self._handle
            item.move_handle(idx, item.mapFromScene(sp), shift)
            self.viewport().update()
            return
        if self._marquee is not None:
            self._drag_marquee(pos, sp)
            return
        if self._group_from is not None:
            if (pos - self._group_press).manhattanLength() >= QApplication.startDragDistance():
                self._group_moved = True
            if self._group_moved:
                for it, old in self._move_old.items():
                    it.setPos(old + sp - self._group_from)
            return
        if self._drawing is not None:
            if self._wt_stroke:
                self._drawing.add_point(self._scene_pos(e.position()),
                                        sample.pressure if sample is not None else None)
            elif isinstance(self._drawing, StrokeItem):
                self._drawing.add_point(sp)
            else:
                self._drawing.set_end(self._drawing.mapFromScene(sp), shift)
            return
        if self.tool == "eraser" and e.buttons() & Qt.LeftButton:
            self._erase(e.position())
            return
        super().mouseMoveEvent(e)
        if not e.buttons():
            # the Alt release can go to another window (Alt+Tab): trust the modifiers
            self._picking = bool(e.modifiers() & Qt.AltModifier)
            self._update_cursor(pos)

    def mouseReleaseEvent(self, e) -> None:
        if self._pen_busy():
            return
        pos = e.position().toPoint()
        if self._scrub is not None and e.button() == self._scrub[3]:
            self._scrub = None
            self._update_cursor(pos)
            return
        if self._pan is not None and e.button() in (Qt.MiddleButton, Qt.LeftButton):
            self._pan = None
            self._update_cursor(pos)
            return
        if e.button() != Qt.LeftButton:
            super().mouseReleaseEvent(e)
            return
        if self._wt_erasing:
            self._wt_erasing = False
            self._end_erase()
            return
        if self._crop_drag is not None:
            self._crop_drag = None
            self.viewport().update()
            return
        if self._handle is not None:
            item, _, before = self._handle
            self._handle = None
            after = item.get_state()
            if after != before:
                self.editor.push(StateCommand([item], [before], [after], "Resize"))
            return
        if self._marquee is not None:
            m, self._marquee = self._marquee, None
            if m.rect is None and m.hit is not None:
                m.hit.setSelected(m.mode == "add")
            self.viewport().update()
            self._update_cursor(pos)
            return
        if self._group_from is not None:
            self._group_from = None
            if self._group_moved:
                self._end_move()
            else:                           # a click between the items: nothing there
                self._move_old = None
                self.scene().clearSelection()
            self._update_cursor(pos)
            return
        if self._drawing is not None:
            self._finish_drawing()
            return
        if self.tool == "eraser":
            self._end_erase()
            return
        super().mouseReleaseEvent(e)
        self._end_move()

    def mouseDoubleClickEvent(self, e) -> None:
        pos = e.position().toPoint()
        if self.tool == "crop":
            if self.crop_rect and self.crop_rect.contains(self.mapToScene(pos)):
                self.editor.apply_crop()
            return
        hit = self._annotation_at(pos)
        if hit is not None and hasattr(hit, "start_editing"):
            if not hit.is_editing():
                self.editor.commit_text_edits()
                hit.start_editing()
            else:
                super().mouseDoubleClickEvent(e)
            return
        super().mouseDoubleClickEvent(e)

    def _finish_drawing(self) -> None:
        item, self._drawing = self._drawing, None
        self._wt_stroke = False
        scene = self.scene()
        if isinstance(item, StrokeItem):
            item.finish()                  # the smoothed line catches up to the pen
            self.editor.push(AddCommand(scene, [item], "Draw"))
            item.set_live(False)           # drawn directly until now; a cached picture from here
            return
        if isinstance(item, LineItem):
            tiny = (item.p2 - item.p1).manhattanLength() < 4
        else:
            tiny = item.rect.width() < 4 or item.rect.height() < 4
        if tiny:
            scene.removeItem(item)
            return
        self.editor.push(AddCommand(scene, [item], "Add shape"))
        item.setSelected(True)

    def _begin_erase(self, pos: QPointF) -> None:
        self.editor.commit_text_edits()
        self.scene().clearSelection()
        self._erased, self._cut = [], {}
        self._erase_last = self._scene_pos(pos)
        self._erase(pos)

    def _erase(self, pos: QPointF) -> None:
        """The eraser moved here (in the view). It rubs out the parts of pen and highlighter
        strokes it goes over; other annotations go as a whole."""
        last, here = self._erase_last, self._scene_pos(pos)
        self._erase_last = here
        size = self.editor.tool_style("eraser")[1]
        swept = QPainterPath(self.viewportTransform().map(last))
        swept.lineTo(self.viewportTransform().map(here) + QPointF(0.01, 0.01))
        pen = QPainterPathStroker()
        pen.setWidth(max(2.0, size * self.zoom()))
        pen.setCapStyle(Qt.RoundCap)
        for it in self.items(pen.createStroke(swept)):
            top = annotation_of(it)
            if top is not None and top.scene() is not None \
                    and not isinstance(top, StrokeItem):
                self.scene().removeItem(top)
                self._erased.append(top)
        for it in self.editor.annotations():
            if not isinstance(it, StrokeItem):
                continue
            a, b = it.mapFromScene(last), it.mapFromScene(here)
            if it.near(a, b, size / 2):
                self._cut.setdefault(it, [(s, list(pts)) for s, pts in it.cuts])
                it.erase(a, b, size)

    def _end_erase(self) -> None:
        cut, old, new = [], [], []
        for it, before in self._cut.items():
            changed, after = it.settle_cuts(before), it.cuts
            if changed:
                cut.append(it)
                old.append(before)
                new.append(after)
                continue
            it.set_cuts(before)
            if changed is None:              # all gone: undo brings back what there was
                self._erased.append(it)
        if self._erased or cut:
            self.editor.push(EraseCommand(self.scene(), self._erased, cut, old, new))
        self._erased, self._cut = [], {}

    def _drag_marquee(self, pos: QPoint, sp: QPointF) -> None:
        """Select what the rectangle touches, while it's being dragged. Shift adds that to what
        was selected before, Ctrl takes it away."""
        m = self._marquee
        if m.rect is None and (pos - m.press).manhattanLength() < QApplication.startDragDistance():
            return
        m.rect = QRectF(m.start, sp).normalized()
        area = QPainterPath()
        area.addRect(m.rect)
        inside = {annotation_of(it) for it in self.items(self.viewportTransform().map(area))} - {None}
        chosen = {"new": inside, "add": m.before | inside, "remove": m.before - inside}[m.mode]
        for it in self.editor.annotations():
            if it.isSelected() != (it in chosen):
                it.setSelected(it in chosen)
        self.viewport().update()

    def _cancel_marquee(self) -> None:
        m, self._marquee = self._marquee, None
        if m is not None:
            for it in self.editor.annotations():
                it.setSelected(it in m.before)
            self.viewport().update()

    def _selection_rect(self) -> QRectF:
        """The frame around everything that's selected, in the scene."""
        r = QRectF()
        for it in self.scene().selectedItems():
            if getattr(it, "is_annotation", False):
                r |= it.sceneBoundingRect()
        return r

    def _in_selection(self, sp: QPointF) -> bool:
        return self._selection_rect().contains(sp)

    def _cancel_group_move(self) -> None:
        if self._group_from is not None:
            self._group_from = None
            for it, old in (self._move_old or {}).items():
                it.setPos(old)
            self._move_old = None

    def _begin_move(self) -> None:
        sel = [it for it in self.scene().selectedItems() if getattr(it, "is_annotation", False)]
        self._move_old = {it: QPointF(it.pos()) for it in sel}

    def _end_move(self) -> None:
        old, self._move_old = self._move_old, None
        if not old:
            return
        moved = [it for it, p in old.items() if it.pos() != p]
        if moved:
            self.editor.push(MoveCommand(moved, [old[it] for it in moved],
                                         [QPointF(it.pos()) for it in moved]))

    # ------------------------------------------------------------- keys
    def typing(self) -> bool:
        """The keys go into a text on the canvas."""
        focus = self.scene().focusItem()
        return focus is not None and focus.hasFocus() and \
            bool(getattr(focus, "textInteractionFlags", lambda: Qt.NoTextInteraction)()
                 & Qt.TextEditorInteraction)

    def keyPressEvent(self, e) -> None:
        """The keys with a fixed job. Those that Settings can change are the editor window's."""
        if self.typing():
            super().keyPressEvent(e)
            return
        key = e.key()
        mods = e.modifiers()
        if key == Qt.Key_Space and not e.isAutoRepeat():
            self._space = True
            self._update_cursor(None)
            return
        if key in (Qt.Key_Control, Qt.Key_Meta) and self._space:
            self._update_cursor(None)
            return
        if key == Qt.Key_Alt:
            self._picking = True         # hold Alt for the colour picker, like Photoshop
            self._update_cursor(None)
            return
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            self.editor.delete_selected()
            return
        if key == Qt.Key_Escape:
            if self._marquee is not None:
                self._cancel_marquee()
            elif self._group_from is not None:
                self._cancel_group_move()
            elif self.tool == "crop":
                self.editor.cancel_crop()
            else:
                self.scene().clearSelection()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter) and self.tool == "crop":
            self.editor.apply_crop()
            return
        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            self._nudge(key, 10 if mods & Qt.ShiftModifier else 1)
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = False
            self._update_cursor(None)
            return
        if e.key() in (Qt.Key_Control, Qt.Key_Meta) and self._space:
            self._update_cursor(None)
            return
        if e.key() == Qt.Key_Alt:
            self._picking = False
            self._update_cursor(None)
            e.accept()                   # no menu mode on Alt release
            return
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e) -> None:
        # keys released in another window never reach us
        if self._space or self._picking or self._scrub is not None:
            self._space = self._picking = False
            self._scrub = None
            self._update_cursor(None)
        super().focusOutEvent(e)

    def _nudge(self, key, step: int) -> None:
        dx = {Qt.Key_Left: -step, Qt.Key_Right: step}.get(key, 0)
        dy = {Qt.Key_Up: -step, Qt.Key_Down: step}.get(key, 0)
        sel = [it for it in self.scene().selectedItems() if getattr(it, "is_annotation", False)]
        if sel:
            old = [QPointF(it.pos()) for it in sel]
            self.editor.push(MoveCommand(sel, old, [p + QPointF(dx, dy) for p in old]))

    # ------------------------------------------------------------- crop
    def crop_bounds(self) -> QRectF:
        """How far the crop frame may reach: the image plus its own size on every side."""
        r = QRectF(self.editor.base_rect())
        return r.adjusted(-r.width(), -r.height(), r.width(), r.height())

    def _crop_handles(self) -> list[QPointF]:
        r = self.crop_rect
        c = r.center()
        return [r.topLeft(), QPointF(c.x(), r.top()), r.topRight(), QPointF(r.right(), c.y()),
                r.bottomRight(), QPointF(c.x(), r.bottom()), r.bottomLeft(),
                QPointF(r.left(), c.y())]

    def _crop_handle_at(self, view_pos: QPoint):
        if self.crop_rect is None:
            return None
        for i, h in enumerate(self._crop_handles()):
            vp = self.mapFromScene(h)
            if abs(vp.x() - view_pos.x()) <= 12 and abs(vp.y() - view_pos.y()) <= 12:
                return i
        return None

    def _crop_press(self, view_pos: QPoint, sp: QPointF) -> None:
        idx = self._crop_handle_at(view_pos)
        if idx is not None:
            self._crop_drag = ("edge", idx)
        elif self.crop_rect is not None and self.crop_rect.contains(sp):
            self._crop_drag = ("move", sp - self.crop_rect.topLeft())
        else:
            self._crop_drag = ("new", sp)
            self.crop_rect = QRectF(sp, sp)
        self.viewport().update()

    def _crop_move(self, sp: QPointF, shift: bool) -> None:
        bounds = self.crop_bounds()
        sp = QPointF(min(max(sp.x(), bounds.left()), bounds.right()),
                     min(max(sp.y(), bounds.top()), bounds.bottom()))
        mode, data = self._crop_drag
        r = QRectF(self.crop_rect)
        if mode == "new":
            r = QRectF(data, sp).normalized()
        elif mode == "move":
            r.moveTopLeft(sp - data)
            r.moveLeft(min(max(r.left(), bounds.left()), bounds.right() - r.width()))
            r.moveTop(min(max(r.top(), bounds.top()), bounds.bottom() - r.height()))
        else:
            edges = CROP_EDGES[data]
            if "l" in edges:
                r.setLeft(min(sp.x(), r.right() - 4))
            if "r" in edges:
                r.setRight(max(sp.x(), r.left() + 4))
            if "t" in edges:
                r.setTop(min(sp.y(), r.bottom() - 4))
            if "b" in edges:
                r.setBottom(max(sp.y(), r.top() + 4))
        self.crop_rect = QRectF(round(r.left()), round(r.top()), round(r.width()), round(r.height()))
        self.viewport().update()

    # ------------------------------------------------------------- overlay painting
    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        scale = self.transform().m11()
        painter.setRenderHint(QPainter.Antialiasing)
        if self.crop_rect is not None:
            image = QPainterPath()
            image.addRect(QRectF(self.editor.base_rect()))
            frame = QPainterPath()
            frame.addRect(self.crop_rect)
            painter.fillPath(frame.subtracted(image), self._checker())  # transparent area added
            painter.fillPath(image.subtracted(frame), QColor(0, 0, 0, 140))   # area cut away
            painter.setBrush(Qt.NoBrush)
            r = self.crop_rect
            painter.setPen(QPen(QColor(128, 128, 128, 120), 1 / scale))
            for k in (1, 2):
                x = r.left() + r.width() * k / 3
                y = r.top() + r.height() * k / 3
                painter.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                painter.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            # corner brackets and bars in the middle of each edge; a dark outline keeps them
            # visible over the checkerboard of an enlarged canvas
            L = min(22 / scale, r.width() / 3, r.height() / 3)
            for color, frame_w, bar_w in ((QColor(0, 0, 0, 150), 3.5, 6.5),
                                          (QColor("white"), 1.5, 4)):
                painter.setPen(QPen(color, frame_w / scale))
                painter.drawRect(r)
                painter.setPen(QPen(color, bar_w / scale, Qt.SolidLine, Qt.SquareCap))
                for i, h in enumerate(self._crop_handles()):
                    if i % 2 == 0:
                        sx = 1 if i in (0, 6) else -1
                        sy = 1 if i in (0, 2) else -1
                        painter.drawLine(h, h + QPointF(sx * L, 0))
                        painter.drawLine(h, h + QPointF(0, sy * L))
                    elif i in (1, 5):
                        painter.drawLine(h - QPointF(L / 2, 0), h + QPointF(L / 2, 0))
                    else:
                        painter.drawLine(h - QPointF(0, L / 2), h + QPointF(0, L / 2))
            return

        if self._marquee is not None and self._marquee.rect is not None:
            fill = QColor(ACCENT)
            fill.setAlpha(40)
            painter.setPen(QPen(ACCENT, 0))
            painter.setBrush(fill)
            painter.drawRect(self._marquee.rect)

        elif self.tool == "select" and len(self.scene().selectedItems()) > 1:
            # one frame around everything selected: inside it, dragging moves it all
            painter.setPen(QPen(ACCENT, 0, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self._selection_rect())

        s = HANDLE_PX / scale
        for it in self.scene().selectedItems():
            if not getattr(it, "is_annotation", False):
                continue
            handles = it.handles()
            if not handles:
                continue
            for h in handles:
                c = it.mapToScene(h)
                painter.setPen(QPen(ACCENT, 1.5 / scale))
                painter.setBrush(QColor("white"))
                painter.drawEllipse(c, s / 1.6, s / 1.6)
