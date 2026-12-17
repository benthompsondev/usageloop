"""Original line icons painted with QPainter, so no icon font or SVG runtime ships.

Every glyph is drawn on a 24-unit grid with one stroke weight and round caps,
which keeps the set visually consistent at the 16-22 px sizes the shell uses.
Pixmaps are rendered at 1x and 2x so they stay crisp on scaled displays.
"""

from __future__ import annotations

from functools import lru_cache
from math import cos, radians, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

STROKE = 2.0


def _polyline(path: QPainterPath, *points: tuple[float, float], close: bool = False) -> None:
    path.moveTo(*points[0])
    for point in points[1:]:
        path.lineTo(*point)
    if close:
        path.closeSubpath()


def _circle(path: QPainterPath, x: float, y: float, r: float) -> None:
    path.addEllipse(QPointF(x, y), r, r)


def _arrow_arcs(path: QPainterPath) -> None:
    """Two opposing arcs with arrowheads: refresh and sync."""
    box = QRectF(4.5, 4.5, 15, 15)
    for start, end_angle in ((160.0, 30.0), (340.0, 210.0)):
        path.arcMoveTo(box, start)
        path.arcTo(box, start, end_angle - start)
        tip = QPointF(12 + 7.5 * cos(radians(end_angle)), 12 - 7.5 * sin(radians(end_angle)))
        # Clockwise travel: the tangent is (sin θ, cos θ) in screen space.
        dx, dy = sin(radians(end_angle)), cos(radians(end_angle))
        for turn in (150.0, -150.0):
            c, s = cos(radians(turn)), sin(radians(turn))
            wing = QPointF(tip.x() + 3.6 * (dx * c - dy * s), tip.y() + 3.6 * (dx * s + dy * c))
            path.moveTo(tip)
            path.lineTo(wing)


def _gear(path: QPainterPath) -> None:
    points = []
    for tooth in range(8):
        base = tooth * 45.0
        for radius, offset in ((7.0, -16.0), (9.6, -8.5), (9.6, 8.5), (7.0, 16.0)):
            angle = radians(base + offset)
            points.append((12 + radius * cos(angle), 12 + radius * sin(angle)))
    _polyline(path, *points, close=True)
    _circle(path, 12, 12, 3.0)


def _flame(path: QPainterPath) -> None:
    path.moveTo(12, 2.8)
    path.cubicTo(12.6, 7.2, 18.5, 9.2, 18.5, 14.6)
    path.cubicTo(18.5, 18.4, 15.6, 21.2, 12, 21.2)
    path.cubicTo(8.4, 21.2, 5.5, 18.4, 5.5, 14.9)
    path.cubicTo(5.5, 12.2, 7.0, 10.4, 8.4, 9.3)
    path.cubicTo(8.6, 11.4, 9.6, 12.7, 11.0, 13.2)
    path.cubicTo(10.4, 9.6, 10.9, 6.0, 12, 2.8)
    path.closeSubpath()


def _database(path: QPainterPath) -> None:
    path.addEllipse(QRectF(4.5, 3.5, 15, 5.4))
    path.moveTo(4.5, 6.2)
    path.lineTo(4.5, 17.8)
    path.moveTo(19.5, 6.2)
    path.lineTo(19.5, 17.8)
    for y in (12.0, 17.8):
        path.moveTo(4.5, y)
        path.cubicTo(4.5, y + 3.6, 19.5, y + 3.6, 19.5, y)


def _star(path: QPainterPath, x: float, y: float, r: float) -> None:
    """A four-point star with curved sides."""
    k = r * 0.16
    path.moveTo(x, y - r)
    for px, py, cx, cy in ((x + r, y, x + k, y - k), (x, y + r, x + k, y + k),
                           (x - r, y, x - k, y + k), (x, y - r, x - k, y - k)):
        path.quadTo(cx, cy, px, py)
    path.closeSubpath()


