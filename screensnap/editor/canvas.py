"""The drawing canvas: tool handling, selection handles, zoom/pan and the crop overlay."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QImage, QPainter, QPainterPath, QPen, \
    QPixmap, QPointingDevice, QTransform
from PySide6.QtWidgets import QGraphicsView

from .commands import AddCommand, MoveCommand, RemoveCommand, StateCommand
from .items import (BlurItem, CalloutItem, EllipseItem, LineItem, RectItem, StepItem,
                    StrokeItem, TextItem)

ACCENT = QColor(0, 120, 212)
EXPAND_FILL = QColor("white")      # new canvas area when the crop frame is dragged outward
HANDLE_PX = 9
BOX_TOOLS = {"rect": RectItem, "ellipse": EllipseItem, "blur": BlurItem, "callout": CalloutItem}
TOOL_KEYS = {Qt.Key_V: "select", Qt.Key_P: "pen", Qt.Key_H: "highlighter", Qt.Key_E: "eraser",
             Qt.Key_A: "arrow", Qt.Key_L: "line", Qt.Key_R: "rect", Qt.Key_O: "ellipse",
             Qt.Key_T: "text", Qt.Key_K: "callout", Qt.Key_N: "step", Qt.Key_B: "blur",
             Qt.Key_C: "crop"}
CROP_EDGES = [("l", "t"), ("t",), ("r", "t"), ("r",), ("r", "b"), ("b",), ("l", "b"), ("l",)]


def annotation_of(item):
    while item is not None and item.parentItem() is not None:
        item = item.parentItem()
    return item if getattr(item, "is_annotation", False) else None


def _eraser_cursor() -> QCursor:
    pm = QPixmap(22, 22)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(0, 0, 0, 200), 1.5))
    p.setBrush(QColor(255, 255, 255, 170))
    p.drawEllipse(QRectF(2, 2, 18, 18))
    p.end()
    return QCursor(pm, 11, 11)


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
        self._erased: list = []
        self._erase_last: QPoint | None = None
        self._pan: QPoint | None = None
        self._space = False
        self.crop_rect: QRectF | None = None
        self._crop_drag = None       # ("new", origin) | ("move", offset) | ("edge", index)
        self._eraser_cursor = _eraser_cursor()
        self._tablet_stroke = False  # a pressure stroke driven by tablet events
        self._pen_erasing = False    # the stylus' eraser end is down
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def update_background(self) -> None:
        dark = self.palette().window().color().lightness() < 128
        self.setBackgroundBrush(QColor("#1b1b1b" if dark else "#e8e8e8"))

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

    def zoom_by(self, factor: float) -> None:
        self.set_zoom(self.zoom() * factor)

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
        if self._space or self._pan is not None:
            self.viewport().setCursor(Qt.ClosedHandCursor if self._pan else Qt.OpenHandCursor)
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
        cursors = {"select": Qt.ArrowCursor, "text": Qt.IBeamCursor, "crop": Qt.CrossCursor}
        if self.tool == "eraser":
            self.viewport().setCursor(self._eraser_cursor)
        else:
            self.viewport().setCursor(cursors.get(self.tool, Qt.CrossCursor))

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
                    or self.tool == "crop":
                return False
            if e.pointerType() == QPointingDevice.PointerType.Eraser:
                self.editor.commit_text_edits()
                self._pen_erasing = True
                self._erased = []
                self._erase_last = None
                self._erase(vp)
                return True
            if self.tool != "pen" or self._handle_at(vp):
                return False
            hit = self._annotation_at(vp)
            if hit is not None and getattr(hit, "is_editing", lambda: False)():
                return False
            self.editor.commit_text_edits()
            self.scene().clearSelection()
            color, size = self.editor.tool_style("pen")
            item = StrokeItem(color, size, pressure=True)
            item.setZValue(self.editor.next_z("pen"))
            self.scene().addItem(item)
            item.add_point(self._scene_pos(pos), e.pressure())
            self._drawing = item
            self._tablet_stroke = True
            return True
        if t == QEvent.TabletMove:
            if self._pen_erasing:
                self._erase(vp)
                return True
            if self._tablet_stroke and self._drawing is not None:
                self._drawing.add_point(self._scene_pos(pos), e.pressure())
                return True
            return False
        # release
        if self._pen_erasing:
            self._pen_erasing = False
            if self._erased:
                self.editor.push(RemoveCommand(self.scene(), self._erased, "Erase"))
            self._erased = []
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
    def mousePressEvent(self, e) -> None:
        pos = e.position().toPoint()
        sp = self.mapToScene(pos)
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
        h = self._handle_at(pos)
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

        if tool == "select" or (hit is not None and tool not in ("pen", "highlighter", "eraser")):
            super().mousePressEvent(e)
            self._begin_move()
            return
        if tool in ("pen", "highlighter"):
            scene.clearSelection()
            color, size = self.editor.tool_style(tool)
            item = StrokeItem(color, size, highlighter=(tool == "highlighter"))
            item.setZValue(self.editor.next_z(tool))
            scene.addItem(item)
            item.add_point(sp)
            self._drawing = item
            return
        if tool == "eraser":
            self._erased = []
            self._erase_last = None
            self._erase(pos)
            return

        scene.clearSelection()
        color, size = self.editor.tool_style(tool)
        if tool == "text":
            item = TextItem(color, size)
            item.setPos(sp - QPointF(4, size * 0.75))
            item.setZValue(self.editor.next_z(tool))
            scene.addItem(item)
            self.editor.register_new_text(item)
            item.start_editing()
            return
        if tool == "step":
            item = StepItem(color, size, self.editor.next_step_number())
            item.setPos(sp)
            item.setZValue(self.editor.next_z(tool))
            scene.addItem(item)
            self.editor.push(AddCommand(scene, [item], "Add step"))
            return
        if tool in ("arrow", "line"):
            item = LineItem(color, size, sp, arrow=(tool == "arrow"))
        else:
            item = BOX_TOOLS[tool](color, size, sp)
        if tool != "blur":
            item.setZValue(self.editor.next_z(tool))
        scene.addItem(item)
        self._drawing = item

    def mouseMoveEvent(self, e) -> None:
        pos = e.position().toPoint()
        sp = self.mapToScene(pos)
        shift = bool(e.modifiers() & Qt.ShiftModifier)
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
        if self._drawing is not None:
            if isinstance(self._drawing, StrokeItem):
                self._drawing.add_point(sp)
            else:
                self._drawing.set_end(self._drawing.mapFromScene(sp), shift)
            return
        if self.tool == "eraser" and e.buttons() & Qt.LeftButton:
            self._erase(pos)
            return
        super().mouseMoveEvent(e)
        if not e.buttons():
            self._update_cursor(pos)

    def mouseReleaseEvent(self, e) -> None:
        pos = e.position().toPoint()
        if self._pan is not None and e.button() in (Qt.MiddleButton, Qt.LeftButton):
            self._pan = None
            self._update_cursor(pos)
            return
        if e.button() != Qt.LeftButton:
            super().mouseReleaseEvent(e)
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
        if self._drawing is not None:
            self._finish_drawing()
            return
        if self.tool == "eraser":
            if self._erased:
                self.editor.push(RemoveCommand(self.scene(), self._erased, "Erase"))
            self._erased = []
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
        scene = self.scene()
        if isinstance(item, StrokeItem):
            self.editor.push(AddCommand(scene, [item], "Draw"))
            return
        if isinstance(item, LineItem):
            tiny = (item.p2 - item.p1).manhattanLength() < 4
        else:
            tiny = item.rect.width() < 4 or item.rect.height() < 4
        if tiny and isinstance(item, CalloutItem):
            item.set_end(item.rect.topLeft() + QPointF(220, 80))
            tiny = False
        if tiny:
            scene.removeItem(item)
            return
        self.editor.push(AddCommand(scene, [item], "Add shape"))
        item.setSelected(True)
        if isinstance(item, CalloutItem):
            self.editor.register_new_text(item, already_added=True)
            item.start_editing()

    def _erase(self, view_pos: QPoint) -> None:
        # sweep along the segment since the last event so fast swipes don't skip strokes
        last = self._erase_last if self._erased is not None and self._erase_last else view_pos
        self._erase_last = view_pos
        dist = max(abs(view_pos.x() - last.x()), abs(view_pos.y() - last.y()))
        steps = max(1, dist // 5)
        r = 9
        for s in range(steps + 1):
            x = last.x() + (view_pos.x() - last.x()) * s // steps
            y = last.y() + (view_pos.y() - last.y()) * s // steps
            for it in self.items(QRect(x - r, y - r, 2 * r, 2 * r)):
                top = annotation_of(it)
                if top is not None and top.scene() is not None:
                    self.scene().removeItem(top)
                    self._erased.append(top)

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
    def keyPressEvent(self, e) -> None:
        focus = self.scene().focusItem()
        if focus is not None and focus.hasFocus() and \
                bool(getattr(focus, "textInteractionFlags", lambda: 0)() & Qt.TextEditorInteraction):
            super().keyPressEvent(e)
            return
        key = e.key()
        mods = e.modifiers()
        if key == Qt.Key_Space and not e.isAutoRepeat():
            self._space = True
            self._update_cursor(None)
            return
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            self.editor.delete_selected()
            return
        if key == Qt.Key_Escape:
            if self.tool == "crop":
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
        if not mods & (Qt.ControlModifier | Qt.AltModifier) and key in TOOL_KEYS:
            self.editor.select_tool(TOOL_KEYS[key])
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = False
            self._update_cursor(None)
            return
        super().keyReleaseEvent(e)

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
            painter.fillPath(frame.subtracted(image), EXPAND_FILL)     # area being added
            painter.fillPath(image.subtracted(frame), QColor(0, 0, 0, 140))   # area cut away
            painter.setBrush(Qt.NoBrush)
            r = self.crop_rect
            painter.setPen(QPen(QColor(128, 128, 128, 120), 1 / scale))
            for k in (1, 2):
                x = r.left() + r.width() * k / 3
                y = r.top() + r.height() * k / 3
                painter.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                painter.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            # Snipping-tool style corner brackets and edge bars; a dark outline keeps them
            # visible over the white of an enlarged canvas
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
