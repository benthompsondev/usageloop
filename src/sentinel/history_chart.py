"""A line chart of reported allowance readings, drawn only where readings exist."""

from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timedelta

from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .activity import activity_time
from .allowance_history import MAX_GAP, AllowanceReading, Forecast, same_period
from .i18n import tr, ui_locale
from .ui_theme import TOKENS


HOUR = 3600
DAY = 24 * HOUR


def periods(readings: list[AllowanceReading]) -> list[list[AllowanceReading]]:
    """Split where the allowance reset. Nothing is drawn across a reset."""
    found: list[list[AllowanceReading]] = []
    for reading in readings:
        if found and same_period(found[-1][-1], reading):
            found[-1].append(reading)
        else:
            found.append([reading])
    return found


def time_ticks(start: float, end: float, limit: int) -> list[tuple[float, bool]]:
    """Local clock times that fit `limit` labels. True marks a tick that is a whole day."""
    span = end - start
    steps = [HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY, 2 * DAY, 7 * DAY, 14 * DAY, 30 * DAY]
    step = next((s for s in steps if span / s <= max(limit, 1)), steps[-1])
    moment = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
    found = []
    while moment.timestamp() <= end:
        if moment.timestamp() >= start:
            found.append((moment.timestamp(), step >= DAY))
        # Stepping the local clock keeps days aligned across a clock change.
        moment += timedelta(seconds=step)
    return found