def _build(name: str) -> tuple[QPainterPath, QPainterPath | None]:
    """Return (stroked outline, optional filled shape) on a 24-unit grid."""
    path = QPainterPath()
    fill: QPainterPath | None = None
    if name == "home":
        _polyline(path, (3.5, 10.6), (12, 3.6), (20.5, 10.6))
        _polyline(path, (6, 8.8), (6, 20.4), (18, 20.4), (18, 8.8))
        _polyline(path, (10, 20.4), (10, 14.4), (14, 14.4), (14, 20.4))
    elif name == "gear":
        _gear(path)
    elif name == "info":
        _circle(path, 12, 12, 9)
        _polyline(path, (12, 11), (12, 16.5))
        fill = QPainterPath()
        _circle(fill, 12, 7.7, 1.25)
    elif name == "check_circle":
        _circle(path, 12, 12, 9)
        _polyline(path, (8.2, 12.3), (10.9, 15), (16, 9.6))
    elif name == "check":
        _polyline(path, (5.5, 12.5), (10, 17), (18.5, 7.5))
    elif name == "refresh":
        _arrow_arcs(path)
    elif name == "clock":
        _circle(path, 12, 12, 9)
        _polyline(path, (12, 7), (12, 12), (15.4, 14.2))
    elif name == "layers":
        _polyline(path, (12, 3.4), (20.6, 7.8), (12, 12.2), (3.4, 7.8), close=True)
        _polyline(path, (3.4, 12.2), (12, 16.6), (20.6, 12.2))
        _polyline(path, (3.4, 16.4), (12, 20.8), (20.6, 16.4))
    elif name == "calendar":
        path.addRoundedRect(QRectF(3.8, 5.2, 16.4, 15.6), 2.4, 2.4)
        _polyline(path, (3.8, 10), (20.2, 10))
        _polyline(path, (8.2, 3.2), (8.2, 7))
        _polyline(path, (15.8, 3.2), (15.8, 7))
    elif name == "bolt":
        _polyline(path, (13.2, 2.6), (4.6, 13.4), (11.4, 13.4), (10.6, 21.4),
                  (19.4, 10.6), (12.6, 10.6), close=True)
    elif name == "play":
        _polyline(path, (7.5, 4.8), (18.6, 12), (7.5, 19.2), close=True)
    elif name == "pause":
        _polyline(path, (9, 5.5), (9, 18.5))
        _polyline(path, (15, 5.5), (15, 18.5))
    elif name == "bar_chart":
        _polyline(path, (6, 19.5), (6, 13.5))
        _polyline(path, (12, 19.5), (12, 8.5))
        _polyline(path, (18, 19.5), (18, 4.5))
    elif name == "trend_up":
        _polyline(path, (3, 17), (9, 11), (13, 15), (20.5, 7.5))
        _polyline(path, (15, 7.5), (20.5, 7.5), (20.5, 13))
    elif name == "database":
        _database(path)
    elif name == "flame":
        _flame(path)
    elif name == "chevron_right":
        _polyline(path, (9.5, 6), (15.5, 12), (9.5, 18))
    elif name == "external":
        _polyline(path, (14, 4), (20, 4), (20, 10))
        _polyline(path, (20, 4), (11.5, 12.5))
        _polyline(path, (17, 13.5), (17, 19), (5, 19), (5, 7), (10.5, 7))
    elif name == "history":
        path.arcMoveTo(QRectF(3, 3, 18, 18), 200)
        path.arcTo(QRectF(3, 3, 18, 18), 200, -340)
        _polyline(path, (3.2, 7.2), (3.6, 11.4), (7.6, 10.6))
        _polyline(path, (12, 7.5), (12, 12), (15, 14))
    elif name == "shield":
        path.moveTo(12, 3)
        path.lineTo(19.5, 6)
        path.cubicTo(19.5, 13.5, 16.5, 18.5, 12, 21)
        path.cubicTo(7.5, 18.5, 4.5, 13.5, 4.5, 6)
        path.closeSubpath()
    elif name == "globe":
        _circle(path, 12, 12, 9)
        path.addEllipse(QRectF(8, 3, 8, 18))
        _polyline(path, (3, 12), (21, 12))
    elif name == "plug":
        _polyline(path, (9, 3), (9, 7.5))
        _polyline(path, (15, 3), (15, 7.5))
        path.moveTo(6, 7.5)
        path.lineTo(18, 7.5)
        path.lineTo(18, 11)
        path.cubicTo(18, 14.5, 15.5, 16.5, 12, 16.5)
        path.cubicTo(8.5, 16.5, 6, 14.5, 6, 11)
        path.closeSubpath()
        _polyline(path, (12, 16.5), (12, 21))
    elif name == "bell":
        path.moveTo(6, 16.5)
        path.lineTo(6, 10.5)
        path.cubicTo(6, 7, 8.6, 4.4, 12, 4.4)
        path.cubicTo(15.4, 4.4, 18, 7, 18, 10.5)
        path.lineTo(18, 16.5)
        path.lineTo(19.5, 18)
        path.lineTo(4.5, 18)
        path.closeSubpath()
        _polyline(path, (10, 20.6), (14, 20.6))
    elif name == "power":
        path.arcMoveTo(QRectF(4, 4.5, 16, 16), 60)
        path.arcTo(QRectF(4, 4.5, 16, 16), 60, -300)
        _polyline(path, (12, 3), (12, 11))
    # Provider marks are our own neutral glyphs, not the companies' logos.
    elif name == "codex":
        path.addRoundedRect(QRectF(2.8, 3.8, 18.4, 16.4), 4.2, 4.2)
        _polyline(path, (7.2, 9), (10.4, 12), (7.2, 15))
        _polyline(path, (12.8, 15.2), (16.8, 15.2))
    elif name == "claude":
        _polyline(path, (7.4, 17.8), (7.4, 21.4), (11.4, 17.8))
        path.moveTo(7.4, 17.8)
        path.arcTo(QRectF(2.8, 9, 8.8, 8.8), 268, -88)
        path.lineTo(2.8, 7.8)
        path.arcTo(QRectF(2.8, 3.2, 9.2, 9.2), 180, -90)
        path.lineTo(16.6, 3.2)
        path.arcTo(QRectF(12, 3.2, 9.2, 9.2), 90, -90)
        path.lineTo(21.2, 13.2)
        path.arcTo(QRectF(12, 8.6, 9.2, 9.2), 0, -90)
        path.lineTo(11.4, 17.8)
        _polyline(path, (8, 8.8), (16, 8.8))
        _polyline(path, (8, 12.6), (13, 12.6))
    elif name == "gemini":
        fill = QPainterPath()
        _star(fill, 12, 12, 10.4)
    elif name == "partner":
        fill = QPainterPath()
        _star(fill, 9.4, 13, 8.4)
        _star(fill, 18.6, 5.6, 4.0)
        _star(fill, 18.8, 19, 3.2)
    elif name == "edit":
        _polyline(path, (4, 20), (5, 15.6), (16, 4.6), (19.4, 8), (8.4, 19), close=True)
        _polyline(path, (13.6, 7), (17, 10.4))
    elif name == "more":
        fill = QPainterPath()
        for x in (5, 12, 19):
            _circle(fill, x, 12, 1.9)
    elif name == "close":
        _polyline(path, (6.5, 6.5), (17.5, 17.5))
        _polyline(path, (17.5, 6.5), (6.5, 17.5))
    elif name == "plus":
        _polyline(path, (12, 5), (12, 19))
        _polyline(path, (5, 12), (19, 12))
    elif name == "chevron_left":
        _polyline(path, (14.5, 5.5), (8, 12), (14.5, 18.5))
    else:
        raise KeyError(name)
    return path, fill


