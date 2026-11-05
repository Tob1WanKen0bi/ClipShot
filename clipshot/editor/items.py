"""Annotation items for the editor canvas. One scene unit = one image pixel.

Every annotation implements the same small protocol so the canvas, undo stack
and style popup can treat them uniformly:
    kind, get_state(), set_state(), handles(), move_handle(), set_style(), set_outline(),
    paint_rect()
"""
from __future__ import annotations

import math

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QPainter, QPainterPath,
                           QPainterPathStroker, QPen, QPolygonF, QTextCharFormat, QTextCursor,
                           QTextOption, QTransform)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsTextItem

from ..theme import UI_FONT

FONT_FAMILY = UI_FONT
HIGHLIGHTER_ALPHA = 110
# kinds that can get a second colour around them, so they stand out on any background
OUTLINE_KINDS = {"pen", "arrow", "line", "rect", "ellipse", "text", "callout", "step"}


def contrast_text(color: QColor) -> QColor:
    lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    return QColor("#111111") if lum > 160 else QColor("white")


def _pt(p: QPointF) -> list[float]:
    return [p.x(), p.y()]


def _rect(r: QRectF) -> list[float]:
    return [r.x(), r.y(), r.width(), r.height()]


class Annotation:
    kind = ""
    is_annotation = True

    def _init_annotation(self, color: QColor, size: int) -> None:
        self.color = QColor(color)
        self.size = size
        self.outline: QColor | None = None
        self.setFlags(QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsMovable)

    # protocol defaults
    def handles(self) -> list[QPointF]:
        return []

    def move_handle(self, index: int, pos: QPointF, constrain: bool = False) -> None:
        pass

    def set_style(self, color: QColor, size: int) -> None:
        self.prepareGeometryChange()
        self.color = QColor(color)
        self.size = size
        self.update()

    def set_outline(self, color: QColor | None) -> None:
        self.prepareGeometryChange()
        self.outline = QColor(color) if color is not None and self.kind in OUTLINE_KINDS else None
        self.update()

    def outline_width(self) -> float:
        """How far the outline reaches past the stroke, on each side."""
        return max(2.0, self.size * 0.35) if self.outline is not None else 0.0

    def paint_rect(self) -> QRectF:
        """What the item draws, in scene coordinates. The canvas grows to fit it."""
        return self.mapRectToScene(self.boundingRect())

    def base_state(self) -> dict:
        return {"pos": _pt(self.pos()), "color": self.color.name(QColor.HexArgb),
                "size": self.size, "z": self.zValue(),
                "outline": self.outline.name(QColor.HexArgb) if self.outline is not None else None}

    def apply_base_state(self, st: dict) -> None:
        self.setPos(QPointF(*st["pos"]))
        self.setZValue(st["z"])
        Annotation.set_outline(self, QColor(st["outline"]) if st.get("outline") else None)
        Annotation.set_style(self, QColor(st["color"]), st["size"])


# --------------------------------------------------------------------- strokes
def _poly_area(pts: list[QPointF]) -> float:
    return sum(a.x() * b.y() - b.x() * a.y() for a, b in zip(pts, pts[1:] + pts[:1]))


_ELLIPSE_SIGN = 0.0


def _ellipse_sign() -> float:
    """Winding direction of QPainterPath.addEllipse, so stamped quads can match it."""
    global _ELLIPSE_SIGN
    if not _ELLIPSE_SIGN:
        p = QPainterPath()
        p.addEllipse(QPointF(0, 0), 10, 10)
        poly = p.toFillPolygon()
        _ELLIPSE_SIGN = math.copysign(1.0, _poly_area([poly.at(i) for i in range(poly.size())]))
    return _ELLIPSE_SIGN


def _stamp(path: QPainterPath, samples: list[tuple[QPointF, float]]) -> None:
    """Add a variable-width ink segment: a disc per sample plus a quad between neighbours.

    All sub-paths share one winding direction, so the non-zero fill rule unions them
    without holes where they overlap.
    """
    sign = _ellipse_sign()
    prev = None
    for p, w in samples:
        r = max(0.35, w / 2)
        path.addEllipse(p, r, r)
        if prev is not None:
            q, rq = prev
            dx, dy = p.x() - q.x(), p.y() - q.y()
            length = math.hypot(dx, dy)
            if length > 1e-6:
                nx, ny = -dy / length, dx / length
                poly = [QPointF(q.x() + nx * rq, q.y() + ny * rq),
                        QPointF(p.x() + nx * r, p.y() + ny * r),
                        QPointF(p.x() - nx * r, p.y() - ny * r),
                        QPointF(q.x() - nx * rq, q.y() - ny * rq)]
                if _poly_area(poly) * sign < 0:
                    poly.reverse()
                path.addPolygon(QPolygonF(poly))
                path.closeSubpath()
        prev = (p, r)


MERGE_STEP = 6                              # segments merged at once: merging slows down
                                            # much faster than the ink grows
