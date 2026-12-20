"""Bausteine der Seitenleiste und der Werkzeugleisten."""
from __future__ import annotations


import base64
import io
import json
import math
import multiprocessing
import os
import random
import subprocess
import sys
import tempfile
import time
import zipfile

from PySide6.QtCore import (QByteArray, QEvent, QObject, QPointF, QRectF, QSettings, QStandardPaths, Qt, QTimer, QUrl,
                            Signal)
from PySide6.QtNetwork import (QHttpMultiPart, QHttpPart, QNetworkAccessManager, QNetworkReply,
                               QNetworkRequest)
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QCursor, QFont, QFontMetricsF,
                           QGuiApplication, QIcon,
                           QImage, QKeySequence, QPainter, QPainterPath, QPainterPathStroker, QPen,
                           QPixmap, QTransform)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox,
                               QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame,
                               QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressDialog,
                               QPushButton, QScrollArea, QSlider, QSpinBox, QToolBar, QToolButton,
                               QFormLayout, QVBoxLayout, QWidget)

import engine
import laser
import svgimport
import vector
import verify
from worker import worker_main

from gui_canvas import *  # noqa: F401,F403 – alles aus den vorigen Modulen


# -------------------------------------------------------------------- Regler

class SliderRow(QWidget):
    changed = Signal()

    def __init__(self, label, lo, hi, step=1, decimals=0, suffix="", tip=""):
        super().__init__()
        self.lo, self.step = lo, step
        self.default = lo
        self._label = QLabel(label)
        self._spin = QDoubleSpinBox()
        self._spin.setDecimals(decimals)
        self._spin.setRange(lo, hi)
        self._spin.setSingleStep(step)
        self._spin.setSuffix(suffix)
        self._spin.setFixedWidth(84)
        self._spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._spin.setKeyboardTracking(False)
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, round((hi - lo) / step))
        self._slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._slider.wheelEvent = lambda e: e.ignore()  # Scrollen soll die Liste bewegen
        self._spin.wheelEvent = lambda e: e.ignore()

        top = self._top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self._label, 1)
        top.addWidget(self._spin)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(1)
        lay.addLayout(top)
        lay.addWidget(self._slider)
        if tip:
            self.setToolTip(tip)

        self._slider.valueChanged.connect(self._from_slider)
        self._spin.valueChanged.connect(self._from_spin)

    def _from_slider(self, i):
        self._spin.blockSignals(True)
        self._spin.setValue(self.lo + i * self.step)
        self._spin.blockSignals(False)
        self.changed.emit()

    def _from_spin(self, v):
        self._slider.blockSignals(True)
        self._slider.setValue(round((v - self.lo) / self.step))
        self._slider.blockSignals(False)
        self.changed.emit()

    def value(self):
        v = self._spin.value()
        return round(v, self._spin.decimals()) if self._spin.decimals() else int(round(v))

    def set_value(self, v):
        self.blockSignals(True)
        self._spin.setValue(float(v))
        self.blockSignals(False)

    def mouseDoubleClickEvent(self, e):
        if self._label.geometry().contains(e.position().toPoint()):
            self._spin.setValue(float(self.default))


class CheckRow(QCheckBox):
    changed = Signal()

    def __init__(self, label, tip=""):
        super().__init__(label)
        self.default = False
        if tip:
            self.setToolTip(tip)
        self.toggled.connect(lambda _: self.changed.emit())

    def value(self):
        return self.isChecked()

    def set_value(self, v):
        self.blockSignals(True)
        self.setChecked(bool(v))
        self.blockSignals(False)