def paint_icon(painter: QPainter, name: str, rect: QRectF, color: str | QColor,
               *, stroke: float = STROKE) -> None:
    """Draw one icon scaled into ``rect`` with the shared stroke weight."""
    outline, fill = _build(name)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(rect.topLeft())
    scale = min(rect.width(), rect.height()) / 24.0
    painter.scale(scale, scale)
    pen = QPen(QColor(color), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(outline)
    if fill is not None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawPath(fill)
    painter.restore()


@lru_cache(maxsize=512)
def icon_pixmap(name: str, color: str, size: int, ratio: float = 2.0, gap: int = 0) -> QPixmap:
    """Render one icon; ``gap`` adds transparent space after it (before it if negative).

    Qt places a button's icon 4 px from its text with no style hook to change
    it, so the breathing room the design wants lives in the pixmap itself.
    """
    width = size + abs(gap)
    pixmap = QPixmap(round(width * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    paint_icon(painter, name, QRectF(abs(gap) if gap < 0 else 0, 0, size, size), color)
    painter.end()
    return pixmap


def make_icon(name: str, color: str, size: int = 18, *, disabled: str | None = None,
              gap: int = 0) -> QIcon:
    """A QIcon with crisp 1x and 2x pixmaps, plus an optional disabled tint."""
    icon = QIcon()
    for ratio in (1.0, 2.0):
        icon.addPixmap(icon_pixmap(name, color, size, ratio, gap), QIcon.Mode.Normal)
        if disabled:
            icon.addPixmap(icon_pixmap(name, disabled, size, ratio, gap), QIcon.Mode.Disabled)
    return icon