_MERGE_UP = QTransform.fromScale(8, 8)      # merged that finely, it stays smooth at 32x zoom
_MERGE_DOWN = QTransform.fromScale(1 / 8, 1 / 8)


def _merged(ink: QPainterPath) -> QPainterPath:
    """The same ink as a few outlines, without the overlaps."""
    return _MERGE_DOWN.map(_MERGE_UP.map(ink).simplified())


class StrokeItem(QGraphicsPathItem, Annotation):
    """Freehand ink. Points are smoothed with quadratic curves through midpoints.

    Pen strokes drawn with a stylus also record pressure and are filled as a
    variable-width outline, like Windows Ink. Mouse strokes keep a constant width.

    Ink is many small overlapping shapes, slow to fill, and slower the further the view is
    zoomed in. So a finished stroke merges them into a few outlines, and also keeps a picture
    of itself for the canvas, lined up with the screen's pixels, which it only redraws when it
    or the zoom changes. The stroke being drawn ("live") and exports fill the shapes directly,
    so saved images come out exactly as before.
    """
    CACHE_MAX_PIXELS = 2048 * 2048     # bigger (far zoomed in): draw directly, save memory

    def __init__(self, color: QColor, size: int, highlighter: bool = False,
                 pressure: bool = False) -> None:
        super().__init__()
        self.kind = "highlighter" if highlighter else "pen"
        self.highlighter = highlighter
        self.points: list[QPointF] = []
        self.pressures: list[float] | None = [] if pressure and not highlighter else None
        self._ink = QPainterPath()     # finished segments of a pressure stroke
        self._ink_wide = QPainterPath()   # the same, widened for the outline
        self._outline_path: QPainterPath | None = None
        self._done = 0                 # how many smoothed segments are in _ink
        self.live = False              # being drawn right now
        self._version = 0              # bumped on every change to how the stroke looks
        self._cache: QImage | None = None
        self._cache_key = None
        self._cache_at = (0, 0, 0.0, 0.0)   # where the picture went, and the view's offset then
        self._merged: tuple[QPainterPath, QPainterPath | None] | None = None
        self._merged_version = -1
        self._alpha = 1.0              # input smoothing: 1 = off, smaller = steadier
        self._smoothed: QPointF | None = None
        self._raw_last: QPointF | None = None
        self._init_annotation(color, size)
        self._apply_pen()

    def set_smoothing(self, level: int) -> None:
        """0 (off) to 10 (strong). Points are evened out as they come in, like the Snipping
        Tool; call finish() when the pen lifts so the line ends where it did."""
        self._alpha = 1.0 / (1.0 + 0.6 * max(0, level))

    def finish(self) -> None:
        """The smoothed line trails the pen slightly: let it catch up to the last real point."""
        target, self._raw_last = self._raw_last, None
        if target is None or self._smoothed is None or self._alpha >= 1:
            return
        pr = self.pressures[-1] if self.pressures else None
        for _ in range(40):
            if QLineF(self._smoothed, target).length() < 0.75:
                break
            self._smoothed = self._smoothed + (target - self._smoothed) * self._alpha
            self._append(QPointF(self._smoothed), pr)
        if QLineF(self.points[-1], target).length() < 0.75:
            self.points[-1] = QPointF(target)      # end exactly where the pen lifted
            self._rebuild()
        else:
            self._append(QPointF(target), pr)

    def set_live(self, live: bool) -> None:
        self.live = live
        self._cache = None
        self.update()

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemSceneHasChanged and value is None:
            self._cache = None         # erased or undone: free the picture
        return super().itemChange(change, value)

    def set_outline(self, color: QColor | None) -> None:
        super().set_outline(color)
        self._rebuild()                # a pressure stroke's outline is built with the ink

    def _apply_pen(self) -> None:
        self._version += 1
        c = QColor(self.color)
        if self.highlighter:
            c.setAlpha(HIGHLIGHTER_ALPHA)
        if self.pressures is not None:
            self.setPen(Qt.NoPen)
            self.setBrush(c)
        else:
            self.setPen(QPen(c, self.size, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    def set_style(self, color: QColor, size: int) -> None:
        super().set_style(color, size)
        self._apply_pen()
        self._rebuild()

    def add_point(self, p: QPointF, pressure: float | None = None) -> None:
        if self._alpha < 1:
            self._raw_last = QPointF(p)
            if self._smoothed is None:
                self._smoothed = QPointF(p)
            else:
                self._smoothed = self._smoothed + (p - self._smoothed) * self._alpha
            p = QPointF(self._smoothed)
        self._append(p, pressure)

    def _append(self, p: QPointF, pressure: float | None) -> None:
        if self.points and QLineF(self.points[-1], p).length() < 0.75:
            if self.pressures and pressure is not None:
                self.pressures[-1] = max(self.pressures[-1], pressure)
            return
        self.points.append(p)
        if self.pressures is not None:
            pr = 0.5 if pressure is None else pressure
            if self.pressures:
                pr = self.pressures[-1] * 0.45 + pr * 0.55    # damp sensor jitter
            self.pressures.append(pr)
            self._rebuild(incremental=True)
        else:
            self._rebuild()

    def _width(self, i: int) -> float:
        # a normal writing pressure (~0.5) gives the chosen size; light touches go thin
        return self.size * min(2.0, 0.25 + 1.5 * self.pressures[i])

    def _rebuild(self, incremental: bool = False) -> None:
        self._version += 1
        pts = self.points
        if self.pressures is not None:
            self._rebuild_pressure(incremental)
            return
        path = QPainterPath()
        if not pts:
            self.setPath(path)
            return
        path.moveTo(pts[0])
        if len(pts) == 1:
            path.lineTo(pts[0] + QPointF(0.01, 0.01))
        elif len(pts) == 2:
            path.lineTo(pts[1])
        else:
            for i in range(1, len(pts) - 1):
                mid = (pts[i] + pts[i + 1]) / 2
                path.quadTo(pts[i], mid)
            path.lineTo(pts[-1])
        self.setPath(path)

    def _rebuild_pressure(self, incremental: bool) -> None:
        n = len(self.points)
        # the outline is the same ink, wider, filled underneath: much cheaper than
        # stroking the many discs and quads the ink is made of
        grow = 2 * self.outline_width()
        stamp = self._stamp_segment
        if not incremental:
            self._ink, self._ink_wide = QPainterPath(), QPainterPath()
            self._ink.setFillRule(Qt.WindingFill)
            self._ink_wide.setFillRule(Qt.WindingFill)
            self._done = 0
        # same curve as mouse strokes: quads through midpoints. Segment i is final
        # once point i + 1 exists, so only the open tail is recomputed per point.
        while self._done < n - 2:
            stamp(self._ink, self._ink_wide, self._segment(self._done + 1), grow)
            self._done += 1
        path, wide = QPainterPath(self._ink), QPainterPath(self._ink_wide)
        path.setFillRule(Qt.WindingFill)
        wide.setFillRule(Qt.WindingFill)
        if n:
            stamp(path, wide, self._tail(), grow)
        self._outline_path = wide if grow else None
        self.setPath(path)

    def _segment(self, i: int):
        """Segment i (from 1) of a pressure stroke, final once point i + 1 exists."""
        pts, w = self.points, self._width
        a, wa = (pts[0], w(0)) if i == 1 else ((pts[i - 1] + pts[i]) / 2, (w(i - 1) + w(i)) / 2)
        return a, pts[i], (pts[i] + pts[i + 1]) / 2, wa, (w(i) + w(i + 1)) / 2

    def _tail(self):
        """The open end, from the last midpoint to the last point."""
        pts, n, w = self.points, len(self.points), self._width
        if n == 1:
            return pts[0], pts[0], pts[0], w(0), w(0)
        a, wa = (pts[0], w(0)) if n == 2 else ((pts[-2] + pts[-1]) / 2, (w(n - 2) + w(n - 1)) / 2)
        return a, (a + pts[-1]) / 2, pts[-1], wa, w(n - 1)

    def _stamp_segment(self, ink: QPainterPath, wide: QPainterPath, segment, grow: float) -> None:
        a, c, b, wa, wb = segment
        _stamp(ink, self._sample_quad(a, c, b, wa, wb))
        if grow:     # wider ink needs fewer samples
            _stamp(wide, self._sample_quad(a, c, b, wa + grow, wb + grow))

    def _merged_ink(self) -> tuple[QPainterPath, QPainterPath | None]:
        """A finished pressure stroke's ink and outline, merged (see _merged); made when first
        needed after a change, a few segments at a time."""
        if self._merged_version != self._version:
            n, grow = len(self.points), 2 * self.outline_width()
            segments = [self._segment(i) for i in range(1, n - 1)] + ([self._tail()] if n else [])
            ink, wide = QPainterPath(), QPainterPath()
            for start in range(0, len(segments), MERGE_STEP):
                part, part_wide = QPainterPath(), QPainterPath()
                part.setFillRule(Qt.WindingFill)
                part_wide.setFillRule(Qt.WindingFill)
                for segment in segments[start:start + MERGE_STEP]:
                    self._stamp_segment(part, part_wide, segment, grow)
                ink.addPath(_merged(part))
                if grow:
                    wide.addPath(_merged(part_wide))
            ink.setFillRule(Qt.WindingFill)      # the outlines overlap where the pieces meet
            wide.setFillRule(Qt.WindingFill)
            self._merged, self._merged_version = (ink, wide if grow else None), self._version
        return self._merged

    @staticmethod
    def _sample_quad(a: QPointF, c: QPointF, b: QPointF, wa: float, wb: float):
        approx = QLineF(a, c).length() + QLineF(c, b).length()
        steps = max(1, math.ceil(approx / max(1.0, min(wa, wb) * 0.6)))
        out = []
        for s in range(steps + 1):
            t = s / steps
            u = 1 - t
            out.append((a * (u * u) + c * (2 * u * t) + b * (t * t), wa + (wb - wa) * t))
        return out

    def boundingRect(self) -> QRectF:
        ow = self.outline_width()
        return super().boundingRect().adjusted(-ow, -ow, ow, ow)

    def paint_rect(self) -> QRectF:
        m = self.outline_width() + (0 if self.pressures is not None else self.size / 2) + 0.5
        return self.mapRectToScene(self.path().boundingRect().adjusted(-m, -m, m, m))

    def paint(self, painter: QPainter, option, widget=None) -> None:
        dt = painter.deviceTransform()      # item -> screen pixels, display scaling included
        if widget is None or self.live or dt.isRotating():
            self._paint_ink(painter, merged=False)     # export, or the stroke being drawn
            return
        dev = dt.mapRect(self.boundingRect())
        if dev.isEmpty() or dev.width() * dev.height() > self.CACHE_MAX_PIXELS:
            self._paint_ink(painter)
            return
        # scrolling only moves the picture; at 150 % display scaling it moves by half pixels
        key = (self._version, self.isSelected(), round(dt.m11(), 6), round(dt.m22(), 6))
        if self._cache is None or key != self._cache_key:
            ox, oy = math.floor(dev.left()), math.floor(dev.top())
            img = QImage(math.ceil(dev.right()) - ox + 1, math.ceil(dev.bottom()) - oy + 1,
                         QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setTransform(dt * QTransform.fromTranslate(-ox, -oy))
            self._paint_ink(p)
            p.end()
            self._cache, self._cache_key, self._cache_at = img, key, (ox, oy, dt.dx(), dt.dy())
        ox, oy, dx, dy = self._cache_at
        # put the picture 1:1 onto screen pixels, the nearest to where it was drawn for
        scaling = painter.worldTransform().inverted()[0] * dt
        painter.save()
        painter.setWorldTransform(scaling.inverted()[0])
        painter.drawImage(QPointF(ox + round(dt.dx() - dx), oy + round(dt.dy() - dy)), self._cache)
        painter.restore()

    def _paint_ink(self, painter: QPainter, merged: bool = True) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        filled = self.pressures is not None
        ink, wide = self.path(), self._outline_path
        if filled and merged:
            ink, wide = self._merged_ink()
        if self.outline is not None:
            # the same stroke, wider, in the outline colour underneath
            if filled:
                if wide is not None:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(self.outline)
                    painter.drawPath(wide)
            else:
                painter.setPen(QPen(self.outline, self.size + 2 * self.outline_width(),
                                    Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(self.path())
        painter.setPen(self.pen())
        painter.setBrush(self.brush() if filled else Qt.NoBrush)
        painter.drawPath(ink)
        if self.isSelected():
            painter.setPen(QPen(QColor(0, 120, 212), 0, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.path().boundingRect())

    def get_state(self) -> dict:
        st = self.base_state()
        st["points"] = [_pt(p) for p in self.points]
        st["pressures"] = None if self.pressures is None else list(self.pressures)
        return st

    def set_state(self, st: dict) -> None:
        self.apply_base_state(st)
        self.points = [QPointF(*p) for p in st["points"]]
        pr = st.get("pressures")
        self.pressures = None if pr is None or self.highlighter else list(pr)
        self._apply_pen()
        self._rebuild()


# ----------------------------------------------------------------- line/arrow
class LineItem(QGraphicsItem, Annotation):
    def __init__(self, color: QColor, size: int, p1: QPointF, arrow: bool = True) -> None:
        super().__init__()
        self.kind = "arrow" if arrow else "line"
        self.arrow = arrow
        self.p1 = QPointF(p1)
        self.p2 = QPointF(p1)
        self._init_annotation(color, size)

    def _head(self) -> float:
        return max(12.0, self.size * 3.8)

    def boundingRect(self) -> QRectF:
        m = self._head() + self.size + self.outline_width()
        return QRectF(self.p1, self.p2).normalized().adjusted(-m, -m, m, m)

    def paint_rect(self) -> QRectF:
        _line, poly = self._geometry()
        r = QRectF(self.p1, self.p2).normalized()
        if poly is not None:
            r = r.united(poly.boundingRect())
        m = self.size / 2 + self.outline_width() + 1
        return self.mapRectToScene(r.adjusted(-m, -m, m, m))

    def _geometry(self):
        line = QLineF(self.p1, self.p2)
        length = line.length()
        if not self.arrow or length < 1:
            return line, None
        head = min(self._head(), length * 0.9)
        ux, uy = (self.p2.x() - self.p1.x()) / length, (self.p2.y() - self.p1.y()) / length
        base = QPointF(self.p2.x() - ux * head, self.p2.y() - uy * head)
        half = head * 0.42
        poly = QPolygonF([self.p2, QPointF(base.x() - uy * half, base.y() + ux * half),
                          QPointF(base.x() + uy * half, base.y() - ux * half)])
        shaft_end = QPointF(self.p2.x() - ux * head * 0.8, self.p2.y() - uy * head * 0.8)
        return QLineF(self.p1, shaft_end), poly

    def shape(self) -> QPainterPath:
        line, poly = self._geometry()
        path = QPainterPath(line.p1())
        path.lineTo(QLineF(self.p1, self.p2).p2())
        stroker = QPainterPathStroker()
        stroker.setWidth(max(self.size + 10, 14))
        stroker.setCapStyle(Qt.RoundCap)
        out = stroker.createStroke(path)
        if poly is not None:
            out.addPolygon(poly)
        return out

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        line, poly = self._geometry()
        ow = self.outline_width()
        layers = [(self.outline, 2 * ow)] if self.outline is not None else []
        for color, extra in layers + [(self.color, 0)]:
            painter.setPen(QPen(color, self.size + extra, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(line)
            if poly is not None:
                painter.setPen(QPen(color, 1 + extra, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(color)
                painter.drawPolygon(poly)

    def set_end(self, p: QPointF, constrain: bool = False) -> None:
        self.prepareGeometryChange()
        self.p2 = _snap_angle(self.p1, p) if constrain else QPointF(p)
        self.update()

    def handles(self) -> list[QPointF]:
        return [self.p1, self.p2]

    def move_handle(self, index: int, pos: QPointF, constrain: bool = False) -> None:
        self.prepareGeometryChange()
        if index == 0:
            self.p1 = _snap_angle(self.p2, pos) if constrain else QPointF(pos)
        else:
            self.p2 = _snap_angle(self.p1, pos) if constrain else QPointF(pos)
        self.update()

    def get_state(self) -> dict:
        st = self.base_state()
        st.update(p1=_pt(self.p1), p2=_pt(self.p2))
        return st

    def set_state(self, st: dict) -> None:
        self.prepareGeometryChange()
        self.apply_base_state(st)
        self.p1, self.p2 = QPointF(*st["p1"]), QPointF(*st["p2"])


def _snap_angle(origin: QPointF, p: QPointF) -> QPointF:
    line = QLineF(origin, p)
    angle = round(line.angle() / 45.0) * 45.0
    line.setAngle(angle)
    return line.p2()


def _square(origin: QPointF, p: QPointF) -> QPointF:
    dx, dy = p.x() - origin.x(), p.y() - origin.y()
    s = max(abs(dx), abs(dy))
    return QPointF(origin.x() + math.copysign(s, dx), origin.y() + math.copysign(s, dy))


# ------------------------------------------------------------------ box items
class BoxItem(QGraphicsItem, Annotation):
    """Base for rectangle-shaped annotations with four corner handles."""

    def __init__(self, color: QColor, size: int, origin: QPointF) -> None:
        super().__init__()
        self.rect = QRectF(origin, origin)
        self._anchor = QPointF(origin)
        self._init_annotation(color, size)

    def boundingRect(self) -> QRectF:
        m = self.size / 2 + 2 + self.outline_width()
        return self.rect.normalized().adjusted(-m, -m, m, m)

    def paint_rect(self) -> QRectF:
        m = self.size / 2 + self.outline_width() + 0.5
        return self.mapRectToScene(self.rect.normalized().adjusted(-m, -m, m, m))

    def set_end(self, p: QPointF, constrain: bool = False) -> None:
        self.prepareGeometryChange()
        if constrain:
            p = _square(self._anchor, p)
        self.rect = QRectF(self._anchor, p).normalized()
        self.update()

    def handles(self) -> list[QPointF]:
        r = self.rect
        return [r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft()]

    def move_handle(self, index: int, pos: QPointF, constrain: bool = False) -> None:
        corners = self.handles()
        opposite = corners[(index + 2) % 4]
        self._anchor = opposite
        self.set_end(pos, constrain)

    def get_state(self) -> dict:
        st = self.base_state()
        st["rect"] = _rect(self.rect)
        return st

    def set_state(self, st: dict) -> None:
        self.prepareGeometryChange()
        self.apply_base_state(st)
        self.rect = QRectF(*st["rect"])

    def _outline_shape(self, path: QPainterPath) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(max(self.size + 10, 14))
        return stroker.createStroke(path)


class RectItem(BoxItem):
    kind = "rect"

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self.rect)
        return self._outline_shape(path)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(Qt.NoBrush)
        if self.outline is not None:
            painter.setPen(QPen(self.outline, self.size + 2 * self.outline_width(), Qt.SolidLine,
                                Qt.SquareCap, Qt.MiterJoin))
            painter.drawRect(self.rect)
        painter.setPen(QPen(self.color, self.size, Qt.SolidLine, Qt.SquareCap, Qt.MiterJoin))
        painter.drawRect(self.rect)


class EllipseItem(BoxItem):
    kind = "ellipse"

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(self.rect)
        return self._outline_shape(path)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(Qt.NoBrush)
        if self.outline is not None:
            painter.setPen(QPen(self.outline, self.size + 2 * self.outline_width()))
            painter.drawEllipse(self.rect)
        painter.setPen(QPen(self.color, self.size))
        painter.drawEllipse(self.rect)


class BlurItem(BoxItem):
    """Pixelates the screenshot underneath. `size` is the pixel block size."""
    kind = "blur"

    def __init__(self, color: QColor, size: int, origin: QPointF) -> None:
        super().__init__(color, size, origin)
        self.setZValue(-900)          # always below other annotations
        self._cache_key = None
        self._cache: QImage | None = None

    def boundingRect(self) -> QRectF:
        return self.rect.normalized().adjusted(-1, -1, 1, 1)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self.rect)
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        scene = self.scene()
        base: QImage | None = getattr(scene, "base_image", None)
        if base is None or self.rect.isEmpty():
            return
        src = self.mapRectToScene(self.rect).toAlignedRect().intersected(base.rect())
        if src.isEmpty():
            return
        block = max(2, self.size)
        key = (src.x(), src.y(), src.width(), src.height(), block, base.cacheKey())
        if key != self._cache_key:
            small = base.copy(src).scaled(max(1, src.width() // block), max(1, src.height() // block),
                                          Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            self._cache, self._cache_key = small, key
        painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
        painter.drawImage(self.mapRectFromScene(QRectF(src)), self._cache)
        if self.isSelected():
            painter.setPen(QPen(QColor(0, 120, 212), 0, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.rect)


# ----------------------------------------------------------------------- step
class StepItem(QGraphicsItem, Annotation):
    """Numbered circle. Item position is the circle center; size is the diameter."""
    kind = "step"

    def __init__(self, color: QColor, size: int, number: int) -> None:
        super().__init__()
        self.number = number
        self._init_annotation(color, size)

    def outline_width(self) -> float:
        return max(2.0, self.size * 0.09) if self.outline is not None else 0.0

    def boundingRect(self) -> QRectF:
        r = self.size / 2 + 2 + self.outline_width()
        return QRectF(-r, -r, 2 * r, 2 * r)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        r = self.size / 2
        path.addEllipse(QRectF(-r, -r, 2 * r, 2 * r))
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        r = self.size / 2
        if self.outline is not None:
            # a solid ring in the outline colour instead of the thin white one
            ro = r + self.outline_width()
            painter.setPen(Qt.NoPen)
            painter.setBrush(self.outline)
            painter.drawEllipse(QRectF(-ro, -ro, 2 * ro, 2 * ro))
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 230), max(1.5, self.size / 16)))
        painter.setBrush(self.color)
        painter.drawEllipse(QRectF(-r, -r, 2 * r, 2 * r))
        font = QFont(FONT_FAMILY)
        font.setBold(True)
        font.setPixelSize(max(8, int(self.size * (0.55 if self.number < 10 else 0.45))))
        painter.setFont(font)
        painter.setPen(contrast_text(self.color))
        painter.drawText(QRectF(-r, -r, 2 * r, 2 * r), Qt.AlignCenter, str(self.number))

    def get_state(self) -> dict:
        st = self.base_state()
        st["number"] = self.number
        return st

    def set_state(self, st: dict) -> None:
        self.prepareGeometryChange()
        self.apply_base_state(st)
        self.number = st["number"]


# ----------------------------------------------------------------------- text
class TextItem(QGraphicsTextItem, Annotation):
    """Free text. `size` is the font pixel size. Double-click to edit."""
    kind = "text"

    def __init__(self, color: QColor, size: int) -> None:
        super().__init__()
        self._init_annotation(color, size)
        self.on_edit_finished = None       # callback(item, state_before_edit)
        self._state_before: dict | None = None
        self._outline_copy = None
        self._outline_key = None
        self._apply()

    def _apply(self) -> None:
        font = QFont(FONT_FAMILY)
        font.setPixelSize(self.size)
        font.setBold(True)
        self.setFont(font)
        self.setDefaultTextColor(self.color)

    def set_style(self, color: QColor, size: int) -> None:
        super().set_style(color, size)
        self._apply()

    def is_editing(self) -> bool:
        return bool(self.textInteractionFlags() & Qt.TextEditorInteraction)

    def start_editing(self) -> None:
        self._state_before = self.get_state()
        self.setTextInteractionFlags(Qt.TextEditorInteraction)
        self.setFocus(Qt.MouseFocusReason)
        cursor = self.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def stop_editing(self) -> None:
        if not self.is_editing():
            return
        self.setTextInteractionFlags(Qt.NoTextInteraction)
        cursor = self.textCursor()
        cursor.clearSelection()
        self.setTextCursor(cursor)
        before, self._state_before = self._state_before, None
        if self.on_edit_finished:
            self.on_edit_finished(self, before)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.stop_editing()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.clearFocus()
            return
        super().keyPressEvent(event)

    def outline_width(self) -> float:
        return max(1.5, self.size * 0.08) if self.outline is not None else 0.0

    def boundingRect(self) -> QRectF:
        ow = self.outline_width()
        return super().boundingRect().adjusted(-ow, -ow, ow, ow)

    def _outline_doc(self):
        """A copy of the text, thickened by the outline pen; drawn underneath the real text.
        Rebuilt only when the text or its style changes."""
        doc = self.document()
        key = (doc.revision(), self.size, self.outline.rgba(), doc.textWidth())
        if key != self._outline_key:
            if self._outline_copy is not None:
                self._outline_copy.deleteLater()
            copy = doc.clone(doc)
            cursor = QTextCursor(copy)
            cursor.select(QTextCursor.Document)
            fmt = QTextCharFormat()
            fmt.setForeground(self.outline)
            fmt.setTextOutline(QPen(self.outline, 2 * self.outline_width(), Qt.SolidLine,
                                    Qt.RoundCap, Qt.RoundJoin))
            cursor.mergeCharFormat(fmt)
            self._outline_copy, self._outline_key = copy, key
        return self._outline_copy

    def paint(self, painter: QPainter, option, widget=None) -> None:
        from PySide6.QtWidgets import QStyle
        option.state &= ~(QStyle.State_Selected | QStyle.State_HasFocus)
        if self.outline is not None and self.toPlainText():
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            self._outline_doc().drawContents(painter)
            painter.restore()
        super().paint(painter, option, widget)
        if self.isSelected() or self.is_editing():
            painter.setPen(QPen(QColor(0, 120, 212), 0, Qt.DashLine))
            painter.drawRect(self.boundingRect())

    def get_state(self) -> dict:
        st = self.base_state()
        st["text"] = self.toPlainText()
        return st

    def set_state(self, st: dict) -> None:
        self.apply_base_state(st)
        self._apply()
        if self.toPlainText() != st["text"]:
            self.setPlainText(st["text"])


# -------------------------------------------------------------------- callout
# No longer a tool in the tool bar; kept so captures that have callouts still open and edit.
class _CalloutText(QGraphicsTextItem):
    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.parentItem().stop_editing()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.clearFocus()
            return
        super().keyPressEvent(event)


class CalloutItem(QGraphicsItem, Annotation):
    """Speech bubble with a tail and editable text. `size` is the font pixel size."""
    kind = "callout"
    PAD = 10

    def __init__(self, color: QColor, size: int, origin: QPointF) -> None:
        super().__init__()
        self.rect = QRectF(origin, origin)
        self._anchor = QPointF(origin)
        self.tail = QPointF(origin)
        self._tail_auto = True
        self._init_annotation(color, size)
        self.on_edit_finished = None
        self._state_before: dict | None = None
        self.text = _CalloutText(self)
        self.text.setAcceptedMouseButtons(Qt.NoButton)
        self.text.document().contentsChanged.connect(self._fit_text)
        self._apply_text_style()

    # geometry ------------------------------------------------------------
    def _bubble(self) -> QPainterPath:
        r = self.rect
        path = QPainterPath()
        radius = min(12.0, r.width() / 4, r.height() / 4)
        path.addRoundedRect(r, radius, radius)
        if not r.contains(self.tail):
            c = r.center()
            dx, dy = self.tail.x() - c.x(), self.tail.y() - c.y()
            length = math.hypot(dx, dy) or 1
            half = max(6.0, min(r.width(), r.height()) * 0.18)
            px, py = -dy / length * half, dx / length * half
            tri = QPainterPath()
            tri.addPolygon(QPolygonF([QPointF(c.x() + px, c.y() + py), self.tail,
                                      QPointF(c.x() - px, c.y() - py)]))
            tri.closeSubpath()
            path = path.united(tri)
        return path

    def outline_width(self) -> float:
        return max(2.0, self.size * 0.12) if self.outline is not None else 0.0

    def boundingRect(self) -> QRectF:
        m = 3 + self.outline_width()
        return self.rect.united(QRectF(self.tail, self.tail)).adjusted(-m, -m, m, m)

    def shape(self) -> QPainterPath:
        return self._bubble()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        bubble = self._bubble()
        if self.outline is not None:
            painter.setPen(QPen(self.outline, 2 * self.outline_width(), Qt.SolidLine,
                                Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(self.outline)
            painter.drawPath(bubble)
        painter.setPen(QPen(self.color.darker(130), 1.5))
        painter.setBrush(self.color)
        painter.drawPath(bubble)

    def _layout_text(self) -> None:
        self.text.setPos(self.rect.left() + self.PAD, self.rect.top() + self.PAD)
        self.text.setTextWidth(max(10.0, self.rect.width() - 2 * self.PAD))

    def _fit_text(self) -> None:
        need = self.text.boundingRect().height() + 2 * self.PAD
        if need > self.rect.height():
            self.prepareGeometryChange()
            self.rect.setHeight(need)
            self.update()

    def _apply_text_style(self) -> None:
        font = QFont(FONT_FAMILY)
        font.setPixelSize(self.size)
        font.setBold(True)
        self.text.setFont(font)
        self.text.setDefaultTextColor(contrast_text(self.color))
        opt = QTextOption(Qt.AlignCenter)
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.text.document().setDefaultTextOption(opt)
        self._layout_text()

    def set_style(self, color: QColor, size: int) -> None:
        super().set_style(color, size)
        self._apply_text_style()
        self._fit_text()

    def set_end(self, p: QPointF, constrain: bool = False) -> None:
        self.prepareGeometryChange()
        self.rect = QRectF(self._anchor, p).normalized()
        if self._tail_auto:
            self.tail = QPointF(self.rect.left() + self.rect.width() * 0.25,
                                self.rect.bottom() + max(24.0, self.rect.height() * 0.6))
        self._layout_text()
        self.update()

    def handles(self) -> list[QPointF]:
        r = self.rect
        return [r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft(), self.tail]

    def move_handle(self, index: int, pos: QPointF, constrain: bool = False) -> None:
        self.prepareGeometryChange()
        if index == 4:
            self.tail = QPointF(pos)
            self._tail_auto = False
        else:
            corners = self.handles()[:4]
            self._tail_auto = False      # once placed, the tail stays where it is
            self._anchor = corners[(index + 2) % 4]
            self.set_end(pos)
            self._fit_text()
        self.update()

    # editing ------------------------------------------------------------
    def is_editing(self) -> bool:
        return bool(self.text.textInteractionFlags() & Qt.TextEditorInteraction)

    def start_editing(self) -> None:
        self._state_before = self.get_state()
        self.text.setAcceptedMouseButtons(Qt.LeftButton)
        self.text.setTextInteractionFlags(Qt.TextEditorInteraction)
        self.text.setFocus(Qt.MouseFocusReason)
        cursor = self.text.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.text.setTextCursor(cursor)

    def stop_editing(self) -> None:
        if not self.is_editing():
            return
        self.text.setTextInteractionFlags(Qt.NoTextInteraction)
        self.text.setAcceptedMouseButtons(Qt.NoButton)
        before, self._state_before = self._state_before, None
        if self.on_edit_finished:
            self.on_edit_finished(self, before)

    def get_state(self) -> dict:
        st = self.base_state()
        st.update(rect=_rect(self.rect), tail=_pt(self.tail), text=self.text.toPlainText())
        return st

    def set_state(self, st: dict) -> None:
        self.prepareGeometryChange()
        self.apply_base_state(st)
        self.rect = QRectF(*st["rect"])
        self.tail = QPointF(*st["tail"])
        self._tail_auto = False
        if self.text.toPlainText() != st["text"]:
            self.text.setPlainText(st["text"])
        self._apply_text_style()


# ---------------------------------------------------------------------- image
class ImageItem(BoxItem):
    """A picture placed on the capture (pasted, or dragged in from the tray).

    Corner handles keep the aspect ratio; hold Shift to stretch freely.
    """
    kind = "image"

    def __init__(self, image: QImage, rect: QRectF) -> None:
        super().__init__(QColor("black"), 0, rect.topLeft())
        self.image = image
        self.rect = QRectF(rect)

    def boundingRect(self) -> QRectF:
        return self.rect.normalized().adjusted(-1, -1, 1, 1)

    def paint_rect(self) -> QRectF:
        return self.mapRectToScene(self.rect.normalized())

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self.rect)
        return path

    def set_style(self, color: QColor, size: int) -> None:
        pass

    def move_handle(self, index: int, pos: QPointF, constrain: bool = False) -> None:
        anchor = self.handles()[(index + 2) % 4]
        if constrain or self.image.isNull():
            self._anchor = anchor
            BoxItem.set_end(self, pos)
            return
        iw, ih = self.image.width(), self.image.height()
        dx, dy = pos.x() - anchor.x(), pos.y() - anchor.y()
        s = max(abs(dx) / iw, abs(dy) / ih, 4 / min(iw, ih))
        end = QPointF(anchor.x() + math.copysign(iw * s, dx), anchor.y() + math.copysign(ih * s, dy))
        self.prepareGeometryChange()
        self.rect = QRectF(anchor, end).normalized()
        self.update()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(self.rect, self.image)
        if self.isSelected():
            painter.setPen(QPen(QColor(0, 120, 212), 0, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.rect)


def item_from_state(st: dict, image: QImage | None = None):
    """Rebuild an annotation from get_state() output plus its "kind"."""
    kind, color, size, o = st["kind"], QColor(st["color"]), st["size"], QPointF()
    if kind in ("pen", "highlighter"):
        item = StrokeItem(color, size, highlighter=kind == "highlighter")
    elif kind in ("arrow", "line"):
        item = LineItem(color, size, o, arrow=kind == "arrow")
    elif kind == "rect":
        item = RectItem(color, size, o)
    elif kind == "ellipse":
        item = EllipseItem(color, size, o)
    elif kind == "blur":
        item = BlurItem(color, size, o)
    elif kind == "step":
        item = StepItem(color, size, st["number"])
    elif kind == "text":
        item = TextItem(color, size)
    elif kind == "callout":
        item = CalloutItem(color, size, o)
    elif kind == "image":
        item = ImageItem(image if image is not None else QImage(), QRectF(*st["rect"]))
    else:
        return None
    item.set_state(st)
    return item