class ChoiceRow(QWidget):
    changed = Signal()

    def __init__(self, label, options, tip=""):
        super().__init__()
        self.default = options[0][0]
        self._combo = QComboBox()
        for key, text in options:
            self._combo.addItem(text, key)
        self._combo.wheelEvent = lambda e: e.ignore()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.addWidget(QLabel(label))
        lay.addWidget(self._combo, 1)
        if tip:
            self.setToolTip(tip)
        self._combo.currentIndexChanged.connect(lambda _: self.changed.emit())

    def value(self):
        return self._combo.currentData()

    def set_value(self, v):
        self.blockSignals(True)
        self._combo.setCurrentIndex(max(0, self._combo.findData(v)))
        self.blockSignals(False)


def swatch(color: str) -> QIcon:
    pm = QPixmap(28, 18)
    pm.fill(QColor(color))
    p = QPainter(pm)
    p.setPen(QColor(0, 0, 0, 90))
    p.drawRect(0, 0, 27, 17)
    p.end()
    return QIcon(pm)


class ColorRow(QWidget):
    """Farbwahl mit Pipette; leer bedeutet „automatisch“."""

    changed = Signal()
    pipette = Signal()

    def __init__(self, label, tip=""):
        super().__init__()
        self.default = ""
        self._value = ""
        self._button = QPushButton()
        self._button.setToolTip("Farbe von Hand wählen")
        self._button.clicked.connect(self._choose)
        pip = QPushButton("Pipette")
        pip.setToolTip("Farbe im Bild anklicken (Taste I)")
        pip.clicked.connect(self.pipette.emit)
        auto = self._auto = QPushButton("Zurücksetzen")
        auto.setToolTip("Gewählte Farbe verwerfen und wieder die Randfarbe des Bildes verwenden")
        auto.clicked.connect(lambda: self._set(""))
        top = QVBoxLayout(self)
        top.setContentsMargins(0, 2, 0, 2)
        top.setSpacing(1)
        top.addWidget(QLabel(label))
        row = QHBoxLayout()
        row.addWidget(self._button, 1)
        row.addWidget(pip)
        row.addWidget(auto)
        top.addLayout(row)
        if tip:
            self.setToolTip(tip)
        self._show()

    def _show(self):
        self._button.setIcon(swatch(self._value) if self._value else QIcon())
        self._button.setText(self._value or "Automatisch (Randfarbe)")
        self._auto.setVisible(bool(self._value))  # nur nötig, wenn eine Farbe gewählt ist

    def _choose(self):
        chosen = QColorDialog.getColor(QColor(self._value or "#FFFFFF"), self, "Hintergrundfarbe")
        if chosen.isValid():
            self._set(chosen.name().upper())

    def _set(self, v):
        if v != self._value:
            self.set_value(v)
            self.changed.emit()

    def value(self):
        return self._value

    def set_value(self, v):
        self._value = v or ""
        self._show()


def ext_icon() -> QIcon:
    """Eigenes Symbol für den „mehr“-Knopf überlanger Werkzeugleisten. Das Systemsymbol
    bringt Qt in Verbindung mit eigenen Stilen unter macOS zum Absturz."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor(128, 128, 128), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    for x in (7, 17):
        p.drawPolyline([QPointF(x, 8), QPointF(x + 8, 16), QPointF(x, 24)])
    p.end()
    return QIcon(pm)


class SafeToolBar(QToolBar):
    """Werkzeugleiste, deren Überlauf-Knopf immer das eigene Symbol trägt."""

    def __init__(self, title):
        super().__init__(title)
        self._icon = ext_icon()
        self._fixing = False
        self.fix()

    def fix(self):
        if self._fixing:
            return
        self._fixing = True
        try:
            button = self.findChild(QToolButton, "qt_toolbar_ext_button")
            if button is not None:
                button.setIcon(self._icon)
                if button not in getattr(self, "_watched", []):
                    self._watched = [button]
                    button.installEventFilter(self)
        finally:
            self._fixing = False

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.StyleChange, QEvent.Type.Show, QEvent.Type.Polish):
            QTimer.singleShot(0, self.fix)
        elif e.type() == QEvent.Type.Paint:
            self.fix()
        return False

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self.fix()
