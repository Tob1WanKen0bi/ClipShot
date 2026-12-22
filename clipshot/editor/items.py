"""Annotation items for the editor canvas. One scene unit = one image pixel.

Every annotation implements the same small protocol so the canvas, undo stack
and style popup can treat them uniformly:
    kind, get_state(), set_state(), handles(), move_handle(), set_style(), set_outline(),
    paint_rect()
"""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRect, QRectF, Qt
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
INK_TOLERANCE = 0.02        # how far ink outlines may stray from the true curve, in image pixels
PEN_PRESSURE = (25, 175)     # line width at the lightest touch and at full pressure, in % of the size
INK_SECTION = 100           # samples per section of a pressure stroke's outline


def _ink_outline(path: QPainterPath, samples: list[tuple[float, float, float]],
                 first: int = 0, last: int | None = None, grow: float = 0.0) -> None:
    """Add the outline of a line whose width changes: samples are (x, y, width), dense in curves.

    One polygon goes along the left side, around the end and back along the right side. Its edges
    are smooth and quick to fill, unlike those of many overlapping discs, whose half-covered edge
    pixels add up to a hard, jagged edge.

    With first and last, only that section is added. Sections meet in exactly the same edge, so
    a long line can be put together from finished ones."""
    last = len(samples) - 1 if last is None else last
    lead = 1 if first > 0 else 0                 # the neighbours give the direction at the ends
    a = np.array(samples[first - lead:last + 2], float)
    pos, r = a[:, :2], np.maximum(0.35, a[:, 2] / 2) + grow
    if len(a) == 1:
        path.addEllipse(QPointF(*pos[0]), r[0], r[0])
        return
    way = np.diff(pos, axis=0)
    way /= np.hypot(way[:, 0], way[:, 1])[:, None]
    # at a corner, or where the line goes straight back, one piece ends and another begins,
    # both with round ends
    corners = set((np.flatnonzero((way[:-1] * way[1:]).sum(1) < 0.7) + 1).tolist())
    start, end = lead, lead + last - first
    stops = [start, *sorted(c for c in corners if start < c < end), end]
    for i, j in zip(stops, stops[1:]):
        _outline_piece(path, pos[i:j + 1], way[i:j], r[i:j + 1],
                       way[i - 1] if i > 0 and i not in corners else None,
                       way[j] if j < len(way) and j not in corners else None)


def _outline_piece(path: QPainterPath, pos: np.ndarray, way: np.ndarray, r: np.ndarray,
                   before: np.ndarray | None, after: np.ndarray | None) -> None:
    """Add the outline of a line without corners: its points, the directions between them and
    half its width at each point. before and after are the directions in which the line goes
    on beyond this piece; without them it has a round end.

    All shapes go the same way round, so they add up where they overlap and leave no holes."""
    tangent = np.vstack((way[:1] + (0 if before is None else before), way[:-1] + way[1:],
                         way[-1:] + (0 if after is None else after)))
    tangent /= np.hypot(tangent[:, 0], tangent[:, 1])[:, None]
    normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
    left, right = pos + normal * r[:, None], pos - normal * r[:, None]
    step = (np.diff(pos, axis=0) * way).sum(1)
    left_step, right_step = ((np.diff(side, axis=0) * way).sum(1) for side in (left, right))

    def add(*parts: np.ndarray) -> None:
        path.addPolygon(QPolygonF([QPointF(x, y) for x, y in np.vstack(parts).tolist()]))
        path.closeSubpath()

    for i, sign, wanted in ((0, -1, before is None), (len(way), 1, after is None)):
        if wanted:                               # a round end
            angle = np.linspace(0, math.pi, max(8, math.ceil(math.pi / math.sqrt(8 * INK_TOLERANCE / r[i]))))
            add(pos[i] + r[i] * sign * (np.cos(angle)[:, None] * -normal[i]
                                        + np.sin(angle)[:, None] * tangent[i]))
    # Where the line turns more sharply than its own width, the inner side runs backwards.
    # There the two halves are added separately.
    simple = (left_step > 0) & (right_step > 0)
    for i, j in _runs(simple):
        if simple[i]:
            add(right[i:j + 1], left[i:j + 1][::-1])
            continue
        for side, moved, inward in ((left, left_step, 1), (right, right_step, -1)):
            ahead = moved[i:j] > 0
            for k, m in _runs(ahead):
                k, m = k + i, m + i
                if moved[k] > 0:
                    add(*((pos[k:m + 1], side[k:m + 1][::-1]) if inward > 0 else
                          (side[k:m + 1], pos[k:m + 1][::-1])))
                    continue
                for n in range(k, m):            # two triangles that meet where the turn pivots
                    f = step[n] / (step[n] - moved[n])
                    pivot = pos[n:n + 1] + f * (side[n:n + 1] - pos[n:n + 1])
                    add(pos[n:n + 2][::inward], pivot)
                    add(side[n:n + 2][::inward], pivot)


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """Where each run of equal flags starts and ends."""
    edges = (np.flatnonzero(np.diff(flags)) + 1).tolist()
    return list(zip([0, *edges], [*edges, len(flags)]))