class HistoryChart(QWidget):
    """Allowance remaining over time, with an optional even pace and estimate.

    Hover, or focus the chart and use the arrow keys, to read one check at a time.
    """

    LEFT, RIGHT, TOP, BOTTOM = 46, 14, 12, 28

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.readings: list[AllowanceReading] = []
        self.start = self.end = 0.0
        self.even_pace = False
        self.forecast: Forecast | None = None
        self.selected: int | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(236)
        self.setAccessibleName(tr("Allowance remaining over time"))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(560, 236)

    def set_data(self, readings: list[AllowanceReading], start: float, end: float, *,
                 even_pace: bool = False, forecast: Forecast | None = None) -> None:
        self.readings = [r for r in readings if start <= r.at <= end]
        self.start, self.end = start, max(end, start + 1)
        self.even_pace = even_pace
        self.forecast = forecast if forecast is not None and forecast.earliest and self.readings else None
        if self.selected is not None and self.selected >= len(self.readings):
            self.selected = None
        self.setAccessibleDescription(self._describe())
        self.update()

    def _describe(self) -> str:
        if not self.readings:
            return tr("No checks in this range yet. Refresh usage to add one.")
        return self.read_out(len(self.readings) - 1 if self.selected is None else self.selected)

    def read_out(self, index: int) -> str:
        reading = self.readings[index]
        return tr("{0}: {1:g}% remaining").format(activity_time(reading.at), 100 - reading.used)

    # Geometry ---------------------------------------------------------------

    def _plot(self) -> QRectF:
        return QRectF(self.rect()).adjusted(self.LEFT, self.TOP, -self.RIGHT, -self.BOTTOM)

    def _x(self, at: float) -> float:
        plot = self._plot()
        return plot.left() + plot.width() * (at - self.start) / (self.end - self.start)

    def _y(self, remaining: float) -> float:
        plot = self._plot()
        return plot.bottom() - plot.height() * remaining / 100

    def _point(self, reading: AllowanceReading) -> QPointF:
        return QPointF(self._x(reading.at), self._y(100 - reading.used))

    # Interaction ------------------------------------------------------------

    def _select(self, index: int | None) -> None:
        if index != self.selected:
            self.selected = index
            self.setAccessibleDescription(self._describe())
            self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self.readings:
            return
        plot = self._plot()
        at = self.start + (event.position().x() - plot.left()) / plot.width() * (self.end - self.start)
        times = [r.at for r in self.readings]
        index = bisect_left(times, at)
        near = min((i for i in (index - 1, index) if 0 <= i < len(times)), key=lambda i: abs(times[i] - at))
        self._select(near)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._select(None)
        super().leaveEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._select(None)
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        last = len(self.readings) - 1
        moves = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}
        if last < 0 or event.key() not in (*moves, Qt.Key.Key_Home, Qt.Key.Key_End):
            super().keyPressEvent(event)
        elif event.key() == Qt.Key.Key_Home:
            self._select(0)
        elif event.key() == Qt.Key.Key_End or self.selected is None:
            self._select(last)
        else:
            self._select(max(0, min(last, self.selected + moves[Qt.Key(event.key())])))

    # Drawing ----------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont(self.font())
        font.setPixelSize(12)
        painter.setFont(font)
        self._paint_axes(painter)
        plot = self._plot()
        painter.save()
        painter.setClipRect(plot.adjusted(-6, -6, 6, 1))
        if self.even_pace:
            pen = QPen(QColor(TOKENS.text_muted), 1.5)
            pen.setDashPattern([4, 3])
            painter.setPen(pen)
            painter.drawLine(QLineF(plot.topLeft(), plot.bottomRight()))
        if self.forecast is not None:
            self._paint_estimate(painter)
        self._paint_readings(painter)
        painter.restore()
        if self.hasFocus():
            painter.setPen(QPen(QColor(TOKENS.accent), 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        if self.selected is not None:
            self._paint_selection(painter)

    def _paint_axes(self, painter: QPainter) -> None:
        plot = self._plot()
        metrics = QFontMetrics(painter.font())
        locale = ui_locale()
        for remaining in (0, 50, 100):
            y = round(self._y(remaining)) + 0.5
            painter.setPen(QPen(QColor(TOKENS.border_strong if remaining == 0 else TOKENS.border), 1))
            painter.drawLine(QLineF(plot.left(), y, plot.right(), y))
            painter.setPen(QColor(TOKENS.text_muted))
            painter.drawText(QRectF(0, y - 10, self.LEFT - 10, 20),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{remaining}%")
        edge = 0.0
        for at, whole_day in time_ticks(self.start, self.end, int(plot.width() // 92)):
            moment = datetime.fromtimestamp(at)
            text = (locale.toString(moment.date(), _short_date(locale)) if whole_day
                    else locale.toString(moment.time(), locale.timeFormat(locale.FormatType.ShortFormat)))
            width = metrics.horizontalAdvance(text)
            left = min(max(self._x(at) - width / 2, 0), self.width() - width)
            if left < edge:
                continue
            edge = left + width + 12
            painter.drawText(QPointF(left, plot.bottom() + 18), text)

    def _paint_estimate(self, painter: QPainter) -> None:
        """The wedge between the earliest and latest time the observed pace reaches zero."""
        last = self._point(self.readings[-1])
        rate = 100 - self.readings[-1].used
        ends = []
        for at in (self.forecast.earliest, self.forecast.latest):
            stop = min(at, self.end)
            left = rate * (1 - (stop - self.readings[-1].at) / max(at - self.readings[-1].at, 1))
            ends.append(QPointF(self._x(stop), self._y(left)))
        wedge = QPainterPath(last)
        wedge.lineTo(ends[0])
        if ends[0].x() < ends[1].x():
            wedge.lineTo(QPointF(ends[1].x(), max(ends[0].y(), ends[1].y())))
        wedge.lineTo(ends[1])
        wedge.closeSubpath()
        fill = QColor(TOKENS.accent)
        fill.setAlphaF(0.22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawPath(wedge)

    def _paint_readings(self, painter: QPainter) -> None:
        """A bold line between nearby checks, and a faint one where nobody was checking."""
        color = QColor(TOKENS.accent)
        wash, faint = QColor(color), QColor(color)
        wash.setAlphaF(0.10)
        faint.setAlphaF(0.45)
        for period in periods(self.readings):
            points = [self._point(reading) for reading in period]
            if len(points) == 1:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(points[0], 2.2, 2.2)
                continue
            area = QPainterPath(QPointF(points[0].x(), self._y(0)))
            checked, unchecked = QPainterPath(points[0]), QPainterPath(points[0])
            for before, after, start, end in zip(period, period[1:], points, points[1:]):
                area.lineTo(start)
                (checked if after.at - before.at <= MAX_GAP else unchecked).lineTo(end)
                (unchecked if after.at - before.at <= MAX_GAP else checked).moveTo(end)
            area.lineTo(points[-1])
            area.lineTo(points[-1].x(), self._y(0))
            painter.fillPath(area, wash)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for path, ink, width in ((unchecked, faint, 1.2), (checked, color, 2)):
                painter.setPen(QPen(ink, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                    Qt.PenJoinStyle.RoundJoin))
                painter.drawPath(path)
        if self.readings:
            self._dot(painter, self._point(self.readings[-1]))

    @staticmethod
    def _dot(painter: QPainter, at: QPointF) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(TOKENS.surface))
        painter.drawEllipse(at, 6, 6)
        painter.setBrush(QColor(TOKENS.accent))
        painter.drawEllipse(at, 4, 4)

    def _paint_selection(self, painter: QPainter) -> None:
        plot = self._plot()
        point = self._point(self.readings[self.selected])
        painter.setPen(QPen(QColor(TOKENS.text_faint), 1))
        painter.drawLine(QLineF(point.x(), plot.top(), point.x(), plot.bottom()))
        self._dot(painter, point)
        text = self.read_out(self.selected)
        metrics = QFontMetrics(painter.font())
        box = QRectF(0, 0, metrics.horizontalAdvance(text) + 20, 28)
        left = point.x() + 12
        if left + box.width() > self.width() - 4:
            left = point.x() - 12 - box.width()
        box.moveTo(max(4.0, left), max(2.0, min(point.y() - 34, plot.bottom() - 32)))
        painter.setPen(QPen(QColor(TOKENS.border_strong), 1))
        painter.setBrush(QColor(TOKENS.surface_raised))
        painter.drawRoundedRect(box, 7, 7)
        painter.setPen(QColor(TOKENS.text))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


def _short_date(locale) -> str:
    """Day and month in the language's own order, without the year."""
    return {"zh": "M月d日", "ja": "M月d日", "en": "MMM d"}.get(locale.name()[:2], "d MMM")
