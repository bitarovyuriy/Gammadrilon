# -*- coding: utf-8 -*-
"""Мини-график истории метрик за 5 минут (монохромный «Пульт»)."""
from __future__ import annotations

import time

from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QWidget

import gd_history
import gd_i18n as i18n
import gd_theme as th


class HistoryChart(QWidget):
    """Линия значений серии на временной шкале последних 5 минут."""

    def __init__(self, series_name: str, maximum: float = 100.0, parent=None):
        super().__init__(parent)
        self.series_name = series_name
        self.maximum = float(maximum) if maximum > 0 else 100.0
        self.setMinimumHeight(46)
        self.setFixedHeight(48)
        self.setObjectName("HistoryChart")

    def refresh(self) -> None:
        self.update()

    def paintEvent(self, a0) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        width, height = self.width(), self.height()
        pad_x, pad_y = 2.0, 5.0
        base_pen = QPen(QColor(th.RULE), 1.0)
        painter.setPen(base_pen)
        painter.drawLine(int(pad_x), height - int(pad_y), width - int(pad_x), height - int(pad_y))

        now = time.monotonic()
        points = gd_history.series(self.series_name, now)
        if len(points) < 2:
            painter.setPen(QPen(QColor(th.MUTED), 1.0))
            painter.drawText(QRectF(0, 0, width, height), Qt.AlignCenter, i18n.t("нет данных"))
            return

        span = gd_history.HISTORY_SECONDS
        left = now - span
        inner_w = max(1.0, width - 2 * pad_x)
        inner_h = max(1.0, height - 2 * pad_y)
        path = QPainterPath()
        started = False
        for ts, value in points:
            x = pad_x + max(0.0, min(1.0, (ts - left) / span)) * inner_w
            clamped = max(0.0, min(self.maximum, float(value)))
            y = height - pad_y - (clamped / self.maximum) * inner_h
            if not started:
                path.moveTo(x, y)
                started = True
            else:
                path.lineTo(x, y)
        painter.setPen(QPen(QColor(th.ACCENT), 1.7))
        painter.drawPath(path)
        if points:
            ts, value = points[-1]
            x = pad_x + max(0.0, min(1.0, (ts - left) / span)) * inner_w
            y = height - pad_y - (max(0.0, min(self.maximum, float(value))) / self.maximum) * inner_h
            painter.setBrush(QColor(th.ACCENT))
            painter.drawEllipse(QRectF(x - 1.6, y - 1.6, 3.2, 3.2))