def _curve(pts: list[QPointF]) -> QPainterPath:
    """The points of a freehand line, joined by quadratic curves through their midpoints."""
    path = QPainterPath()
    if not pts:
        return path
    path.moveTo(pts[0])
    if len(pts) == 1:
        path.lineTo(pts[0] + QPointF(0.01, 0.01))
    elif len(pts) == 2:
        path.lineTo(pts[1])
    else:
        for i in range(1, len(pts) - 1):
            path.quadTo(pts[i], (pts[i] + pts[i + 1]) / 2)
        path.lineTo(pts[-1])
    return path


def _punch(painter: QPainter, size: float, pts: list[QPointF]) -> None:
    """Rub out what the painter's picture shows along this path."""
    path = QPainterPath(pts[0])
    for p in pts[1:]:
        path.lineTo(p)
    if len(pts) == 1:
        path.lineTo(pts[0] + QPointF(0.01, 0.01))
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setCompositionMode(QPainter.CompositionMode_DestinationOut)
    painter.setPen(QPen(Qt.black, size, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(path)
    painter.setCompositionMode(QPainter.CompositionMode_SourceOver)


class StrokeItem(QGraphicsPathItem, Annotation):
    """Freehand ink. Points are smoothed with quadratic curves through midpoints.

    Pen strokes drawn with a stylus also record pressure and are filled as a
    variable-width outline, like Windows Ink. Mouse strokes keep a constant width.

    Filling ink takes a while, and the canvas repaints every stroke for each
    new point of the one being drawn. So a finished stroke keeps a picture of itself for the
    canvas, lined up with the screen's pixels, and only redraws it when it or the zoom
    changes. The stroke being drawn ("live") and exports always fill the ink itself.

    The eraser rubs parts out of a stroke. The ink stays as it was drawn and the eraser's
    own strokes are kept with it as "cuts", which are taken out of its picture. So a cut moves
    with the stroke, only affects ink that was there at the time, and undoes cleanly.
    """
    CACHE_MAX_PIXELS = 2048 * 2048     # bigger (far zoomed in): draw directly, save memory

    def __init__(self, color: QColor, size: int, highlighter: bool = False,
                 pressure: bool = False) -> None:
        super().__init__()
        self.kind = "highlighter" if highlighter else "pen"
        self.highlighter = highlighter
        self.points: list[QPointF] = []
        self.pressures: list[float] | None = [] if pressure and not highlighter else None
        self._samples: list[tuple[float, float, float]] = []   # x, y, width along a pressure stroke
        self._finished: list[QPainterPath] = []   # its finished sections, and the same widened
        self._sections = 0             # how many sections that is
        # while it's drawn: each finished section by itself, the open end, and the picture of
        # the sections that are already in it
        self._parts: list[list[QPainterPath]] = []
        self._tail: list[QPainterPath] = []
        self._live_key = None
        self._live_masks: list[QImage] = []
        self._live_done = 0
        self._outline_path: QPainterPath | None = None
        self._done = 0                 # how many smoothed segments are in _samples
        self.live = False              # being drawn right now
        self._version = 0              # bumped on every change to how the stroke looks
        self._cache: QImage | None = None
        self._cache_key = None
        self._last_key = None          # what it was last painted for
        self._cache_whole = False      # the picture shows all of the stroke
        self._cache_to = QTransform()  # item -> that picture's pixels
        self.cuts: list[tuple[float, list[QPointF]]] = []     # (eraser width, its path)
        self._ink_rect = QRectF()
        self._centre = (-1, None)      # (version, line segments along the middle)
        self._sweeping = False         # the eraser is on it
        self._left = (-1, None, None)  # (version, shape, bounds) of what the cuts leave
        self.pressure_range = PEN_PRESSURE
        self._alpha = 1.0              # input smoothing: 1 = off, smaller = steadier
        self._smoothed: QPointF | None = None
        self._raw_last: QPointF | None = None
        self._init_annotation(color, size)
        self._apply_pen()

    def set_smoothing(self, level: int) -> None:
        """0 (off) to 10 (strong). Points are evened out as they come in; call finish() when
        the pen lifts so the line ends where it did."""
        self._alpha = 1.0 / (1.0 + 0.6 * max(0, level))

    def set_pressure_range(self, start: int, end: int) -> None:
        """How wide the line is at the lightest touch and at full pressure, in % of the size."""
        self.pressure_range = (start, end)
        self._rebuild()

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
        self._cache = self._live_key = None
        self._parts, self._live_masks, self._live_done = [], [], 0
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
        # with PEN_PRESSURE, a normal writing pressure (~0.5) gives the chosen size
        start, end = self.pressure_range
        return self.size * (start + (end - start) * min(1.0, self.pressures[i])) / 100

    def _rebuild(self, incremental: bool = False) -> None:
        self._version += 1
        pts = self.points
        if self.pressures is not None:
            self._rebuild_pressure(incremental)
            return
        self._set_ink(_curve(pts))

    def _rebuild_pressure(self, incremental: bool) -> None:
        pts, n, w = self.points, len(self.points), self._width
        # the outline is the same ink, wider, filled underneath
        grows = (0.0, self.outline_width()) if self.outline else (0.0,)
        if not incremental or len(self._finished) != len(grows):
            self._samples, self._done, self._sections = [], 0, 0
            self._finished = [self._new_path() for _ in grows]
            self._parts = []
            self._live_key = None
        if not n:
            self._outline_path = None
            self._set_ink(QPainterPath())
            return
        samples = self._samples
        if not samples:
            samples.append((pts[0].x(), pts[0].y(), w(0)))
        # same curve as mouse strokes: quads through midpoints. Segment i is final
        # once point i + 1 exists, so only the open tail is recomputed per point.
        while self._done < n - 2:
            i = self._done + 1
            a, wa = (pts[0], w(0)) if i == 1 else ((pts[i - 1] + pts[i]) / 2,
                                                   (w(i - 1) + w(i)) / 2)
            b, wb = (pts[i] + pts[i + 1]) / 2, (w(i) + w(i + 1)) / 2
            for sample in self._sample_quad(a, pts[i], b, wa, wb):
                if math.hypot(sample[0] - samples[-1][0], sample[1] - samples[-1][1]) > 1e-4:
                    samples.append(sample)
            self._done += 1
        first = self._sections * INK_SECTION
        while len(samples) > first + INK_SECTION + 1:      # the next sample is known, too
            parts = [self._new_path() for _ in grows]
            for path, part, grow in zip(self._finished, parts, grows):
                _ink_outline(part, samples, first, first + INK_SECTION, grow)
                path.addPath(part)
            if self.live:
                self._parts.append(parts)
            self._sections += 1
            first += INK_SECTION
        tail = samples[max(0, first - 1):]
        if n > 1 and math.hypot(pts[-1].x() - tail[-1][0], pts[-1].y() - tail[-1][1]) > 1e-4:
            tail.append((pts[-1].x(), pts[-1].y(), w(n - 1)))
        paths = [QPainterPath(path) for path in self._finished]
        self._tail = [self._new_path() for _ in grows]
        for path, part, grow in zip(paths, self._tail, grows):
            _ink_outline(part, tail, min(first, 1), None, grow)
            path.addPath(part)
        self._outline_path = paths[1] if self.outline else None
        self._set_ink(paths[0])

    @staticmethod
    def _new_path() -> QPainterPath:
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        return path

    def _set_ink(self, path: QPainterPath) -> None:
        self.setPath(path)
        self._ink_rect = path.controlPointRect()

    @staticmethod
    def _sample_quad(a: QPointF, c: QPointF, b: QPointF, wa: float, wb: float):
        """Points along a quadratic curve, without its start: as many as its bend and width need."""
        ax, ay, cx, cy, bx, by = a.x(), a.y(), c.x(), c.y(), b.x(), b.y()
        bend = math.hypot(ax - 2 * cx + bx, ay - 2 * cy + by)
        ux, uy, vx, vy = cx - ax, cy - ay, bx - cx, by - cy
        turn = abs(math.atan2(ux * vy - uy * vx, ux * vx + uy * vy))
        steps = max(1, math.ceil(math.sqrt(bend / (4 * INK_TOLERANCE))),
                    math.ceil(turn / math.sqrt(8 * INK_TOLERANCE / max(0.35, wa / 2, wb / 2))))
        out = []
        for i in range(1, steps + 1):
            t = i / steps
            u = 1 - t
            out.append((ax * u * u + cx * 2 * u * t + bx * t * t,
                        ay * u * u + cy * 2 * u * t + by * t * t, wa + (wb - wa) * t))
        return out

    def boundingRect(self) -> QRectF:
        # (Qt's own asks for shape(), which needs this)
        m = self.outline_width() + (0 if self.pressures is not None else self.size / 2) + 0.5
        return self._ink_rect.adjusted(-m, -m, m, m)

    # -------------------------------------------------------------- eraser
    def near(self, a: QPointF, b: QPointF, radius: float) -> bool:
        """Would an eraser of this radius, going from a to b, touch the line as it was drawn?"""
        reach = radius + self.outline_width() + 1 + (
            self.size / 2 if not self.pressures else
            max(map(self._width, range(len(self.pressures)))) / 2)
        box = QRectF(a, b).normalized().adjusted(-reach, -reach, reach, reach)
        if not self.points or not box.intersects(self.boundingRect()):
            return False
        if self._centre[0] != self._version:
            lines = []
            for poly in _curve(self.points).toSubpathPolygons():
                pts = [(p.x(), p.y()) for p in poly]
                lines += [p + q for p, q in zip(pts, pts[1:])]
            self._centre = (self._version, np.array(lines, float))
        seg = self._centre[1]
        start, along = seg[:, :2], seg[:, 2:] - seg[:, :2]
        length2 = np.maximum((along ** 2).sum(1), 1e-12)
        steps = max(1, math.ceil(QLineF(a, b).length() / max(1.0, radius / 2)))
        for i in range(steps + 1):
            p = a + (b - a) * (i / steps)
            d = np.array([p.x(), p.y()]) - start
            t = np.clip((d * along).sum(1) / length2, 0, 1)
            if (((d - along * t[:, None]) ** 2).sum(1) <= reach * reach).any():
                return True
        return False

    def erase(self, a: QPointF, b: QPointF, size: float) -> None:
        """Rub out along a to b. One sweep of the eraser is one cut, unless it left the stroke
        in between. Call settle_cuts() at the end of the sweep."""
        if self._sweeping and self.cuts[-1][1][-1] == a:
            if a != b:
                self.cuts[-1][1].append(QPointF(b))
        else:
            self.cuts.append((size, [QPointF(a)] if a == b else [QPointF(a), QPointF(b)]))
        self._sweeping = True
        if self._cache is not None:
            p = QPainter(self._cache)       # quicker than filling all the ink again
            p.setTransform(self._cache_to)
            _punch(p, size, [a, b] if a != b else [a])
            p.end()
        self.update()

    def set_cuts(self, cuts) -> None:
        self.cuts = [(size, list(pts)) for size, pts in cuts]
        self._sweeping = False
        self._version += 1
        self._cache = None
        self.update()

    def _coverage(self, *groups) -> tuple[list[np.ndarray], float]:
        """How much of the ink there is, 0 to 255 for every pixel of boundingRect(), after each of
        these groups of cuts, taken out one after the other. Also the scale of the pixels
        (below 1 for very large strokes)."""
        r = self.boundingRect()
        scale = min(1.0, math.sqrt(self.CACHE_MAX_PIXELS / max(1.0, r.width() * r.height())))
        img = QImage(max(1, math.ceil(r.width() * scale)), max(1, math.ceil(r.height() * scale)),
                     QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.scale(scale, scale)
        p.translate(-r.topLeft())
        self._paint_ink(p)
        out = []
        for cuts in groups:
            for size, pts in cuts:
                _punch(p, size, pts)
            px = np.frombuffer(img.constBits(), np.uint32)
            px = px.reshape(img.height(), img.bytesPerLine() // 4)[:, :img.width()]
            # a highlighter's ink is see-through to begin with
            full = HIGHLIGHTER_ALPHA if self.highlighter else 255
            out.append(np.minimum(255, (px >> 24).astype(np.int32) * 255 // full))
        p.end()
        return out, scale

    def settle_cuts(self, before) -> bool | None:
        """After a sweep of the eraser that began with these cuts: True if the stroke lost
        some of its ink, None if it lost all that was left, False if nothing changed."""
        (was, now), scale = self._coverage(before, self.cuts[len(before):])
        if np.count_nonzero(now > 64) < 3 * scale * scale:     # nothing but a stray pixel
            return None
        # (going over the soft edge of an old cut again takes up to a quarter of a pixel more)
        return bool((was - now > 72).any())

    def _what_is_left(self) -> tuple[QPainterPath, QRectF]:
        """Shape and bounds of the ink that the cuts leave, to click it and to frame it."""
        if self._left[0] != self._version:
            (ink,), scale = self._coverage(self.cuts)
            ink = ink > 0
            step = max(1, math.ceil(max(ink.shape) / 500))      # coarse is fine for clicks
            h, w = (math.ceil(n / step) * step for n in ink.shape)
            full = np.zeros((h, w), bool)
            full[:ink.shape[0], :ink.shape[1]] = ink
            blocks = full.reshape(h // step, step, w // step, step).any(axis=(1, 3))
            cell, o = step / scale, self.boundingRect().topLeft()
            path, bounds = QPainterPath(), QRectF()
            for y, line in enumerate(blocks):
                edges = np.flatnonzero(np.diff(np.concatenate(([0], line.astype(np.int8), [0]))))
                for x0, x1 in zip(edges[::2].tolist(), edges[1::2].tolist()):
                    path.addRect(QRectF(o.x() + x0 * cell, o.y() + y * cell, (x1 - x0) * cell, cell))
            ys, xs = np.flatnonzero(ink.any(1)), np.flatnonzero(ink.any(0))
            if len(ys):
                bounds = QRectF(o.x() + xs[0] / scale, o.y() + ys[0] / scale,
                                (xs[-1] - xs[0] + 1) / scale, (ys[-1] - ys[0] + 1) / scale)
            self._left = (self._version, path, bounds)
        return self._left[1], self._left[2]

    def shape(self) -> QPainterPath:
        return self._what_is_left()[0] if self.cuts and not self._sweeping else super().shape()

    def paint_rect(self) -> QRectF:
        if self.cuts:
            return self.mapRectToScene(self._what_is_left()[1])
        m = self.outline_width() + (0 if self.pressures is not None else self.size / 2) + 0.5
        return self.mapRectToScene(self.path().boundingRect().adjusted(-m, -m, m, m))

    def paint(self, painter: QPainter, option, widget=None) -> None:
        dt = painter.deviceTransform()      # item -> screen pixels, display scaling included
        dev = dt.mapRect(self.boundingRect())
        big = dev.isEmpty() or dev.width() * dev.height() > self.CACHE_MAX_PIXELS
        if self.live and widget is not None and self._parts and not self.cuts and not dt.isRotating():
            self._paint_live(painter, dt, dev)
            return
        if not self.cuts and (widget is None or self.live or dt.isRotating() or big):
            self._paint_ink(painter)        # export, or the stroke being drawn
            self._paint_frame(painter)
            return
        if self.cuts:
            # cuts need a picture to be taken out of, so make it no larger than what shows
            if widget is None:
                dev &= QRectF(0, 0, painter.device().width(), painter.device().height())
            elif big:
                seen = widget.parentWidget().mapToScene(widget.rect()).boundingRect()
                dev &= dt.mapRect(self.mapRectFromScene(seen))
            if dev.isEmpty():
                return
        ox, oy = math.floor(dev.left()), math.floor(dev.top())
        to_cache = dt * QTransform.fromTranslate(-ox, -oy)
        key = (self._version, self.isSelected(), round(to_cache.m11(), 6),
               round(to_cache.m22(), 6), round(to_cache.dx(), 3), round(to_cache.dy(), 3),
               math.ceil(dev.right()) - ox, math.ceil(dev.bottom()) - oy)
        if not self.cuts and key != self._cache_key and key != self._last_key:
            # new here: while moving or zooming the view, a picture would never be used again
            self._last_key = key
            self._paint_ink(painter)
            self._paint_frame(painter)
            return
        img = self._cache
        if (self.cuts and img is not None and self._cache_whole and not big
                and widget is not None and key[:4] == self._cache_key[:4]):
            # only moved: the same picture, to the nearest pixel
            self._put(painter, dt, round(dt.dx() - self._cache_to.dx()),
                      round(dt.dy() - self._cache_to.dy()), img)
            return
        if img is None or key != self._cache_key:
            img = QImage(math.ceil(dev.right()) - ox + 1, math.ceil(dev.bottom()) - oy + 1,
                         QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setTransform(to_cache)
            self._paint_ink(p)
            for size, pts in self.cuts:
                _punch(p, size, pts)
            self._paint_frame(p)
            p.end()
            if widget is not None:
                self._cache, self._cache_key, self._cache_to = img, key, to_cache
                self._cache_whole = not big
        self._put(painter, dt, ox, oy, img)

    @staticmethod
    def _put(painter: QPainter, dt: QTransform, x: int, y: int, img: QImage) -> None:
        """Put a picture 1:1 onto the screen pixels it was drawn for."""
        scaling = painter.worldTransform().inverted()[0] * dt
        painter.save()
        painter.setWorldTransform(scaling.inverted()[0])
        painter.drawImage(QPointF(x, y), img)
        painter.restore()

    def _paint_live(self, painter: QPainter, dt: QTransform, dev: QRectF) -> None:
        """Paint a pressure stroke while it's drawn: its finished sections stay in a picture, so
        however long it gets, only the open end is new. Sections meet in the same edge; adding up
        how much of each pixel they cover makes that edge disappear."""
        def cover(img: QImage, paths, x: int = 0, y: int = 0) -> None:
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            p.setCompositionMode(QPainter.CompositionMode_Plus)
            p.setTransform(dt * QTransform.fromTranslate(-x, -y))
            for path in paths:
                p.fillPath(path, Qt.black)
            p.end()

        device = painter.device()
        size = (round(device.width() * device.devicePixelRatio()),
                round(device.height() * device.devicePixelRatio()))
        key = (size, dt.m11(), dt.m22(), dt.dx(), dt.dy())
        if key != self._live_key:
            self._live_key, self._live_done = key, 0
            self._live_masks = [QImage(*size, QImage.Format_ARGB32_Premultiplied) for _ in self._tail]
            for mask in self._live_masks:
                mask.fill(Qt.transparent)
        new = self._parts[self._live_done:]
        self._live_done = len(self._parts)
        area = dev.toAlignedRect().adjusted(-1, -1, 1, 1) & QRect(0, 0, *size)
        if area.isEmpty():
            return
        for i in reversed(range(len(self._tail))):         # the outline lies underneath
            if new:
                cover(self._live_masks[i], [part[i] for part in new])
            img = self._live_masks[i].copy(area)
            cover(img, [self._tail[i]], area.x(), area.y())
            p = QPainter(img)
            p.setCompositionMode(QPainter.CompositionMode_SourceIn)
            p.fillRect(img.rect(), self.outline if i else self.color)
            p.end()
            self._put(painter, dt, area.x(), area.y(), img)

    def _paint_ink(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        filled = self.pressures is not None
        if self.outline is not None:
            # the same stroke, wider, in the outline colour underneath
            if filled:
                if self._outline_path is not None:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(self.outline)
                    painter.drawPath(self._outline_path)
            else:
                painter.setPen(QPen(self.outline, self.size + 2 * self.outline_width(),
                                    Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(self.path())
        painter.setPen(self.pen())
        painter.setBrush(self.brush() if filled else Qt.NoBrush)
        painter.drawPath(self.path())

    def _paint_frame(self, painter: QPainter) -> None:
        if self.isSelected():
            painter.setPen(QPen(QColor(0, 120, 212), 0, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self._what_is_left()[1] if self.cuts else self.path().boundingRect())

    def get_state(self) -> dict:
        st = self.base_state()
        st["points"] = [_pt(p) for p in self.points]
        st["pressures"] = None if self.pressures is None else list(self.pressures)
        if self.pressures is not None:
            st["pressure_range"] = list(self.pressure_range)
        if self.cuts:
            st["cuts"] = [{"size": size, "points": [_pt(p) for p in pts]} for size, pts in self.cuts]
        return st

    def set_state(self, st: dict) -> None:
        self.apply_base_state(st)
        self.points = [QPointF(*p) for p in st["points"]]
        pr = st.get("pressures")
        self.pressures = None if pr is None or self.highlighter else list(pr)
        self.pressure_range = tuple(st.get("pressure_range") or PEN_PRESSURE)
        self._apply_pen()
        self._rebuild()
        self.set_cuts([(c["size"], [QPointF(*p) for p in c["points"]]) for c in st.get("cuts", ())])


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
