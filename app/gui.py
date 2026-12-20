"""Oberfläche von SVG Tracer."""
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
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QCursor, QGuiApplication, QIcon,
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
import gui_extra
import laser
import svgimport
import vector
from worker import worker_main

APP_NAME = "SVG Tracer"
IMAGE_GLOBS = "*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp *.gif"
IMAGE_FILTER = f"Bilder ({IMAGE_GLOBS})"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
PROJECT_EXT = ".svgtrace"
OPEN_EXT = IMAGE_EXT | {PROJECT_EXT, ".json", ".svg"}
PALETTE_LIMIT = 60


def fmt_int(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def fmt_size(n: int) -> str:
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB".replace(".", ",")


# ------------------------------------------------------------- Trace-Prozess

class TraceClient(QObject):
    """Schickt Aufträge an den Trace-Prozess. Ein neuer Auftrag bricht den laufenden ab."""

    finished = Signal(int, object, object)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctx = multiprocessing.get_context("spawn")
        self.busy = False
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._poll)
        self._spawn()

    def _spawn(self):
        self._conn, child = self._ctx.Pipe()
        # kein Daemon: der Trace-Prozess startet selbst Hilfsprozesse für alle Kerne
        self._proc = self._ctx.Process(target=worker_main, args=(child,), daemon=False)
        self._proc.start()
        child.close()
        self.busy = False

    def _kill(self):
        try:
            self._proc.kill()
            self._proc.join(1)
        finally:
            self._conn.close()

    def request(self, job_id: int, path: str, params: dict, want_prepared: bool, ops: tuple,
                draft: bool = False):
        if self.busy or not self._proc.is_alive():
            self._kill()
            self._spawn()
        self._conn.send((job_id, path, params, want_prepared, ops, draft))
        self.busy = True
        self._timer.start()

    def _poll(self):
        if not self.busy:
            self._timer.stop()
            return
        try:
            if self._conn.poll():
                job_id, status, payload, prepared = self._conn.recv()
                self.busy = False
                self._timer.stop()
                if status == "ok":
                    self.finished.emit(job_id, payload, prepared)
                else:
                    self.failed.emit(payload)
            elif not self._proc.is_alive():
                raise EOFError
        except (EOFError, OSError):
            self._timer.stop()
            self._kill()
            self._spawn()
            self.failed.emit("Der Trace-Prozess wurde unerwartet beendet.")

    def shutdown(self):
        self._timer.stop()
        self._kill()


# ------------------------------------------------------------------ Vorschau

RULER = 22  # Breite der Lineale in Pixeln
EXTRA_TOOLS = [("node", "Knoten", "N"), ("measure", "Messen", "M"), ("region", "Bereich", "B")]
TOOLS = [("pan", "Hand", "H"), ("erase", "Radierer", "E"), ("restore", "Wiederherstellen", "R"),
         ("wand", "Zauberstab", "W"), ("pick", "Pipette", "I"), ("select", "Flächen", "A"),
         ("crop", "Zuschneiden", "C")]
TOOLS = TOOLS + EXTRA_TOOLS
PAINT_TOOLS = ("erase", "restore", "wand")
COMPARE_KEYS = ("median", "blur", "sharpen", "brightness", "contrast", "saturation")
MARK_COLORS = {"open": "#ff3b30", "dup": "#0a84ff", "cross": "#ff9f0a", "thin": "#bf5af2", "gap": "#ffd60a"}


def make_texture(key: str) -> QImage:
    """Einfache, gezeichnete Materialoberfläche für die Vorschau."""
    rnd = random.Random(7)
    img = QImage(512, 512, QImage.Format.Format_RGB32)
    img.fill(QColor(*engine.MATERIALS[key]["base"]))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if key == "wood":
        for _ in range(150):
            y, amp, phase = rnd.uniform(0, 512), rnd.uniform(1, 7), rnd.uniform(0, 6.28)
            waves = rnd.choice((1, 2, 3))
            path = QPainterPath()
            for x in range(0, 513, 16):
                yy = y + amp * math.sin(phase + x / 512 * 2 * math.pi * waves)
                path.lineTo(x, yy) if x else path.moveTo(x, yy)
            p.setPen(QPen(QColor(96, 54, 22, rnd.randint(10, 44)), rnd.uniform(0.6, 2.4)))
            p.drawPath(path)
    elif key == "slate":
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(5000):
            v = rnd.choice((0, 255))
            p.setBrush(QColor(v, v, v, rnd.randint(5, 22)))
            r = rnd.uniform(0.5, 2.6)
            p.drawEllipse(QPointF(rnd.uniform(0, 512), rnd.uniform(0, 512)), r, r * rnd.uniform(0.5, 1))
        for _ in range(40):
            x, y = rnd.uniform(0, 512), rnd.uniform(0, 512)
            p.setPen(QPen(QColor(255, 255, 255, rnd.randint(5, 14)), rnd.uniform(0.5, 1.5)))
            p.drawLine(QPointF(x, y), QPointF(x + rnd.uniform(40, 160), y + rnd.uniform(-12, 12)))
    elif key == "leather":
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(300):
            p.setBrush(QColor(255, 220, 180, rnd.randint(4, 12)))
            r = rnd.uniform(4, 14)
            p.drawEllipse(QPointF(rnd.uniform(0, 512), rnd.uniform(0, 512)), r, r)
        for _ in range(4500):
            p.setBrush(QColor(40, 20, 8, rnd.randint(14, 42)))
            r = rnd.uniform(0.6, 1.8)
            p.drawEllipse(QPointF(rnd.uniform(0, 512), rnd.uniform(0, 512)), r, r)
    else:  # Acryl: glatte Fläche mit Lichtstreifen
        for i in range(-512, 512, 128):
            p.setPen(QPen(QColor(255, 255, 255, 38), 26))
            p.drawLine(QPointF(i, 512), QPointF(i + 512, 0))
    p.end()
    return img


class Canvas(QWidget):
    """Vorschau mit Zoom, Verschieben, Vergleichs-Schieber und den Bearbeitungswerkzeugen."""

    zoomChanged = Signal(float)
    fileDropped = Signal(str)
    opAdded = Signal(object)        # neuer Bearbeitungsschritt (siehe engine.apply_ops)
    colorPicked = Signal(str)
    moved = Signal(float, float)    # Auswahl verschoben, in Bildpixeln
    keyPressed = Signal(int)
    regionDrawn = Signal(float, float, float, float)
    guidesChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 320)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.bg = QColor("#2b2d31")
        self.mode = "svg"
        self.zoom = 1.0
        self.off = QPointF(0, 0)
        self.split = 0.5
        self.busy = False
        self._orig: QImage | None = None
        self._prepared: QImage | None = None
        self.layers: dict[str, list] = {}  # Name -> [Renderer, Rand, Bild, Ansicht]
        self._drag = None
        self._user_moved = False
        self.tool = "pan"
        self.brush = 30.0            # Radius in Bildpixeln
        self.wand_tolerance = 24
        self.wand_contiguous = True
        self.pending: list = []      # gemalte Striche, die der Trace noch nicht kennt
        self._mask: QImage | None = None
        self.material: str | None = None
        self._textures: dict[str, QBrush] = {}
        self.selection: list[QPainterPath] = []
        self.sel_scale = 1.0         # Trace-Einheiten je Bildpixel
        self._move = QPointF(0, 0)
        self.markers: list[tuple[float, float, str]] = []
        self.crop: QRectF | None = None
        self.pick_element = None     # Rückruf (x, y, additiv) -> getroffen?
        # Knoten-Werkzeug: Rückrufe in Bildpixeln; `nodes` beschreibt, was zu zeichnen ist
        self.node_press = None       # (x, y, Fangradius) -> etwas gegriffen?
        self.node_drag = None        # (x, y)
        self.node_release = None     # ()
        self.node_insert = None      # (x, y, Fangradius)
        self.nodes: dict | None = None
        # Lineale, Raster, Hilfslinien
        self.px_per_mm = 0.0         # Bildpixel je Millimeter (0 = unbekannt, Lineale in Pixeln)
        self.show_rulers = False
        self.show_grid = False
        self.grid_mm = 10.0
        self.snap = False
        self.guides: list[list] = []  # [Achse „h“/„v“, Position in Bildpixeln]
        self.measure: tuple | None = None
        self.regions: list[QRectF] = []
        self.region_active = -1
        self._hover: QPointF | None = None
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(70)
        self._render_timer.timeout.connect(self._render_cache)

        tile = QPixmap(20, 20)
        tile.fill(QColor("#ffffff"))
        tp = QPainter(tile)
        tp.fillRect(0, 0, 10, 10, QColor("#d9d9d9"))
        tp.fillRect(10, 10, 10, 10, QColor("#d9d9d9"))
        tp.end()
        self._checker = QBrush(tile)

    # --- Inhalt
    def set_original(self, img: QImage | None):
        self.layers.clear()
        self.markers = []
        self.selection = []
        self.set_base(img, True)

    def set_base(self, img: QImage | None, refit: bool):
        """Bild nach Zuschnitt/Drehung. Alles, was sich auf die alte Geometrie bezog, entfällt."""
        self._orig = img
        self._prepared = None
        self._mask = None
        self.pending = []
        self.crop = None
        self.markers = []
        if refit:
            self.layers.clear()
            self._user_moved = False
            self.fit()
        else:
            self.update()

    def set_prepared(self, img: QImage | None):
        self._prepared = img
        self.update()

    def set_svg(self, data: bytes | None, margin: float = 0.0, name: str = "main"):
        if data is None:
            self.layers.pop(name, None)
            self.update()
            return
        r = QSvgRenderer()
        if hasattr(QSvgRenderer, "setOptions") and hasattr(QSvgRenderer, "Option"):
            try:  # Größenlimits für sehr detailreiche Ergebnisse aufheben
                r.setOptions(QSvgRenderer.Option.AssumeTrustedSource)
            except Exception:
                pass
        r.load(QByteArray(data))
        if not r.isValid():
            self.layers.pop(name, None)
            self.update()
            return
        self.layers[name] = [r, margin, None, None]
        self._render_layer(self.layers[name])
        self.update()

    def set_mask(self, img: QImage | None):
        """Radiermaske aus dem Trace-Prozess; damit sind alle gemalten Striche berücksichtigt."""
        self.pending = []
        if img is None:
            self._mask = None
        else:
            tint = QImage(img.size(), QImage.Format.Format_ARGB32_Premultiplied)
            tint.fill(QColor("#ff2d87"))
            tint.setAlphaChannel(img)
            self._mask = tint
        self.update()

    def set_mode(self, mode: str):
        self.mode = mode
        self.update()

    def set_busy(self, busy: bool):
        if busy != self.busy:
            self.busy = busy
            self.update()

    def set_tool(self, tool: str):
        self.tool = tool
        if tool != "crop":
            self.crop = None
        if tool != "measure":
            self.measure = None
        self._set_cursor()
        self.update()

    def set_selection(self, paths: list, scale: float):
        self.selection = paths
        self.sel_scale = scale
        self.update()

    def set_markers(self, markers: list):
        self.markers = markers
        self.update()

    # --- Ansicht
    def _img_size(self):
        return (self._orig.width(), self._orig.height()) if self._orig else (1, 1)

    def fit(self):
        if not self._orig:
            self.update()
            return
        w, h = self._img_size()
        margin = 24
        self.zoom = max(0.01, min((self.width() - 2 * margin) / w, (self.height() - 2 * margin) / h))
        self.off = QPointF((self.width() - w * self.zoom) / 2, (self.height() - h * self.zoom) / 2)
        self._user_moved = False
        self._view_changed()

    def set_zoom(self, zoom: float, anchor: QPointF | None = None):
        if not self._orig:
            return
        anchor = anchor or QPointF(self.width() / 2, self.height() / 2)
        zoom = max(0.02, min(64.0, zoom))
        img_pt = (anchor - self.off) / self.zoom
        self.zoom = zoom
        self.off = anchor - img_pt * zoom
        self._user_moved = True
        self._view_changed()

    def _view_changed(self):
        self.zoomChanged.emit(self.zoom)
        self._render_timer.start()
        self.update()

    def _view(self):
        return (self.zoom, self.off.x(), self.off.y(), self.width(), self.height())

    def _render_layer(self, layer: list):
        if not self._orig or self.width() < 2:
            layer[2] = None
            return
        dpr = self.devicePixelRatioF()
        img = QImage(int(self.width() * dpr), int(self.height() * dpr),
                     QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(self.off)
        p.scale(self.zoom, self.zoom)
        w, h = self._img_size()
        m = layer[1]
        layer[0].render(p, QRectF(-m, -m, w + 2 * m, h + 2 * m))
        p.end()
        layer[2], layer[3] = img, self._view()

    def _render_cache(self):
        for layer in self.layers.values():
            self._render_layer(layer)
        self.update()

    def _sides(self):
        """Ebenen links/rechts des Schiebers im A/B-Vergleich."""
        return "a", ("b" if "b" in self.layers else "main")

    # --- Zeichnen
    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), self.bg)
        if not self._orig:
            p.setPen(QColor("#b9bbbe" if self.bg.lightness() < 128 else "#55585e"))
            f = p.font()
            f.setPointSize(16)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "Bild hierher ziehen\noder mit ⌘O öffnen")
            return

        w, h = self._img_size()
        mode = self.mode
        if mode == "ab":
            shown = [n for n in self._sides() if n in self.layers]
        elif mode in ("svg", "split", "outline"):
            shown = ["main"] if "main" in self.layers else []
        else:
            shown = []
        m = max((self.layers[n][1] for n in shown), default=0.0)
        target = QRectF(self.off.x() - m * self.zoom, self.off.y() - m * self.zoom,
                        (w + 2 * m) * self.zoom, (h + 2 * m) * self.zoom)
        if self.material and mode in ("svg", "split"):
            p.save()
            p.translate(self.off)
            p.scale(self.zoom, self.zoom)
            brush = self._texture(self.material)
            s = max(1.0, max(w, h) / 1024)
            brush.setTransform(QTransform.fromScale(s, s))
            p.fillRect(QRectF(-m, -m, w + 2 * m, h + 2 * m), brush)
            p.restore()
        else:
            p.fillRect(target, self._checker)
        split_x = self.width() * self.split

        if mode == "orig":
            self._paint_image(p, self._orig)
        elif mode == "prepared":
            self._paint_image(p, self._prepared or self._orig)
        elif mode in ("split", "ab"):
            left, right = self._sides()
            p.save()
            p.setClipRect(QRectF(0, 0, split_x, self.height()))
            if mode == "split":
                self._paint_image(p, self._orig)
            else:
                self._paint_svg(p, left)
            p.restore()
            p.save()
            p.setClipRect(QRectF(split_x, 0, self.width() - split_x, self.height()))
            self._paint_svg(p, right if mode == "ab" else "main")
            p.restore()
            p.setPen(QPen(QColor("#ffffff"), 2))
            p.drawLine(QPointF(split_x, 0), QPointF(split_x, self.height()))
            p.setPen(QPen(QColor("#2b2d31"), 1))
            p.setBrush(QColor("#ffffff"))
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.drawRoundedRect(QRectF(split_x - 7, self.height() / 2 - 22, 14, 44), 7, 7)
            if mode == "split":
                names = ("Original", "SVG")
            else:
                names = ("A" if "a" in self.layers else "A (noch nicht gemerkt)",
                         "B" if right == "b" else "Aktuell")
            self._tag(p, names[0], split_x - 10, right=True)
            self._tag(p, names[1], split_x + 10, right=False)
        else:
            self._paint_svg(p, "main")

        if self.tool in PAINT_TOOLS:
            self._paint_edits(p)
        if self.show_grid:
            self._paint_grid(p)
        if self.regions:
            self._paint_regions(p)
        if self.tool == "select" and self.selection:
            self._paint_selection(p)
        if self.tool == "node" and self.nodes:
            self._paint_nodes(p)
        if self.tool in ("crop", "region") and self.crop is not None:
            self._paint_crop(p)
        if self.markers:
            self._paint_markers(p)
        if self.guides:
            self._paint_guides(p)
        if self.measure is not None:
            self._paint_measure(p)
        if self.show_rulers:
            self._paint_rulers(p)
        if self.busy:
            self._pill(p, "Trace läuft …", 12, 12)

    def _texture(self, key: str) -> QBrush:
        if key not in self._textures:
            self._textures[key] = QBrush(QPixmap.fromImage(make_texture(key)))
        return self._textures[key]

    def _paint_edits(self, p: QPainter):
        w, h = self._img_size()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(self.off)
        p.scale(self.zoom, self.zoom)
        p.setOpacity(0.4)
        if self._mask is not None:
            p.drawImage(QRectF(0, 0, w, h), self._mask)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for kind, radius, pts in self.pending:
            color = QColor("#ff2d87" if kind == "erase" else "#30d158")
            p.setPen(QPen(color, 2 * radius, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if len(pts) == 1:
                p.drawPoint(QPointF(*pts[0]))
            else:
                p.drawPolyline([QPointF(x, y) for x, y in pts])
        p.restore()
        if self._hover is not None and self.tool in ("erase", "restore"):
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = self.brush * self.zoom
            p.setPen(QPen(QColor("#000000"), 3))
            p.drawEllipse(self._hover, r, r)
            p.setPen(QPen(QColor("#ffffff" if self.tool == "erase" else "#30d158"), 1.5))
            p.drawEllipse(self._hover, r, r)

    def _paint_selection(self, p: QPainter):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(self.off + self._move * self.zoom)
        p.scale(self.zoom / self.sel_scale, self.zoom / self.sel_scale)
        p.setBrush(QColor(10, 132, 255, 50))
        for pen in (QPen(QColor("#ffffff"), 3), QPen(QColor("#0a84ff"), 1.5, Qt.PenStyle.DashLine)):
            pen.setCosmetic(True)
            p.setPen(pen)
            for path in self.selection:
                p.drawPath(path)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.restore()

    def _paint_crop(self, p: QPainter):
        r = QRectF(self.off + self.crop.topLeft() * self.zoom, self.crop.size() * self.zoom)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        hole = QPainterPath()
        hole.addRect(r)
        p.fillPath(shade.subtracted(hole), QColor(0, 0, 0, 130))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#ffffff"), 1.5, Qt.PenStyle.DashLine))
        p.drawRect(r)
        if self._drag is None and self.tool == "crop":
            self._pill(p, f"{round(self.crop.width())} × {round(self.crop.height())} px  ·  "
                          "Enter = zuschneiden  ·  Esc = verwerfen", r.left() + 8, r.top() + 8)

    # --- Lineale, Raster, Hilfslinien, Messen
    def _unit(self) -> tuple[float, str]:
        """(Bildpixel je Einheit, Einheit)."""
        return (self.px_per_mm, "mm") if self.px_per_mm > 0 else (1.0, "px")

    def _tick_step(self, min_px: float = 60.0) -> float:
        """Schrittweite in Einheiten, sodass zwei Beschriftungen mindestens `min_px` auseinanderliegen."""
        per, _ = self._unit()
        raw = min_px / max(1e-9, per * self.zoom)
        mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
        for f in (1, 2, 5, 10):
            if f * mag >= raw:
                return f * mag
        return 10 * mag

    def _grid_step(self) -> float:
        """Rasterweite in Bildpixeln (bei kleinem Zoom vergröbert)."""
        per, unit = self._unit()
        step = (self.grid_mm if unit == "mm" else 50.0) * per
        while step * self.zoom < 8:
            step *= 5
        return step

    def _paint_grid(self, p: QPainter):
        w, h = self._img_size()
        step = self._grid_step()
        if step <= 0:
            return
        p.save()
        pen = QPen(QColor(120, 160, 255, 90), 1)
        p.setPen(pen)
        left, top = self.off.x(), self.off.y()
        x = 0.0
        while x <= w + 1e-6:
            sx = left + x * self.zoom
            if 0 <= sx <= self.width():
                p.drawLine(QPointF(sx, max(0.0, top)), QPointF(sx, min(float(self.height()), top + h * self.zoom)))
            x += step
        y = 0.0
        while y <= h + 1e-6:
            sy = top + y * self.zoom
            if 0 <= sy <= self.height():
                p.drawLine(QPointF(max(0.0, left), sy), QPointF(min(float(self.width()), left + w * self.zoom), sy))
            y += step
        p.restore()

    def _paint_guides(self, p: QPainter):
        p.save()
        p.setPen(QPen(QColor("#00c8ff"), 1))
        for axis, pos in self.guides:
            if axis == "v":
                x = self.off.x() + pos * self.zoom
                p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            else:
                y = self.off.y() + pos * self.zoom
                p.drawLine(QPointF(0, y), QPointF(self.width(), y))
        p.restore()

    def _paint_rulers(self, p: QPainter):
        per, unit = self._unit()
        step = self._tick_step()
        p.save()
        dark = self.palette().window().color().lightness() < 128
        back = QColor("#2f3136" if dark else "#f1f1f3")
        ink = QColor("#c9cbcf" if dark else "#3c3d40")
        p.fillRect(QRectF(0, 0, self.width(), RULER), back)
        p.fillRect(QRectF(0, 0, RULER, self.height()), back)
        f = p.font()
        f.setPixelSize(10)
        p.setFont(f)
        p.setPen(QPen(ink, 1))
        for horizontal in (True, False):
            origin = self.off.x() if horizontal else self.off.y()
            length = self.width() if horizontal else self.height()
            first = math.floor((RULER - origin) / (per * self.zoom) / step) * step
            v = first
            while True:
                pos = origin + v * per * self.zoom
                if pos > length:
                    break
                if pos >= RULER:
                    label = f"{v:g}"
                    if horizontal:
                        p.drawLine(QPointF(pos, RULER - 8), QPointF(pos, RULER))
                        p.drawText(QPointF(pos + 3, RULER - 9), label)
                    else:
                        p.drawLine(QPointF(RULER - 8, pos), QPointF(RULER, pos))
                        p.save()
                        p.translate(RULER - 10, pos - 3)
                        p.rotate(-90)
                        p.drawText(QPointF(0, 0), label)
                        p.restore()
                for sub in range(1, 5):  # kleine Teilstriche
                    q = origin + (v + sub * step / 5) * per * self.zoom
                    if RULER <= q <= length:
                        if horizontal:
                            p.drawLine(QPointF(q, RULER - 4), QPointF(q, RULER))
                        else:
                            p.drawLine(QPointF(RULER - 4, q), QPointF(RULER, q))
                v += step
        p.fillRect(QRectF(0, 0, RULER, RULER), back)
        p.drawText(QRectF(0, 0, RULER, RULER), Qt.AlignmentFlag.AlignCenter, unit)
        if self._hover is not None:  # Mausposition
            p.setPen(QPen(QColor("#ff453a"), 1))
            p.drawLine(QPointF(self._hover.x(), 0), QPointF(self._hover.x(), RULER))
            p.drawLine(QPointF(0, self._hover.y()), QPointF(RULER, self._hover.y()))
        p.restore()

    def _paint_measure(self, p: QPainter):
        a, b = self.measure
        pa, pb = self.off + QPointF(*a) * self.zoom, self.off + QPointF(*b) * self.zoom
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for pen in (QPen(QColor("#000000"), 3.5), QPen(QColor("#ffd60a"), 1.5)):
            p.setPen(pen)
            p.drawLine(pa, pb)
            for c in (pa, pb):
                p.drawEllipse(c, 4, 4)
        p.restore()
        self._pill(p, self.measure_text(), (pa.x() + pb.x()) / 2 + 10, (pa.y() + pb.y()) / 2 + 10)

    def measure_text(self) -> str:
        if self.measure is None:
            return ""
        (ax, ay), (bx, by) = self.measure
        dist = math.hypot(bx - ax, by - ay)
        angle = math.degrees(math.atan2(-(by - ay), bx - ax)) % 360
        text = f"{dist:.1f} px"
        if self.px_per_mm > 0:
            text = f"{dist / self.px_per_mm:.2f} mm  ·  " + text
        return (text + f"  ·  {angle:.1f}°").replace(".", ",")

    def _paint_regions(self, p: QPainter):
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        for n, r in enumerate(self.regions):
            rect = QRectF(self.off + r.topLeft() * self.zoom, r.size() * self.zoom)
            active = n == self.region_active
            p.setPen(QPen(QColor("#000000"), 3))
            p.drawRect(rect)
            p.setPen(QPen(QColor("#ff9f0a"), 2 if active else 1.5, Qt.PenStyle.SolidLine if active else Qt.PenStyle.DashLine))
            p.drawRect(rect)
            self._pill(p, f"Bereich {n + 1}", rect.left() + 6, rect.top() + 6)
        p.restore()

    def _paint_nodes(self, p: QPainter):
        nd = self.nodes
        k = self.zoom / nd["scale"]  # Schirm-Pixel je Trace-Einheit
        dx, dy = nd["offset"]
        to = lambda x, y: QPointF(self.off.x() + (x + dx) * k, self.off.y() + (y + dy) * k)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.save()
        p.translate(self.off)
        p.scale(k, k)
        p.translate(dx, dy)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for pen in (QPen(QColor("#ffffff"), 3), QPen(QColor("#0a84ff"), 1.5)):
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawPath(nd["outline"])
        p.restore()
        view = QRectF(self.rect()).adjusted(-8, -8, 8, 8)
        p.setPen(QPen(QColor("#0a84ff"), 1))
        for ax, ay, hx, hy in nd["handles"]:
            p.drawLine(to(ax, ay), to(hx, hy))
        p.setBrush(QColor("#ffffff"))
        for ax, ay, hx, hy in nd["handles"]:
            p.drawEllipse(to(hx, hy), 4, 4)
        active = nd.get("active")
        for n, (x, y) in enumerate(nd["anchors"]):
            c = to(x, y)
            if not view.contains(c):
                continue
            p.setPen(QPen(QColor("#0a84ff"), 1.5))
            p.setBrush(QColor("#0a84ff") if n == active else QColor("#ffffff"))
            p.drawRect(QRectF(c.x() - 3.5, c.y() - 3.5, 7, 7))
        p.restore()

    def snap_point(self, x: float, y: float) -> tuple[float, float]:
        """Rastet einen Punkt (Bildpixel) an Hilfslinien und – wenn sichtbar – am Raster ein."""
        if not self.snap:
            return x, y
        reach = 7 / self.zoom
        best = {"v": (reach, x), "h": (reach, y)}
        for axis, pos in self.guides:
            v = x if axis == "v" else y
            if abs(pos - v) < best[axis][0]:
                best[axis] = (abs(pos - v), pos)
        if self.show_grid:
            step = self._grid_step()
            for axis, v in (("v", x), ("h", y)):
                g = round(v / step) * step
                if abs(g - v) < best[axis][0]:
                    best[axis] = (abs(g - v), g)
        return best["v"][1], best["h"][1]

    def _guide_at(self, pos) -> int:
        for n, (axis, g) in enumerate(self.guides):
            s = (self.off.x() if axis == "v" else self.off.y()) + g * self.zoom
            if abs((pos.x() if axis == "v" else pos.y()) - s) <= 4:
                return n
        return -1

    def _paint_markers(self, p: QPainter):
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        view = QRectF(self.rect()).adjusted(-10, -10, 10, 10)
        for x, y, kind in self.markers:
            c = self.off + QPointF(x, y) * self.zoom
            if not view.contains(c):
                continue
            p.setPen(QPen(QColor("#ffffff"), 4))
            p.drawEllipse(c, 7, 7)
            p.setPen(QPen(QColor(MARK_COLORS[kind]), 2))
            p.drawEllipse(c, 7, 7)

    def _to_image(self, pos: QPointF) -> tuple[float, float]:
        pt = (pos - self.off) / self.zoom
        return (round(pt.x(), 1), round(pt.y(), 1))

    def _inside(self, pt) -> bool:
        w, h = self._img_size()
        return 0 <= pt[0] < w and 0 <= pt[1] < h

    def _paint_image(self, p: QPainter, img: QImage):
        w, h = self._img_size()
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.zoom < 2)
        p.translate(self.off)
        p.scale(self.zoom, self.zoom)
        p.drawImage(QRectF(0, 0, w, h), img)
        p.restore()

    def _paint_svg(self, p: QPainter, name: str):
        layer = self.layers.get(name)
        if layer is None or layer[2] is None:
            return
        cache, view = layer[2], layer[3]
        if view == self._view():
            p.drawImage(0, 0, cache)
            return
        cz, cx, cy = view[:3]
        k = self.zoom / cz
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.translate(self.off - QPointF(cx, cy) * k)
        p.scale(k, k)
        p.drawImage(0, 0, cache)
        p.restore()

    def _pill(self, p: QPainter, text: str, x: float, y: float):
        fm = p.fontMetrics()
        rect = QRectF(x, y, fm.horizontalAdvance(text) + 20, fm.height() + 10)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        p.setPen(QColor("#ffffff"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _tag(self, p: QPainter, text: str, x: float, right: bool):
        width = p.fontMetrics().horizontalAdvance(text) + 20
        self._pill(p, text, x - width if right else x, self.height() - 40)

    # --- Eingabe
    def resizeEvent(self, _):
        if self._orig and not self._user_moved:
            self.fit()
        else:
            self._render_timer.start()

    def _near_split(self, pos) -> bool:
        return self.mode in ("split", "ab") and abs(pos.x() - self.width() * self.split) < 10

    def _set_cursor(self, pos=None):
        if pos is not None and self._near_split(pos):
            shape = Qt.CursorShape.SplitHCursor
        elif not self._orig:
            shape = Qt.CursorShape.ArrowCursor
        elif pos is not None and self.show_rulers and (pos.x() < RULER or pos.y() < RULER):
            shape = Qt.CursorShape.ArrowCursor
        elif pos is not None and self.tool in ("pan", "select") and self._guide_at(pos) >= 0:
            shape = (Qt.CursorShape.SplitHCursor if self.guides[self._guide_at(pos)][0] == "v"
                     else Qt.CursorShape.SplitVCursor)
        elif self.tool == "pan":
            shape = Qt.CursorShape.OpenHandCursor
        elif self.tool in ("select", "node"):
            shape = Qt.CursorShape.ArrowCursor
        else:
            shape = Qt.CursorShape.CrossCursor
        self.setCursor(shape)

    def _clamped(self, pos: QPointF) -> QPointF:
        w, h = self._img_size()
        pt = (pos - self.off) / self.zoom
        return QPointF(max(0.0, min(float(w), pt.x())), max(0.0, min(float(h), pt.y())))

    def mousePressEvent(self, e):
        if not self._orig:
            return
        pos = e.position()
        left = e.button() == Qt.MouseButton.LeftButton
        mods = e.modifiers()
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        pt = self._to_image(pos)
        tool = "pan" if alt or not left else self.tool
        if left and self.show_rulers and (pos.y() < RULER or pos.x() < RULER):
            axis = "h" if pos.y() < RULER else "v"  # aus dem Lineal eine Hilfslinie ziehen
            self.guides.append([axis, pt[1] if axis == "h" else pt[0]])
            self._drag = ("guide", pos, len(self.guides) - 1)
        elif left and tool in ("pan", "select") and self._guide_at(pos) >= 0:
            self._drag = ("guide", pos, self._guide_at(pos))
        elif left and self._near_split(pos):
            self._drag = ("split", pos)
        elif tool == "measure":
            start = self.snap_point(*pt)
            self.measure = (start, start)
            self._drag = ("measure", pos)
            self.update()
        elif tool == "node":
            if self.node_press is not None and self.node_press(pt[0], pt[1], 7 / self.zoom):
                self._drag = ("node", pos)
            elif self.pick_element is not None and self.pick_element(pt[0], pt[1], False):
                self._drag = None
            else:
                self._drag = ("pan", pos)
            self.update()
        elif tool == "region":
            start = self._clamped(pos)
            self.crop = QRectF(start, start)
            self._drag = ("crop", pos, start)
        elif tool in ("erase", "restore"):
            self.pending.append((tool, self.brush, [pt]))
            self._drag = ("paint", pos)
            self.update()
        elif tool == "wand":
            if self._inside(pt):
                self.opAdded.emit(("wand", int(pt[0]), int(pt[1]), int(self.wand_tolerance),
                                   bool(self.wand_contiguous), shift))
        elif tool == "pick":
            if self._inside(pt):
                self.colorPicked.emit(self._orig.pixelColor(int(pt[0]), int(pt[1])).name().upper())
        elif tool == "select" and self.pick_element is not None:
            if self.pick_element(pt[0], pt[1], shift):
                self._drag = ("move", pos, pos)
            else:
                self._drag = ("pan", pos)
        elif tool == "crop":
            start = self._clamped(pos)
            self.crop = QRectF(start, start)
            self._drag = ("crop", pos, start)
        elif left or e.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._drag = ("pan", pos)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        pos = e.position()
        self._hover = pos
        if self._drag is None:
            self._set_cursor(pos)
            if self.tool in ("erase", "restore") or self.show_rulers:
                self.update()
            return
        kind, last = self._drag[0], self._drag[1]
        if kind == "paint":
            pt = self._to_image(pos)
            pts = self.pending[-1][2]
            if abs(pt[0] - pts[-1][0]) + abs(pt[1] - pts[-1][1]) >= max(1.0, self.brush / 6):
                pts.append(pt)
            self.update()
        elif kind == "split":
            self.split = max(0.02, min(0.98, pos.x() / max(1, self.width())))
            self.update()
        elif kind == "move":
            self._move = (pos - self._drag[2]) / self.zoom
            if self.snap and self.selection:  # linke obere Ecke der Auswahl einrasten
                box = self.selection[0].boundingRect()
                for path in self.selection[1:]:
                    box = box.united(path.boundingRect())
                x0, y0 = box.left() / self.sel_scale, box.top() / self.sel_scale
                sx, sy = self.snap_point(x0 + self._move.x(), y0 + self._move.y())
                self._move = QPointF(sx - x0, sy - y0)
            self.update()
        elif kind == "guide":
            n = self._drag[2]
            pt = self._to_image(pos)
            self.guides[n][1] = pt[1] if self.guides[n][0] == "h" else pt[0]
            self.update()
        elif kind == "measure":
            self.measure = (self.measure[0], self.snap_point(*self._to_image(pos)))
            self.update()
        elif kind == "node":
            if self.node_drag is not None:
                self.node_drag(*self.snap_point(*self._to_image(pos)))
            self.update()
        elif kind == "crop":
            self.crop = QRectF(self._drag[2], self._clamped(pos)).normalized()
            self.update()
        else:
            self.off += pos - last
            self._user_moved = True
            self._view_changed()
        self._drag = (kind, pos) + tuple(self._drag[2:])

    def mouseReleaseEvent(self, e):
        drag, self._drag = self._drag, None
        if drag is not None:
            if drag[0] == "paint":
                kind, radius, pts = self.pending[-1]
                self.opAdded.emit((kind, float(radius), tuple(pts)))
            elif drag[0] == "move":
                delta, self._move = self._move, QPointF(0, 0)
                if abs(delta.x()) + abs(delta.y()) > 0.5 / self.zoom:
                    self.moved.emit(delta.x(), delta.y())
            elif drag[0] == "crop":
                if self.crop.width() < 4 or self.crop.height() < 4:
                    self.crop = None
                elif self.tool == "region":
                    r, self.crop = self.crop, None
                    self.regionDrawn.emit(r.left(), r.top(), r.right(), r.bottom())
                self.setFocus()
            elif drag[0] == "guide":
                pos = e.position()
                axis = self.guides[drag[2]][0]
                if (pos.y() < RULER if axis == "h" else pos.x() < RULER) and self.show_rulers:
                    del self.guides[drag[2]]  # zurück ins Lineal gezogen: löschen
                self.guidesChanged.emit()
            elif drag[0] == "node":
                if self.node_release is not None:
                    self.node_release()
            elif drag[0] == "measure":
                self.setFocus()
        self.mouseMoveEvent(e)
        self.update()

    def apply_crop(self):
        if self.crop is None:
            return
        r, self.crop = self.crop, None
        self.opAdded.emit(("crop", round(r.left()), round(r.top()), round(r.right()), round(r.bottom())))

    def keyPressEvent(self, e):
        key = e.key()
        if self.crop is not None and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.apply_crop()
        elif self.crop is not None and key == Qt.Key.Key_Escape:
            self.crop = None
            self.update()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_Escape):
            self.keyPressed.emit(key)
        else:
            super().keyPressEvent(e)

    def leaveEvent(self, _):
        self._hover = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        if self.tool == "pan":
            self.fit()
        elif self.tool == "crop":
            self.apply_crop()
        elif self.tool == "node" and self.node_insert is not None:
            pt = self._to_image(e.position())
            self.node_insert(pt[0], pt[1], 8 / self.zoom)

    def wheelEvent(self, e):
        if not self._orig:
            return
        pixel = e.pixelDelta()
        if not pixel.isNull() and not (e.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.off += QPointF(pixel)  # Trackpad: verschieben
            self._user_moved = True
            self._view_changed()
        else:
            delta = e.angleDelta().y() or pixel.y() * 4
            self.set_zoom(self.zoom * (1.0018 ** delta), e.position())

    def event(self, e):
        if e.type() == QEvent.Type.NativeGesture and self._orig:
            if e.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.set_zoom(self.zoom * (1 + e.value()), self.mapFromGlobal(QCursor.pos()).toPointF())
                return True
        return super().event(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            path = url.toLocalFile()
            if os.path.splitext(path)[1].lower() in OPEN_EXT:
                self.fileDropped.emit(path)
                return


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


# ------------------------------------------------------------- Hauptfenster

TOOLBAR_STYLE = """
QToolBar { spacing: 2px; padding: 3px 6px; }
QToolButton { font-size: %dpx; padding: 5px 10px; border-radius: 6px; color: palette(window-text); }
QToolButton:hover { background: rgba(128, 128, 128, 0.22); }
QToolButton:checked { background: palette(highlight); color: palette(highlighted-text); font-weight: 600; }
QToolButton:disabled { color: rgba(128, 128, 128, 0.7); }
"""

TOOL_HINTS = {
    "pan": "Ansicht verschieben. In jedem Werkzeug geht das auch mit ⌥ + Ziehen oder zwei Fingern.",
    "erase": "Bereiche übermalen, die nicht in die SVG sollen – z. B. Schrift oder Signatur.",
    "restore": "Radiertes wieder hervorholen: übermalte Stellen werden wiederhergestellt.",
    "wand": "Klick entfernt die Farbfläche unter dem Zeiger. ⇧ + Klick holt sie zurück.",
    "pick": "Klick ins Bild legt die Hintergrundfarbe fest.",
    "select": "Fläche anklicken (⇧ für mehrere), ziehen zum Verschieben, ⌫ löscht. Bei einem neuen "
              "Trace werden die Änderungen übernommen, soweit sich die Flächen wiederfinden lassen.",
    "crop": "Rechteck aufziehen, mit Enter oder Doppelklick zuschneiden.",
    "node": "Fläche anklicken, dann Knoten oder Anfasser ziehen. Doppelklick auf die Kontur fügt einen "
            "Knoten ein, ⌫ löscht den ausgewählten.",
    "measure": "Strecke aufziehen: zeigt Länge und Winkel. Die Millimeter ergeben sich aus der Motivbreite.",
    "region": "Rechteck aufziehen: Der Bereich behält die jetzigen Einstellungen, danach gelten die Regler "
              "für den Rest des Bildes.",
}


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


class BatchDialog(QDialog):
    """Wendet die aktuellen Einstellungen nacheinander auf mehrere Bilder an."""

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Stapelverarbeitung")
        self.resize(560, 460)
        lay = QVBoxLayout(self)
        info = QLabel("Alle Bilder werden mit den aktuellen Reglern vektorisiert; ausgeblendete und "
                      "umgefärbte Farben gelten ebenfalls. Radierungen, Zuschnitt und bearbeitete "
                      "Flächen gehören zum einzelnen Bild und werden nicht übertragen.")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.files = QListWidget()
        self.files.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        lay.addWidget(self.files, 1)
        row = QHBoxLayout()
        for text, slot in (("Bilder hinzufügen …", self.add_files), ("Ordner hinzufügen …", self.add_folder),
                           ("Entfernen", self.remove_selected)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Zielordner"))
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("leer = jeweils neben dem Bild")
        row.addWidget(self.out_edit, 1)
        b = QPushButton("Wählen …")
        b.setAutoDefault(False)
        b.clicked.connect(self.choose_out)
        row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Format"))
        self.format = QComboBox()
        for key, text in (("svg", "SVG"), ("dxf", "DXF"), ("both", "SVG und DXF")):
            self.format.addItem(text, key)
        row.addWidget(self.format)
        self.overwrite = QCheckBox("Vorhandene Dateien überschreiben")
        row.addWidget(self.overwrite, 1)
        lay.addLayout(row)
        box = QDialogButtonBox()
        self.start_button = box.addButton("Starten", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Schließen", QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.start)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self.client: TraceClient | None = None
        self.progress: QProgressDialog | None = None

    def _add(self, paths):
        known = {self.files.item(i).text() for i in range(self.files.count())}
        for path in paths:
            if path not in known and os.path.splitext(path)[1].lower() in IMAGE_EXT:
                self.files.addItem(path)

    def add_files(self):
        start = self.win.settings.value("last_dir", os.path.expanduser("~/Pictures"))
        paths, _ = QFileDialog.getOpenFileNames(self, "Bilder hinzufügen", start, IMAGE_FILTER)
        self._add(paths)

    def add_folder(self):
        start = self.win.settings.value("last_dir", os.path.expanduser("~/Pictures"))
        folder = QFileDialog.getExistingDirectory(self, "Ordner hinzufügen", start)
        if folder:
            self._add(sorted(os.path.join(folder, n) for n in os.listdir(folder)))

    def remove_selected(self):
        for item in self.files.selectedItems():
            self.files.takeItem(self.files.row(item))

    def choose_out(self):
        folder = QFileDialog.getExistingDirectory(self, "Zielordner", self.out_edit.text())
        if folder:
            self.out_edit.setText(folder)

    def start(self):
        self.queue = [self.files.item(i).text() for i in range(self.files.count())]
        if not self.queue:
            return
        self.outdir = self.out_edit.text().strip()
        if self.outdir and not os.path.isdir(self.outdir):
            QMessageBox.warning(self, APP_NAME, "Den Zielordner gibt es nicht.")
            return
        self.params = self.win.params()
        self.index = 0
        self.written: list[str] = []
        self.errors: list[str] = []
        self.client = TraceClient(self)
        self.client.finished.connect(self._done)
        self.client.failed.connect(self._failed)
        self.progress = QProgressDialog("", "Abbrechen", 0, len(self.queue), self)
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setMinimumDuration(0)
        self.progress.canceled.connect(self._finish)
        self._next()

    def _next(self):
        if self.client is None:
            return
        if self.index >= len(self.queue):
            self._finish()
            return
        path = self.queue[self.index]
        self.progress.setLabelText(f"{self.index + 1} von {len(self.queue)}:  {os.path.basename(path)}")
        self.progress.setValue(self.index)
        self.client.request(self.index, path, self.params, False, ())

    def _target(self, source: str, ext: str) -> str:
        folder = self.outdir or os.path.dirname(source)
        stem = os.path.splitext(os.path.basename(source))[0]
        path = os.path.join(folder, stem + ext)
        n = 2
        while os.path.exists(path) and not self.overwrite.isChecked():
            path = os.path.join(folder, f"{stem} ({n}){ext}")
            n += 1
        return path

    def _done(self, job_id, result, _extra):
        if self.client is None or job_id != self.index:
            return
        source = self.queue[self.index]
        win, fmt = self.win, self.format.currentData()
        try:
            if win.a_config.isChecked():
                engine.write_config(self._target(source, ".svg" if fmt != "dxf" else ".dxf"),
                                    self.params, source, win.hidden, win.recolor)
            if fmt in ("svg", "both"):
                path = self._target(source, ".svg")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(engine.build_svg(result, win.hidden, win.recolor))
                self.written.append(path)
            if fmt in ("dxf", "both"):
                path = self._target(source, ".dxf")
                with open(path, "w", encoding="ascii", errors="replace") as fh:
                    fh.write(engine.build_dxf(result, float(self.params["width_mm"]), win.hidden, win.recolor))
                self.written.append(path)
        except OSError as exc:
            self.errors.append(f"{os.path.basename(source)}: {exc}")
        self.index += 1
        self._next()

    def _failed(self, message):
        if self.client is None:
            return
        self.errors.append(f"{os.path.basename(self.queue[self.index])}: {message}")
        self.index += 1
        self._next()

    def _finish(self):
        if self.client is None:
            return
        client, self.client = self.client, None
        client.shutdown()
        cancelled = self.index < len(self.queue)
        self.progress.canceled.disconnect(self._finish)
        self.progress.close()
        text = f"{len(self.written)} Dateien geschrieben."
        if cancelled:
            text += f"\nAbgebrochen nach {self.index} von {len(self.queue)} Bildern."
        if self.errors:
            text += "\n\nFehler:\n" + "\n".join(self.errors[:12])
        QMessageBox.information(self, APP_NAME, text)

    def reject(self):
        self._finish() if self.client is not None else None
        super().reject()


# ------------------------------------------------------------------ KI-Bild

AI_URL = "https://api.openai.com/v1/images/edits"
AI_MODEL = "gpt-image-2.6-sunburst"
AI_KEYCHAIN = "SVGTracer-OpenAI"
AI_PROMPT = ("Zeichne dieses Objekt als saubere, flache Schwarz-Weiß-Vorlage für einen Laserschneider "
             "neu: exakte Frontalansicht ohne Perspektive, ohne Schatten und ohne Holzmaserung, reines "
             "Schwarz auf reinem Weiß, glatte geometrische Konturen wie in CAD gezeichnet. Alle "
             "Durchbrüche bleiben erhalten. Symmetrische Elemente exakt symmetrisch zeichnen.")


def ai_key() -> str:
    """API-Schlüssel aus dem macOS-Schlüsselbund, sonst aus der Umgebung."""
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", AI_KEYCHAIN, "-w"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return os.environ.get("OPENAI_API_KEY", "")


def ai_store_key(key: str) -> bool:
    try:
        return subprocess.run(["security", "add-generic-password", "-U", "-s", AI_KEYCHAIN,
                               "-a", "openai", "-w", key], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


AI_LOCAL_URL = "http://127.0.0.1:8080"
AI_LOCAL_PROMPT = ("Clean flat black and white laser cutting template of this object, exact front view "
                   "without perspective, no shadows, no wood grain, pure black shape on pure white "
                   "background, smooth geometric CAD-like contours, all cut-outs preserved, symmetric "
                   "elements drawn exactly symmetric.")


def ai_error_text(data, fallback: str) -> str:
    """Fehlermeldung aus einer Antwort im OpenAI- oder FastAPI-Format."""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err:
            return err
        detail = data.get("detail")
        if isinstance(detail, str) and detail:
            return detail
        if detail:
            return json.dumps(detail, ensure_ascii=False)[:400]
    return fallback or "unbekannte Antwort"


def ai_local_size(width: int, height: int, longest: int) -> str:
    """Bildgröße im Seitenverhältnis des Originals, beide Seiten durch 16 teilbar."""
    scale = longest / max(width, height, 1)
    w = max(256, int(round(width * scale / 16)) * 16)
    h = max(256, int(round(height * scale / 16)) * 16)
    return f"{w}x{h}"


class AIDialog(QDialog):
    """Lässt das Bild von einem Bildmodell neu zeichnen – bei OpenAI oder lokal über vMLX – und
    öffnet das Ergebnis als neues Ausgangsbild."""

    INFO = {
        "openai": "Das aktuelle Bild (mit Zuschnitt und Drehung) wird zusammen mit der Anweisung an "
                  "OpenAI gesendet. Das Ergebnis wird neben dem Original gespeichert und als neues "
                  "Bild geöffnet – das Original bleibt unverändert. Jede Anfrage wird über deinen "
                  "API-Schlüssel abgerechnet.",
        "local": "Das Bild wird auf diesem Mac von einem lokalen Bildmodell in vMLX gerechnet – nichts "
                 "verlässt den Rechner, es entstehen keine Kosten. In vMLX muss dafür ein Bildmodell "
                 "gestartet sein. Das Ergebnis wird neben dem Original gespeichert und geöffnet.",
    }

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        s = win.settings
        self.setWindowTitle("Bild mit KI bearbeiten")
        self.resize(660, 600)
        self.reply = None
        self.models_reply = None
        self.fallback = None  # zweiter Versuch über den anderen lokalen Endpunkt
        self.started = 0.0
        self.net = QNetworkAccessManager(self)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self._tick)
        lay = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel("Anbieter"))
        self.provider = QComboBox()
        self.provider.addItem("Lokal auf diesem Mac (vMLX)", "local")
        self.provider.addItem("OpenAI (Internet)", "openai")
        row.addWidget(self.provider, 1)
        lay.addLayout(row)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        lay.addWidget(QLabel("Anweisung"))
        self.prompts = {"openai": s.value("ai_prompt", AI_PROMPT) or AI_PROMPT,
                        "local": s.value("ai_local_prompt", AI_LOCAL_PROMPT) or AI_LOCAL_PROMPT}
        self.prompt = QPlainTextEdit()
        lay.addWidget(self.prompt, 1)

        # --- OpenAI
        self.openai_box = QWidget()
        form = QFormLayout(self.openai_box)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.model = QLineEdit(s.value("ai_model", AI_MODEL) or AI_MODEL)
        self.quality = QComboBox()
        for key, text in (("auto", "Automatisch"), ("low", "Niedrig (günstig)"), ("medium", "Mittel"), ("high", "Hoch")):
            self.quality.addItem(text, key)
        self.quality.setCurrentIndex(max(0, self.quality.findData(s.value("ai_quality", "auto"))))
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.has_key = bool(ai_key())
        self.key.setPlaceholderText("gespeichert – leer lassen, um ihn zu behalten" if self.has_key
                                    else "sk-… (wird im macOS-Schlüsselbund gespeichert)")
        form.addRow("Modell", self.model)
        form.addRow("Qualität", self.quality)
        form.addRow("API-Schlüssel", self.key)
        lay.addWidget(self.openai_box)

        # --- Lokal (vMLX)
        self.local_box = QWidget()
        form = QFormLayout(self.local_box)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.local_url = QLineEdit(s.value("ai_local_url", AI_LOCAL_URL) or AI_LOCAL_URL)
        self.local_url.setToolTip("Adresse des vMLX-Servers. Standard ist http://127.0.0.1:8080.")
        self.local_url.editingFinished.connect(self.load_models)
        self.local_model = QComboBox()
        self.local_model.setEditable(True)
        self.local_model.setEditText(s.value("ai_local_model", "") or "")
        refresh = QPushButton("Aktualisieren")
        refresh.setAutoDefault(False)
        refresh.clicked.connect(self.load_models)
        mrow = QHBoxLayout()
        mrow.addWidget(self.local_model, 1)
        mrow.addWidget(refresh)
        self.local_mode = QComboBox()
        self.local_mode.addItem("Bild als Vorlage nehmen und neu zeichnen", "image")
        self.local_mode.addItem("Nur aus der Anweisung erzeugen (ohne Bild)", "text")
        self.local_mode.setCurrentIndex(max(0, self.local_mode.findData(s.value("ai_local_mode", "image"))))
        self.local_mode.currentIndexChanged.connect(self._sync)
        self.strength = QSlider(Qt.Orientation.Horizontal)
        self.strength.setRange(10, 100)
        self.strength.setValue(int(s.value("ai_local_strength", 50) or 50))
        self.strength.setToolTip("Nur für Modelle ohne eigene Bearbeitungsfunktion (z. B. Z-Image Turbo): "
                                 "hoch bleibt nah am Foto, niedrig zeichnet freier nach der Anweisung.")
        self.strength_label = QLabel("")
        self.strength.valueChanged.connect(lambda v: self.strength_label.setText(f"{v} %"))
        self.strength_label.setText(f"{self.strength.value()} %")
        srow = QHBoxLayout()
        srow.addWidget(self.strength, 1)
        srow.addWidget(self.strength_label)
        self.local_size = QComboBox()
        for px in (512, 768, 1024, 1536, 2048):
            self.local_size.addItem(f"{px} px (längste Seite)", px)
        self.local_size.setCurrentIndex(max(0, self.local_size.findData(int(s.value("ai_local_size", 1024) or 1024))))
        self.local_steps = QSpinBox()
        self.local_steps.setRange(0, 60)
        self.local_steps.setSpecialValueText("Automatisch")
        self.local_steps.setValue(int(s.value("ai_local_steps", 0) or 0))
        self.local_steps.setToolTip("Rechenschritte. „Automatisch“ nimmt die Empfehlung des Modells.")
        self.local_seed = QSpinBox()
        self.local_seed.setRange(0, 999_999_999)
        self.local_seed.setSpecialValueText("Zufällig")
        self.local_seed.setValue(int(s.value("ai_local_seed", 0) or 0))
        self.local_seed.setToolTip("Gleicher Startwert und gleiche Einstellungen ergeben dasselbe Bild.")
        form.addRow("Server", self.local_url)
        form.addRow("Modell", mrow)
        form.addRow("Art", self.local_mode)
        form.addRow("Nähe zum Foto", srow)
        form.addRow("Größe", self.local_size)
        form.addRow("Schritte", self.local_steps)
        form.addRow("Startwert", self.local_seed)
        lay.addWidget(self.local_box)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        box = QDialogButtonBox()
        self.send_button = box.addButton("Senden", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Schließen", QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.send)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

        self.current = None
        self.provider.setCurrentIndex(max(0, self.provider.findData(s.value("ai_provider", "openai"))))
        self.provider.currentIndexChanged.connect(self._sync)
        self._sync()

    # --- Oberfläche
    def _sync(self):
        which = self.provider.currentData()
        if self.current and self.current != which:
            self.prompts[self.current] = self.prompt.toPlainText()
        if self.current != which:
            self.prompt.setPlainText(self.prompts[which])
            self.status.setText("")
        first = self.current != which
        self.current = which
        self.info.setText(self.INFO[which])
        self.openai_box.setVisible(which == "openai")
        self.local_box.setVisible(which == "local")
        self.send_button.setText("Senden" if which == "openai" else "Rechnen")
        self.strength.setEnabled(self.local_mode.currentData() == "image")
        if which == "local" and first:
            self.load_models()

    def _tick(self):
        seconds = int(time.monotonic() - self.started)
        where = "bei OpenAI" if self.current == "openai" else "lokal"
        self.status.setText(f"Rechnet {where} … {seconds} s"
                            + ("" if self.current == "openai" else
                               " (beim ersten Mal lädt vMLX das Modell, das kann eine Minute dauern)"))

    def _busy(self, on: bool):
        self.send_button.setEnabled(not on)
        self.provider.setEnabled(not on)
        if on:
            self.started = time.monotonic()
            self.clock.start()
            self._tick()
        else:
            self.clock.stop()

    def _base(self) -> str:
        return (self.local_url.text().strip() or AI_LOCAL_URL).rstrip("/")

    # --- Lokale Modelle auflisten
    def load_models(self):
        if self.models_reply is not None:
            return
        request = QNetworkRequest(QUrl(self._base() + "/v1/models"))
        request.setTransferTimeout(5000)
        self.models_reply = self.net.get(request)
        self.models_reply.finished.connect(self._models_loaded)

    def _models_loaded(self):
        reply, self.models_reply = self.models_reply, None
        body = bytes(reply.readAll())
        failed = reply.error() != QNetworkReply.NetworkError.NoError
        reply.deleteLater()
        if self.current != "local" or self.reply is not None:
            return
        if failed:
            self.status.setText(f"vMLX ist unter {self._base()} nicht erreichbar. Bitte vMLX öffnen und "
                                "dort ein Bildmodell starten.")
            return
        try:
            names = [m["id"] for m in json.loads(body).get("data", []) if isinstance(m, dict) and m.get("id")]
        except (ValueError, AttributeError, TypeError):
            names = []
        wanted = self.local_model.currentText().strip()
        self.local_model.blockSignals(True)
        self.local_model.clear()
        self.local_model.addItems(names)
        self.local_model.setEditText(wanted if wanted in names or not names else names[0])
        self.local_model.blockSignals(False)
        self.status.setText("" if names else "vMLX läuft, aber es ist kein Modell gestartet. Bitte in vMLX ein "
                            "Bildmodell starten und dann „Aktualisieren“ wählen.")

    # --- Senden
    def _image(self, longest: int = 2048) -> tuple[bytes, tuple[int, int]]:
        """Bild nach Zuschnitt/Drehung, auf höchstens `longest` px Kantenlänge, als JPEG."""
        im = engine.apply_geometry(self.win.source, self.win.ops).convert("RGB")
        im.thumbnail((longest, longest))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        return buf.getvalue(), im.size

    def send(self):
        if self.reply is not None:
            return
        prompt = self.prompt.toPlainText().strip()
        if not prompt:
            self.status.setText("Bitte eine Anweisung eingeben.")
            return
        self.win.settings.setValue("ai_provider", self.current)
        if self.current == "local":
            self._send_local(prompt)
        elif self.win.path:
            self._send_openai(prompt)

    def _send_openai(self, prompt: str):
        typed = self.key.text().strip()
        if typed and not ai_store_key(typed):
            self.status.setText("Der Schlüssel konnte nicht im Schlüsselbund gespeichert werden; "
                                "er wird nur für diese Anfrage verwendet.")
        key = typed or ai_key()
        if not key:
            self.status.setText("Es fehlt ein OpenAI-API-Schlüssel (platform.openai.com → API keys).")
            return
        s = self.win.settings
        s.setValue("ai_prompt", prompt)
        s.setValue("ai_model", self.model.text().strip() or AI_MODEL)
        s.setValue("ai_quality", self.quality.currentData())

        multi = QHttpMultiPart(QHttpMultiPart.ContentType.FormDataType)

        def field(name, value):
            part = QHttpPart()
            part.setHeader(QNetworkRequest.KnownHeaders.ContentDispositionHeader, f'form-data; name="{name}"')
            part.setBody(value.encode("utf-8"))
            multi.append(part)

        field("model", self.model.text().strip() or AI_MODEL)
        field("prompt", prompt)
        field("quality", self.quality.currentData())
        field("output_format", "png")
        part = QHttpPart()
        part.setHeader(QNetworkRequest.KnownHeaders.ContentDispositionHeader,
                       'form-data; name="image[]"; filename="image.jpg"')
        part.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "image/jpeg")
        part.setBody(self._image()[0])
        multi.append(part)

        request = QNetworkRequest(QUrl(AI_URL))
        request.setRawHeader(b"Authorization", f"Bearer {key}".encode("ascii", "ignore"))
        request.setTransferTimeout(600_000)
        self.fallback = None
        self.reply = self.net.post(request, multi)
        multi.setParent(self.reply)
        self.reply.finished.connect(self._finished)
        self._busy(True)

    def _send_local(self, prompt: str):
        model = self.local_model.currentText().strip()
        if not model:
            self.status.setText("Bitte ein Modell wählen. In vMLX muss ein Bildmodell gestartet sein.")
            return
        mode = self.local_mode.currentData()
        if mode == "image" and not self.win.path:
            self.status.setText("Dafür muss ein Bild geöffnet sein.")
            return
        s = self.win.settings
        for key, value in (("ai_local_prompt", prompt), ("ai_local_url", self._base()), ("ai_local_model", model),
                           ("ai_local_mode", mode), ("ai_local_strength", self.strength.value()),
                           ("ai_local_size", self.local_size.currentData()),
                           ("ai_local_steps", self.local_steps.value()), ("ai_local_seed", self.local_seed.value())):
            s.setValue(key, value)
        longest = self.local_size.currentData()
        body = {"model": model, "prompt": prompt, "n": 1, "response_format": "b64_json"}
        if self.local_steps.value():
            body["steps"] = self.local_steps.value()
        if self.local_seed.value():
            body["seed"] = self.local_seed.value()
        self.fallback = None
        if mode == "image":
            data, size = self._image(longest)
            body["size"] = ai_local_size(size[0], size[1], longest)
            body["image"] = base64.b64encode(data).decode("ascii")
            # Zuerst die Bearbeitungsfunktion; Modelle ohne sie rechnen über „Bild zu Bild“.
            self.fallback = ("/v1/images/generations", {**body, "strength": self.strength.value() / 100})
            self._post_local("/v1/images/edits", body)
        else:
            if self.win.path and self.win.source is not None:
                w, h = engine.apply_geometry(self.win.source, self.win.ops).size
            else:
                w = h = 1
            body["size"] = ai_local_size(w, h, longest)
            self._post_local("/v1/images/generations", body)
        self._busy(True)

    def _post_local(self, path: str, body: dict):
        request = QNetworkRequest(QUrl(self._base() + path))
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        request.setTransferTimeout(1_800_000)
        self.reply = self.net.post(request, json.dumps(body).encode("utf-8"))
        self.reply.finished.connect(self._finished)

    def _finished(self):
        reply, self.reply = self.reply, None
        body = bytes(reply.readAll())
        failed = reply.error() != QNetworkReply.NetworkError.NoError
        refused = reply.error() in (QNetworkReply.NetworkError.ConnectionRefusedError,
                                    QNetworkReply.NetworkError.HostNotFoundError)
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        text = reply.errorString()
        reply.deleteLater()
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = {}
        local = self.current == "local"
        if failed or not isinstance(data, dict) or "data" not in data:
            message = ai_error_text(data, text)
            fallback, self.fallback = self.fallback, None
            if local and fallback and status in (400, 404, 405, 422, 501):
                self._post_local(*fallback)  # Modell ohne Bearbeitungsfunktion: Bild zu Bild
                return
            self._busy(False)
            if local and refused:
                message = f"vMLX ist unter {self._base()} nicht erreichbar. Bitte vMLX öffnen und ein Bildmodell starten."
            self.status.setText(("Fehler von vMLX: " if local else "Fehler von OpenAI: ") + message)
            return
        self._busy(False)
        try:
            image = base64.b64decode(data["data"][0]["b64_json"])
            if self.win.path:
                stem = self.win._stem()  # bei Projekten neben der Projektdatei, nicht im Temp-Ordner
            else:
                stem = os.path.join(self.win.settings.value("last_dir", "") or os.path.expanduser("~/Pictures"), "KI-Bild")
            n = 1
            while os.path.exists(f"{stem}_ki_{n}.png"):
                n += 1
            target = f"{stem}_ki_{n}.png"
            with open(target, "wb") as fh:
                fh.write(image)
            note = self.prompt.toPlainText().strip() + "\n"
            if local:
                note += (f"\nvMLX · Modell: {self.local_model.currentText().strip()} · "
                         f"{int(time.monotonic() - self.started)} s\n")
            with open(os.path.splitext(target)[0] + ".prompt.txt", "w", encoding="utf-8") as fh:
                fh.write(note)
        except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
            self.status.setText(f"Die Antwort konnte nicht gespeichert werden: {exc}")
            return
        self.accept()
        self.win.open_path(target)
        self.win.statusBar().showMessage(f"KI-Bild gespeichert und geöffnet: {target}", 8000)

    def reject(self):
        self.clock.stop()
        for name in ("reply", "models_reply"):
            reply = getattr(self, name)
            if reply is not None:
                setattr(self, name, None)
                reply.finished.disconnect()
                reply.abort()
                reply.deleteLater()
        super().reject()


CANVAS_COLORS = [("#2b2d31", "Dunkel"), ("#6f7278", "Mittelgrau"), ("#e6e6e8", "Hell")]
VIEW_NAMES = [("split", "Vergleich"), ("svg", "SVG"), ("orig", "Original"), ("outline", "Konturen")]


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


class PrefsDialog(QDialog):
    """Einstellungen der App (⌘,)."""

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        s = win.settings
        self.setWindowTitle("Einstellungen")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)

        def group(title):
            box = QGroupBox(title)
            form = QFormLayout(box)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            lay.addWidget(box)
            return form

        def spin(lo, hi, value, suffix=""):
            w = QSpinBox()
            w.setRange(lo, hi)
            w.setValue(int(value))
            w.setSuffix(suffix)
            return w

        def combo(options, current):
            w = QComboBox()
            for key, text in options:
                w.addItem(text, key)
            w.setCurrentIndex(max(0, w.findData(current)))
            return w

        def check(text, on, tip=""):
            w = QCheckBox(text)
            w.setChecked(bool(on))
            w.setToolTip(tip)
            return w

        g = group("Darstellung")
        self.toolbar_font = spin(11, 22, win.pref("toolbar_font"), " px")
        self.panel_font = spin(11, 18, win.pref("panel_font"), " px")
        self.canvas_color = combo(CANVAS_COLORS, win.pref("canvas_color"))
        g.addRow("Schrift der Werkzeugleisten", self.toolbar_font)
        g.addRow("Schrift der Seitenleiste", self.panel_font)
        g.addRow("Hintergrund der Vorschau", self.canvas_color)

        g = group("Beim Start")
        names = list(engine.PRESETS) + sorted(win.user_presets)
        self.start_preset = combo([(n, n) for n in names], win.pref("start_preset"))
        self.start_view = combo(VIEW_NAMES, win.pref("start_view"))
        self.start_live = check("Live-Trace eingeschaltet", win.pref("start_live"),
                                "Bei jeder Regleränderung sofort neu tracen.")
        g.addRow("Vorlage", self.start_preset)
        g.addRow("Ansicht", self.start_view)
        g.addRow("", self.start_live)

        g = group("Dateien")
        self.export_config = check("Beim Export eine „….config.json“ mit den Einstellungen ablegen",
                                   win.a_config.isChecked())
        self.autoconfig = check("Zugehörige Konfiguration beim Öffnen eines Bildes laden",
                                win.a_autoconfig.isChecked())
        self.warn_unsaved = check("Vor dem Schließen oder Öffnen nach ungespeicherten Änderungen fragen",
                                  win.pref("warn_unsaved"))
        self.autosave = check("Automatische Sicherung (Wiederherstellung nach einem Absturz)",
                              win.pref("autosave"))
        g.addRow(self.export_config)
        g.addRow(self.autoconfig)
        g.addRow(self.warn_unsaved)
        g.addRow(self.autosave)

        g = group("Leistung")
        total = os.cpu_count() or 1
        self.cores = spin(1, total, min(total, int(win.pref("cores") or total)), f" von {total} Kernen")
        self.draft = check("Schnellvorschau bei großen Bildern", win.a_draft.isChecked(),
                           "Zeigt zuerst ein grobes Ergebnis und rechnet dann in voller Auflösung weiter.")
        g.addRow("Genutzte Prozessorkerne", self.cores)
        g.addRow("", self.draft)

        g = group("KI (OpenAI)")
        self.ai_model = QLineEdit(s.value("ai_model", AI_MODEL) or AI_MODEL)
        self.ai_key = QLineEdit()
        self.ai_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_key.setPlaceholderText("gespeichert – leer lassen, um ihn zu behalten" if ai_key()
                                       else "sk-… (wird im macOS-Schlüsselbund gespeichert)")
        g.addRow("Bildmodell", self.ai_model)
        g.addRow("API-Schlüssel", self.ai_key)

        box = QDialogButtonBox()
        box.addButton("Sichern", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Abbrechen", QDialogButtonBox.ButtonRole.RejectRole)
        reset = box.addButton("Standardwerte", QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(self.defaults)
        box.accepted.connect(self.save)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def defaults(self):
        d = PREF_DEFAULTS
        self.toolbar_font.setValue(d["toolbar_font"])
        self.panel_font.setValue(d["panel_font"])
        self.canvas_color.setCurrentIndex(0)
        self.start_preset.setCurrentIndex(max(0, self.start_preset.findData(d["start_preset"])))
        self.start_view.setCurrentIndex(0)
        self.start_live.setChecked(True)
        self.export_config.setChecked(True)
        self.autoconfig.setChecked(True)
        self.warn_unsaved.setChecked(True)
        self.autosave.setChecked(True)
        self.cores.setValue(os.cpu_count() or 1)
        self.draft.setChecked(True)
        self.ai_model.setText(AI_MODEL)

    def save(self):
        win, s = self.win, self.win.settings
        for key, value in (("toolbar_font", self.toolbar_font.value()), ("panel_font", self.panel_font.value()),
                           ("canvas_color", self.canvas_color.currentData()),
                           ("start_preset", self.start_preset.currentData()),
                           ("start_view", self.start_view.currentData()),
                           ("start_live", self.start_live.isChecked()), ("cores", self.cores.value()),
                           ("warn_unsaved", self.warn_unsaved.isChecked()), ("autosave", self.autosave.isChecked()),
                           ("ai_model", self.ai_model.text().strip() or AI_MODEL)):
            s.setValue(key, value)
        for action, box, key in ((win.a_config, self.export_config, "export_config"),
                                 (win.a_autoconfig, self.autoconfig, "autoconfig"),
                                 (win.a_draft, self.draft, "draft")):
            action.setChecked(box.isChecked())
            s.setValue(key, box.isChecked())
        typed = self.ai_key.text().strip()
        if typed and not ai_store_key(typed):
            QMessageBox.warning(self, APP_NAME, "Der API-Schlüssel konnte nicht im Schlüsselbund gespeichert werden.")
        win.apply_prefs()
        self.accept()


PREF_DEFAULTS = {"toolbar_font": 15, "panel_font": 13, "canvas_color": "#2b2d31",
                 "start_preset": "Zeichnung / Comic", "start_view": "split", "start_live": True, "cores": 0,
                 "warn_unsaved": True, "autosave": True, "cut_order": True}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        self.setAcceptDrops(True)
        self.settings = QSettings("local", "SVGTracer")

        self.path: str | None = None           # Bilddatei, die der Trace-Prozess liest
        self.project_path: str | None = None
        self.source = None                     # Originalbild (PIL)
        self.result: engine.TraceResult | None = None
        self.hidden: set[str] = set()          # ausgeblendete Farben (nach dem Umfärben)
        self.recolor: dict[str, str] = {}
        self.ops: list = []                    # Bildbearbeitung, siehe engine.apply_ops
        self.edits = engine.new_edits()        # je Element des Traces
        self.edits_sig = ""                    # Trace, zu dem die Flächen-Änderungen gehören
        self._edit_ref: dict = {}              # Index -> (Farbe, Box in Originalpixeln) zum Wiederfinden
        self.selection: set[int] = set()
        self._geo_sig = None
        self._bboxes: dict = {}
        self._qpaths: dict[int, QPainterPath] = {}
        self.regions: list = []                # lokale Bereiche: [(x0, y0, x1, y1), Einstellungen]
        self.layer_order: list[str] = []       # Ebenen von unten nach oben; leer = Reihenfolge des Traces
        self.locked: set[str] = set()          # gesperrte Ebenen (Farben)
        self.groups: dict[str, str] = {}       # Farbe -> Gruppenname
        self.imported: dict | None = None      # geöffnete SVG statt eines Traces
        self.bypass: str | None = None         # Filter, der gerade zum Vergleich ausgesetzt ist
        self.dirty = False
        self.node_el: int | None = None
        self.node_subs: list = []
        self.node_active = None
        self._node_grab = None
        self.headless = QGuiApplication.platformName() == "offscreen"
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        self.data_dir: str | None = None if self.headless or not base else base  # Sicherung, Vorschaubilder
        try:
            self.profiles: dict = json.loads(self.settings.value("profiles", "{}") or "{}")
        except ValueError:
            self.profiles = {}
        self.profile: str = self.settings.value("profile", "") or ""
        self.actions_by_name: dict[str, QAction] = {}
        self.history: list = []
        self.hist_pos = -1
        self._hist_key = None
        self._hist_time = 0.0
        self._restoring = False
        self.variants: dict[str, dict] = {}    # A/B-Vergleich
        self.material: str | None = None
        self._tmpdirs: list = []
        self.job = 0
        self.stale = False
        self.controls: dict[str, QWidget] = {}
        try:
            self.user_presets: dict = json.loads(self.settings.value("presets", "{}") or "{}")
        except ValueError:
            self.user_presets = {}

        self.canvas = Canvas()
        self.canvas.fileDropped.connect(self.open_path)
        self.canvas.zoomChanged.connect(lambda z: self.zoom_label.setText(f"{z * 100:.0f} %"))
        self.canvas.opAdded.connect(self.add_op)
        self.canvas.colorPicked.connect(self.on_color_picked)
        self.canvas.moved.connect(self.move_selection)
        self.canvas.keyPressed.connect(self.on_canvas_key)
        self.canvas.pick_element = self.pick_element
        self.canvas.node_press = self.node_press
        self.canvas.node_drag = self.node_drag
        self.canvas.node_release = self.node_release
        self.canvas.node_insert = self.node_insert
        self.canvas.regionDrawn.connect(self.add_region)
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(45_000)
        self.autosave_timer.timeout.connect(self.autosave)
        self.autosave_timer.start()
        try:
            self.canvas.grid_mm = float(self.settings.value("grid_mm", 10.0) or 10.0)
        except (TypeError, ValueError):
            pass
        self._layer_dialog = None

        self.client = TraceClient(self)
        self.client.finished.connect(self.on_result)
        self.client.failed.connect(self.on_failed)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(160)
        self.debounce.timeout.connect(lambda: self.start_trace())

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.canvas, 1)
        lay.addWidget(self._build_panel())
        self.setCentralWidget(central)

        self._build_actions()
        self.stats_label = QLabel("Kein Bild geladen")
        self.zoom_label = QLabel("")
        self.statusBar().addWidget(self.stats_label, 1)
        self.statusBar().addPermanentWidget(self.zoom_label)

        start = self.pref("start_preset")
        if start not in engine.PRESETS and start not in self.user_presets:
            start = PREF_DEFAULTS["start_preset"]
        values = ({**engine.DEFAULTS, **self.user_presets[start]} if start in self.user_presets
                  else engine.preset_params(start))
        self.apply_params(values, trace=False)
        self.preset_combo.setCurrentText(start)
        self.live_check.setChecked(self.pref("start_live"))
        self.set_view(self.pref("start_view"))
        self.apply_prefs()
        self.set_tool("pan")
        self._reset_history()
        self._update_buttons()

    # --- Einstellungen der App
    def pref(self, key: str):
        default = PREF_DEFAULTS[key]
        value = self.settings.value(key, default)
        if isinstance(default, bool):
            return str(value).lower() not in ("false", "0")
        if isinstance(default, int):
            try:
                return int(value)
            except (TypeError, ValueError):
                return default
        return value if value is not None else default

    def apply_prefs(self):
        """Übernimmt Darstellung und Leistungseinstellungen."""
        size = self.pref("toolbar_font")
        for bar in (self.view_bar, self.tool_bar):
            bar.setStyleSheet(TOOLBAR_STYLE % size)
            bar.fix()
        panel = self.pref("panel_font")
        self.panel.setStyleSheet(f"QWidget {{ font-size: {panel}px; }}")
        self.panel.setFixedWidth(round(360 * max(1.0, panel / 13)))
        self.canvas.bg = QColor(self.pref("canvas_color"))
        self.canvas.update()
        cores = self.pref("cores") or (os.cpu_count() or 1)
        if os.environ.get("SVGTRACER_CORES") != str(cores):
            os.environ["SVGTRACER_CORES"] = str(cores)  # gilt für den Trace-Prozess ab dem nächsten Start
            if not self.client.busy:
                self.client._kill()
                self.client._spawn()

    # --- Aufbau
    def _add(self, layout, key, widget):
        widget.default = engine.DEFAULTS[key]
        widget.changed.connect(self.on_param_changed)
        self.controls[key] = widget
        layout.addWidget(widget)
        if key in COMPARE_KEYS and hasattr(widget, "_top"):
            b = QToolButton()
            b.setText("◐")
            b.setAutoRaise(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setToolTip("Gedrückt halten: zeigt das Ergebnis ohne diesen Filter (Vorher-Nachher-Vergleich).")
            b.pressed.connect(lambda k=key: self.set_bypass(k))
            b.released.connect(lambda: self.set_bypass(None))
            widget._top.insertWidget(1, b)
        return widget

    def _group(self, parent_layout, title):
        box = QGroupBox(title)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(2)
        parent_layout.addWidget(box)
        return lay

    @staticmethod
    def _button(text, slot, tip=""):
        b = QPushButton(text)
        b.clicked.connect(lambda _=False: slot())
        if tip:
            b.setToolTip(tip)
        return b

    def _build_panel(self) -> QWidget:
        panel = self.panel = QWidget()
        panel.setFixedWidth(360)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        head = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.activated.connect(lambda _: self.apply_preset(self.preset_combo.currentText()))
        b_save = self._button("＋", self.save_preset, "Aktuelle Einstellungen als eigene Vorlage speichern")
        self.preset_delete = self._button("－", self.delete_preset, "Eigene Vorlage löschen")
        for b in (b_save, self.preset_delete):
            b.setFixedWidth(34)
        head.addWidget(QLabel("Vorlage"))
        head.addWidget(self.preset_combo, 1)
        head.addWidget(b_save)
        head.addWidget(self.preset_delete)
        outer.addLayout(head)
        self._fill_presets()

        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 0, 6, 0)
        col.setSpacing(10)

        g = self._group(col, "Werkzeug")
        self.tool_hint = QLabel("")
        self.tool_hint.setWordWrap(True)
        self.tool_hint.setStyleSheet("color: gray; font-size: 11px;")
        g.addWidget(self.tool_hint)
        self.brush_row = SliderRow("Pinselgröße", 2, 300, 1, 0, " px")
        self.brush_row.set_value(self.canvas.brush)
        self.brush_row.changed.connect(lambda: setattr(self.canvas, "brush", float(self.brush_row.value())))
        g.addWidget(self.brush_row)
        self.wand_row = SliderRow("Toleranz", 0, 120, 1, 0, "",
                                  "Wie ähnlich eine Farbe der angeklickten sein muss, um mit entfernt zu werden.")
        self.wand_row.set_value(self.canvas.wand_tolerance)
        self.wand_row.changed.connect(lambda: setattr(self.canvas, "wand_tolerance", int(self.wand_row.value())))
        g.addWidget(self.wand_row)
        self.wand_contig = QCheckBox("Nur die zusammenhängende Fläche")
        self.wand_contig.setChecked(True)
        self.wand_contig.setToolTip("Aus: die Farbe wird überall im Bild entfernt.")
        self.wand_contig.toggled.connect(lambda on: setattr(self.canvas, "wand_contiguous", on))
        g.addWidget(self.wand_contig)
        self.paint_reset = self._button("Alle Radierungen zurücksetzen", self.clear_erasures)
        g.addWidget(self.paint_reset)
        self.select_box = QWidget()
        sb = QVBoxLayout(self.select_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(2)
        self.select_info = QLabel("")
        sb.addWidget(self.select_info)
        row = QHBoxLayout()
        self.b_sel_delete = self._button("Löschen", self.delete_selection)
        self.b_sel_color = self._button("Umfärben …", self.recolor_selection)
        row.addWidget(self.b_sel_delete)
        row.addWidget(self.b_sel_color)
        sb.addLayout(row)
        self.b_edits_reset = self._button("Flächen-Änderungen zurücksetzen", self.clear_edits)
        sb.addWidget(self.b_edits_reset)
        g.addWidget(self.select_box)
        self.select_measure = QLabel("")
        self.select_measure.setStyleSheet("color: gray; font-size: 11px;")
        sb.insertWidget(1, self.select_measure)
        row = QHBoxLayout()
        self.b_union = self._button("Vereinigen", lambda: self.boolean("union"),
                                    "Alle ausgewählten Flächen zu einer verschmelzen.")
        self.b_subtract = self._button("Abziehen", lambda: self.boolean("subtract"),
                                       "Von der untersten ausgewählten Fläche die übrigen abziehen.")
        self.b_intersect = self._button("Schnittmenge", lambda: self.boolean("intersect"),
                                        "Nur behalten, was in allen ausgewählten Flächen liegt.")
        for b in (self.b_union, self.b_subtract, self.b_intersect):
            row.addWidget(b)
        sb.insertLayout(3, row)
        self.node_box = QWidget()
        nb = QVBoxLayout(self.node_box)
        nb.setContentsMargins(0, 0, 0, 0)
        nb.setSpacing(2)
        self.node_info = QLabel("")
        nb.addWidget(self.node_info)
        self.b_node_delete = self._button("Knoten löschen", self.node_delete)
        nb.addWidget(self.b_node_delete)
        g.addWidget(self.node_box)
        self.region_box = QWidget()
        rb = QVBoxLayout(self.region_box)
        rb.setContentsMargins(0, 0, 0, 0)
        rb.setSpacing(2)
        self.region_list = QListWidget()
        self.region_list.setFixedHeight(84)
        self.region_list.currentRowChanged.connect(self.region_selected)
        rb.addWidget(self.region_list)
        row = QHBoxLayout()
        self.b_region_load = self._button("Laden", self.region_load,
                                          "Die Einstellungen dieses Bereichs in die Regler laden.")
        self.b_region_store = self._button("Übernehmen", self.region_store,
                                           "Die aktuellen Regler in diesen Bereich übernehmen.")
        self.b_region_delete = self._button("Löschen", self.region_delete)
        for b in (self.b_region_load, self.b_region_store, self.b_region_delete):
            row.addWidget(b)
        rb.addLayout(row)
        g.addWidget(self.region_box)
        self.crop_box = QWidget()
        cb = QHBoxLayout(self.crop_box)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.addWidget(self._button("Zuschneiden", self.canvas.apply_crop))
        cb.addWidget(self._button("Verwerfen", lambda: self.canvas.set_tool("crop")))
        g.addWidget(self.crop_box)

        g = self._group(col, "Bildvorbereitung")
        self._add(g, "scale", SliderRow("Hochskalieren", 50, 400, 25, 0, " %",
                  "Das Bild wird vor dem Tracen vergrößert. Mehr = glattere Kurven und feinere "
                  "Linien, aber langsamer und größere Datei."))
        self._add(g, "median", SliderRow("Entrauschen", 0, 6, 1, 0, "",
                  "Median-Filter: entfernt Papierkorn und Scan-Rauschen, Kanten bleiben scharf."))
        self._add(g, "blur", SliderRow("Weichzeichnen", 0, 5, 0.1, 1, " px",
                  "Glättet Farbverläufe und Texturen. Führt zu ruhigeren, größeren Flächen."))
        self._add(g, "sharpen", SliderRow("Schärfen", 0, 300, 10, 0, " %",
                  "Verstärkt Kanten nach dem Skalieren, damit Linien klar getrennt werden."))
        self._add(g, "brightness", SliderRow("Helligkeit", -100, 100, 1, 0, " %"))
        self._add(g, "contrast", SliderRow("Kontrast", -100, 100, 1, 0, " %",
                  "Mehr Kontrast trennt Linien deutlicher vom Papier."))
        self._add(g, "saturation", SliderRow("Sättigung", -100, 100, 1, 0, " %",
                  "−100 % ergibt ein Graustufenbild."))
        self._add(g, "invert", CheckRow("Farben invertieren"))

        g = self._group(col, "Hintergrund")
        self._add(g, "bg_remove", CheckRow("Hintergrund transparent machen",
                  "Die Hintergrundfarbe wird nicht mitgetract. Auch Radiertes wird dann transparent."))
        row = self._add(g, "bg_color", ColorRow("Hintergrundfarbe",
                        "Automatisch: die häufigste Farbe am Bildrand. Mit der Pipette lässt sich "
                        "eine andere Farbe als Hintergrund festlegen."))
        row.pipette.connect(lambda: self.set_tool("pick"))
        self._add(g, "bg_tolerance", SliderRow("Toleranz", 0, 100, 1, 0, "",
                  "Wie stark eine Farbe vom Hintergrund abweichen darf, um noch dazuzugehören."))
        self._add(g, "bg_connected", CheckRow("Nur vom Rand aus (Innenflächen behalten)",
                  "Helle Flächen innerhalb der Figur – z. B. Augen – bleiben erhalten. "
                  "Aus: auch Löcher und Durchbrüche im Motiv werden frei."))
        self._add(g, "bg_chroma", CheckRow("Nur Farbton vergleichen (Fotos)",
                  "Ignoriert die Helligkeit. Damit wird ein einfarbiger Untergrund auch dann "
                  "erkannt, wenn er Schatten, Lichtflecken oder einen Helligkeitsverlauf hat."))
        self._add(g, "bg_smooth", SliderRow("Kante glätten", 0, 8, 1, 0, "",
                  "Glättet die Grenze zwischen Motiv und Hintergrund und entfernt Fasern, "
                  "Rauschen und kleine Löcher in der Erkennung."))

        g = self._group(col, "Farben")
        self._add(g, "clustering", ChoiceRow("Modus", [
            ("color", "Farbe"), ("bw", "Schwarzweiß"), ("watershed", "Große Flächen"),
            ("centerline", "Mittellinie")],
            "Farbe: volle Farbvektorisierung. Schwarzweiß: nur Linien als Flächen. "
            "Große Flächen: fasst das Bild in wenige Regionen zusammen. "
            "Mittellinie: jeder Strich wird ein einzelner Pfad statt einer Doppelkontur – "
            "ideal zum Linien-Gravieren oder Plotten."))
        self._add(g, "color_precision", SliderRow("Farbgenauigkeit", 1, 8, 1, 0, " Bit",
                  "Bits pro Farbkanal. Weniger = ähnliche Farbtöne werden zusammengefasst."))
        self._add(g, "layer_difference", SliderRow("Farbabstufung", 0, 128, 1, 0, "",
                  "Mindestabstand zwischen zwei Farbebenen. Höher = weniger, flächigere Ebenen."))
        self._add(g, "limit_colors", CheckRow("Farbanzahl begrenzen",
                  "Reduziert das Ergebnis auf eine feste Palette."))
        self._add(g, "max_colors", SliderRow("Anzahl Farben", 2, 64, 1, 0, ""))
        self._add(g, "hierarchical", ChoiceRow("Ebenen", [
            ("stacked", "Gestapelt"), ("cutout", "Ausgeschnitten")],
            "Gestapelt: Flächen liegen übereinander (kompakt, keine Blitzer). "
            "Ausgeschnitten: Flächen liegen nebeneinander ohne Überlappung – "
            "sinnvoll für Schneidplotter, Laser und 3D-Druck."))
        self._add(g, "bw_threshold", SliderRow("Schwelle", 0, 255, 1, 0, "",
                  "Alles, was dunkler ist, wird schwarz bzw. gilt als Strich."))
        self._add(g, "bw_adaptive", CheckRow("Adaptive Schwelle",
                  "Passt die Schwelle lokal an – hilft bei ungleichmäßig beleuchteten Fotos."))
        self._add(g, "bw_adaptive_t", SliderRow("Adaptive Empfindlichkeit", 0, 50, 0.5, 1, " %"))
        self._add(g, "watershed_detail", SliderRow("Detailgrad", 1, 512, 1, 0, "",
                  "Höher = mehr und kleinere Regionen."))
        self._add(g, "center_spur", SliderRow("Stummel entfernen", 0, 60, 1, 0, " px",
                  "Kurze Seitenäste und einzelne Strichreste unter dieser Länge werden verworfen."))

        g = self._group(col, "Kurven")
        self._add(g, "mode", ChoiceRow("Kurvenart", [
            ("spline", "Geschwungen (Spline)"), ("polygon", "Polygon"), ("pixel", "Pixel"),
            ("cad", "Neu gezeichnet (CAD)")],
            "Neu gezeichnet: Die Kontur wird wie im CAD nachgezogen – Geraden, wo sie gerade "
            "ist, sonst wenige glatte Bögen, scharfe Ecken bleiben Ecken."))
        self._add(g, "cad_tolerance", SliderRow("Begradigen", 1, 40, 0.5, 1, " px",
                  "Wie weit die neue Linie von der getracten Kontur abweichen darf. Höher = "
                  "geradliniger und weniger Stützpunkte, aber feine Details gehen verloren."))
        self._add(g, "filter_speckle", SliderRow("Flecken entfernen", 0, 128, 1, 0, " px",
                  "Flächen, die kleiner sind, werden verworfen. Der wichtigste Regler gegen Rauschen."))
        self._add(g, "corner_threshold", SliderRow("Eckenschwelle", 0, 180, 1, 0, "°",
                  "Ab welchem Knickwinkel eine Ecke scharf bleibt. Höher = rundere Formen."))
        self._add(g, "length_threshold", SliderRow("Segmentlänge", 3.5, 10, 0.5, 1, " px",
                  "Länge der Teilstücke beim Nachzeichnen. Höher = gröbere, ruhigere Kurven."))
        self._add(g, "splice_threshold", SliderRow("Kurven verbinden", 0, 180, 1, 0, "°",
                  "Bis zu welchem Winkel zwei Kurvenstücke zu einem verschmolzen werden."))
        self._add(g, "simplify", SliderRow("Vereinfachen", 0, 10, 0.1, 1, " px",
                  "Entfernt Stützpunkte innerhalb dieser Toleranz. 0 = aus."))
        self._add(g, "path_precision", SliderRow("Nachkommastellen", 0, 5, 1, 0, "",
                  "Genauigkeit der Koordinaten. Weniger = kleinere Datei."))
        self._add(g, "optimize", SliderRow("Pfad-Optimierung", 0, 2, 1, 0, "",
                  "Kompaktere Schreibweise der Pfade (0 = aus)."))
        self._add(g, "shapes", CheckRow("Formen erkennen",
                  "Umrisse, die ein Kreis, eine Ellipse, ein Rechteck oder ein Vieleck aus Geraden sind, "
                  "werden durch die exakte Form ersetzt."))
        self._add(g, "shape_tolerance", SliderRow("Form-Toleranz", 0.5, 8, 0.1, 1, " px",
                  "Wie weit ein Umriss von der idealen Form abweichen darf. Höher = es wird mehr erkannt, "
                  "auch weniger genaue Formen."))

        g = self._group(col, "Laser")
        self._add(g, "width_mm", SliderRow("Motivbreite", 10, 600, 1, 0, " mm",
                  "Reale Breite des Bildes auf dem Werkstück. Daraus ergeben sich alle "
                  "Millimeter-Angaben; SVG (mit Laser-Optimierung oder Schnittkontur) und DXF "
                  "werden in dieser Größe gespeichert."))
        self._add(g, "laser_enable", CheckRow("Für Laser optimieren",
                  "Zerlegt das Motiv in wenige Graustufen ohne Überlappung (nichts wird doppelt "
                  "graviert), entfernt Kleinteile und beruhigt die Linien. Weiß bleibt unbearbeitet."))
        self._add(g, "laser_tones", SliderRow("Gravurstufen", 1, 8, 1, 0, "",
                  "Anzahl der Graustufen – jede kann im Laserprogramm eine eigene Leistung bekommen. "
                  "1 = reines Schwarzweiß (Schwelle unter „Farben“)."))
        self._add(g, "laser_detail", SliderRow("Kleinste Details", 0.1, 3.0, 0.1, 1, " mm",
                  "Flächen, die kleiner sind, werden weggelassen."))
        self._add(g, "laser_smooth", SliderRow("Linien beruhigen", 0, 100, 5, 0, " %",
                  "Weniger Schnörkel und Stützpunkte: leichtes Weichzeichnen, rundere Ecken, "
                  "vereinfachte Kurven."))
        self.material_row = ChoiceRow("Materialvorschau", [("", "Aus")] + [
            (key, m["name"]) for key, m in engine.MATERIALS.items()],
            "Zeigt in der SVG-Ansicht, wie die Gravur auf dem Werkstoff etwa wirkt: dunkle "
            "Stellen werden stark graviert, helle bleiben unbearbeitet. Reine Vorschau – "
            "die gespeicherte Datei ändert sich nicht.")
        self.material_row.changed.connect(self.on_material_changed)
        g.addWidget(self.material_row)

        g = self._group(col, "Schnittkontur")
        self._add(g, "cut_enable", CheckRow("Außenlinie zum Ausschneiden",
                  "Zieht eine einzelne Linie außen um das Motiv – als eigene Ebene „schnittkontur“."))
        self._add(g, "cut_offset", SliderRow("Abstand", 0, 30, 0.1, 1, " mm",
                  "Abstand der Schnittlinie zum Motiv."))
        self._add(g, "cut_close", SliderRow("Einbuchtungen schließen", 0, 30, 0.5, 1, " mm",
                  "Überbrückt schmale Spalten und Buchten, damit keine dünnen Stege entstehen."))
        self._add(g, "cut_smooth", SliderRow("Glätten", 0, 10, 0.1, 1, " mm",
                  "Rundet die Schnittlinie ab."))
        self._add(g, "cut_kerf", SliderRow("Schnittbreite (Kerf)", 0, 1, 0.01, 2, " mm",
                  "Breite der Fuge, die der Laser wegbrennt. Die Schnittlinie wird um die halbe "
                  "Breite versetzt, damit das Teil maßhaltig bleibt. 0 = aus."))
        self._add(g, "cut_kerf_inside", CheckRow("Ausschnitt maßhaltig (nach innen versetzen)",
                  "Aus: das ausgeschnittene Teil behält sein Maß. An: das Loch, das im Material "
                  "bleibt, behält sein Maß."))
        self._add(g, "cut_tolerance", SliderRow("Motiv-Erkennung", 0, 100, 1, 0, "",
                  "Wie stark sich etwas vom Hintergrund abheben muss, um zum Motiv zu zählen."))
        self._add(g, "cut_min_area", SliderRow("Kleinteile ignorieren", 0, 5000, 10, 0, " px",
                  "Einzelne Flecken unter dieser Fläche bekommen keine eigene Schnittlinie."))
        self._add(g, "cut_largest", CheckRow("Nur die größte Form ausschneiden"))
        self._add(g, "cut_color", ChoiceRow("Linienfarbe", [
            ("#FF0000", "Rot"), ("#0000FF", "Blau"), ("#00A000", "Grün"),
            ("#FF00FF", "Magenta"), ("#000000", "Schwarz")]))
        g.addWidget(self._button("Schnittpfade prüfen …", self.check_paths,
                                 "Sucht offene Pfade, doppelte Linien und Überschneidungen."))

        g = self._group(col, "Farben im Ergebnis")
        self.palette_hint = QLabel("")
        self.palette_hint.setWordWrap(True)
        self.palette_hint.setStyleSheet("color: gray; font-size: 11px;")
        g.addWidget(self.palette_hint)
        self.palette_list = QListWidget()
        self.palette_list.setFixedHeight(230)
        self.palette_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.palette_list.setToolTip("Häkchen: Farbe ein-/ausblenden. Doppelklick: Farbe ersetzen. "
                                     "Mehrere markieren (⌘/⇧ + Klick) und zusammenführen.")
        self.palette_list.itemChanged.connect(self.on_palette_toggled)
        self.palette_list.itemDoubleClicked.connect(self.on_palette_recolor)
        self.palette_list.itemSelectionChanged.connect(self._update_buttons)
        g.addWidget(self.palette_list)
        self.b_merge = self._button("Markierte zusammenführen", self.merge_selected,
                                    "Alle markierten Farben erhalten die Farbe der größten markierten.")
        g.addWidget(self.b_merge)
        self.merge_row = SliderRow("Ähnlichkeit", 2, 96, 1, 0, "",
                                   "Wie weit zwei Farben auseinanderliegen dürfen, um als gleich zu gelten.")
        self.merge_row.set_value(24)
        g.addWidget(self.merge_row)
        g.addWidget(self._button("Ähnliche Farben zusammenführen", self.merge_similar,
                                 "Fasst alle Farben zusammen, die sich höchstens um diesen Wert unterscheiden."))
        row = QHBoxLayout()
        row.addWidget(self._button("Alle einblenden", lambda: self._palette_reset(False)))
        row.addWidget(self._button("Farben zurücksetzen", lambda: self._palette_reset(True)))
        g.addLayout(row)

        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        foot = QHBoxLayout()
        self.live_check = QCheckBox("Live")
        self.live_check.setChecked(True)
        self.live_check.setToolTip("Bei jeder Regleränderung sofort neu tracen.")
        self.live_check.toggled.connect(lambda on: on and self.stale and self.start_trace())
        self.trace_button = QPushButton("Tracen")
        self.trace_button.clicked.connect(lambda: self.start_trace())
        self.save_button = QPushButton("SVG speichern …")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(lambda: self.save_svg(False))
        foot.addWidget(self.live_check)
        foot.addWidget(self.trace_button, 1)
        foot.addWidget(self.save_button, 1)
        outer.addLayout(foot)
        return panel

    def _build_actions(self):
        def act(text, slot, shortcut=None, checkable=False):
            a = QAction(text, self)
            seq = QKeySequence(shortcut) if shortcut else QKeySequence()
            a.setShortcut(seq)
            a.setProperty("default_shortcut", seq)
            a.setCheckable(checkable)
            a.triggered.connect(lambda _=False: slot())
            self.actions_by_name.setdefault(text, a)
            return a

        self.a_open = act("Öffnen …", self.open_dialog, QKeySequence.StandardKey.Open)
        self.a_project = act("Projekt speichern …", self.save_project, "Ctrl+Shift+S")
        self.a_save = act("SVG speichern …", lambda: self.save_svg(False), QKeySequence.StandardKey.Save)
        self.a_save_outline = act("Konturen-SVG speichern …", lambda: self.save_svg(True))
        self.a_dxf = act("DXF exportieren …", self.save_dxf, "Ctrl+Shift+D")
        self.a_layers = act("Farben einzeln exportieren …", self.export_layers, "Ctrl+Shift+E")
        self.a_copy = act("SVG kopieren", self.copy_svg, "Ctrl+Shift+C")
        a_batch = act("Stapelverarbeitung …", lambda: BatchDialog(self).exec(), "Ctrl+Shift+B")
        a_load = act("Konfiguration / Einstellungen laden …", self.load_settings, "Ctrl+L")
        a_store = act("Einstellungen speichern …", self.store_settings)
        a_reset = act("Alle Regler zurücksetzen", lambda: self.apply_params(dict(engine.DEFAULTS)))
        a_prefs = act("Einstellungen …", lambda: PrefsDialog(self).exec(), QKeySequence.StandardKey.Preferences)
        a_prefs.setMenuRole(QAction.MenuRole.PreferencesRole)  # macOS: im App-Menü, ⌘,
        self.a_draft = act("Schnellvorschau bei großen Bildern", lambda: self.settings.setValue(
            "draft", self.a_draft.isChecked()), checkable=True)
        self.a_draft.setChecked(str(self.settings.value("draft", "true")).lower() != "false")
        self.a_config = act("Konfiguration mit exportieren", lambda: self.settings.setValue(
            "export_config", self.a_config.isChecked()), checkable=True)
        self.a_config.setChecked(str(self.settings.value("export_config", "true")).lower() != "false")
        self.a_config.setToolTip("Legt neben jede exportierte Datei eine „….config.json“ mit den "
                                 "verwendeten Einstellungen.")

        fm = self.menuBar().addMenu("Datei")
        fm.addAction(self.a_open)
        self.recent_menu = fm.addMenu("Zuletzt geöffnet")
        self._fill_recent()
        fm.addAction(self.a_project)
        fm.addSeparator()
        self.a_lightburn = act("LightBurn-Projekt exportieren …", self.save_lightburn, "Ctrl+Shift+L")
        fm.addActions([self.a_save, self.a_save_outline, self.a_dxf, self.a_lightburn, self.a_layers, self.a_copy])
        fm.addAction(self.a_config)
        self.a_autoconfig = act("Konfiguration zum Bild automatisch laden", lambda: self.settings.setValue(
            "autoconfig", self.a_autoconfig.isChecked()), checkable=True)
        self.a_autoconfig.setChecked(str(self.settings.value("autoconfig", "true")).lower() != "false")
        fm.addAction(self.a_autoconfig)
        fm.addSeparator()
        fm.addAction(a_batch)
        fm.addSeparator()
        fm.addActions([a_load, a_store, a_reset])
        fm.addAction(a_prefs)
        a_keys = act("Tastenkürzel …", lambda: gui_extra.ShortcutsDialog(self).exec())
        fm.addAction(a_keys)

        self.a_undo = act("Rückgängig", self.undo, QKeySequence.StandardKey.Undo)
        self.a_redo = act("Wiederholen", self.redo, QKeySequence.StandardKey.Redo)
        self.a_sel_delete = act("Ausgewählte Flächen löschen", self.delete_selection)
        self.a_sel_color = act("Ausgewählte Flächen umfärben …", self.recolor_selection)
        a_sel_none = act("Auswahl aufheben", self.clear_selection)
        a_edits = act("Flächen-Änderungen zurücksetzen", self.clear_edits)
        a_erase = act("Alle Radierungen zurücksetzen", self.clear_erasures)
        em = self.menuBar().addMenu("Bearbeiten")
        em.addActions([self.a_undo, self.a_redo])
        em.addSeparator()
        em.addActions([self.a_sel_delete, self.a_sel_color, a_sel_none, a_edits])
        em.addSeparator()
        a_union = act("Flächen vereinigen", lambda: self.boolean("union"), "Ctrl+Shift+U")
        a_subtract = act("Flächen abziehen (unterste minus übrige)", lambda: self.boolean("subtract"))
        a_intersect = act("Schnittmenge bilden", lambda: self.boolean("intersect"))
        self.bool_actions = [a_union, a_subtract, a_intersect]
        em.addActions(self.bool_actions)
        em.addSeparator()
        self.a_repair = act("Pfade reparieren …", self.repair_paths)
        self.a_bridges = act("Stege für Inseln einfügen …", self.add_bridges)
        em.addActions([self.a_repair, self.a_bridges])
        em.addSeparator()
        em.addAction(a_erase)

        im = self.menuBar().addMenu("Bild")
        a_rot_r = act("90° nach rechts drehen", lambda: self.add_op(("rot", 90)), "Ctrl+R")
        a_rot_l = act("90° nach links drehen", lambda: self.add_op(("rot", 270)), "Ctrl+Shift+R")
        a_rot_180 = act("180° drehen", lambda: self.add_op(("rot", 180)))
        a_flip_h = act("Horizontal spiegeln", lambda: self.add_op(("flip", "h")))
        a_flip_v = act("Vertikal spiegeln", lambda: self.add_op(("flip", "v")))
        a_img_reset = act("Alle Bildbearbeitungen zurücksetzen", self.clear_ops)
        self.a_ai = act("Mit KI bearbeiten …", lambda: AIDialog(self).exec(), "Ctrl+K")
        self.a_ai.setToolTip("Bild mit einer Anweisung von einem Bildmodell neu zeichnen lassen – lokal (vMLX) oder bei OpenAI")
        self.image_actions = [a_rot_r, a_rot_l, a_rot_180, a_flip_h, a_flip_v, a_img_reset, self.a_ai]
        im.addActions([a_rot_r, a_rot_l, a_rot_180])
        im.addSeparator()
        im.addActions([a_flip_h, a_flip_v])
        im.addSeparator()
        im.addAction(a_img_reset)
        im.addSeparator()
        im.addAction(self.a_ai)

        self.view_group = QActionGroup(self)
        views = [("svg", "SVG", "Ctrl+1"), ("split", "Vergleich", "Ctrl+2"),
                 ("orig", "Original", "Ctrl+3"), ("outline", "Konturen", "Ctrl+4"),
                 ("prepared", "Vorbereitet", "Ctrl+5"), ("ab", "A/B", "Ctrl+6")]
        vm = self.menuBar().addMenu("Ansicht")
        tb = self.view_bar = SafeToolBar("Ansicht")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(tb)
        tb.addAction(self.a_open)
        tb.addSeparator()
        for key, text, sc in views:
            a = act(text, lambda k=key: self.set_view(k), sc, checkable=True)
            a.setData(key)
            self.view_group.addAction(a)
            vm.addAction(a)
            tb.addAction(a)
        self.view_group.actions()[1].setChecked(True)
        self.canvas.set_mode("split")
        a_fit = act("Einpassen", self.canvas.fit, "Ctrl+0")
        a_100 = act("100 %", lambda: self.canvas.set_zoom(1.0), "Ctrl+9")
        a_in = act("Vergrößern", lambda: self.canvas.set_zoom(self.canvas.zoom * 1.4), QKeySequence.StandardKey.ZoomIn)
        a_out = act("Verkleinern", lambda: self.canvas.set_zoom(self.canvas.zoom / 1.4), QKeySequence.StandardKey.ZoomOut)
        vm.addSeparator()
        vm.addActions([a_fit, a_100, a_in, a_out])
        vm.addSeparator()
        self.a_keep_a = act("Aktuellen Stand als A merken", lambda: self.keep_variant("a"), "Ctrl+Shift+A")
        self.a_keep_b = act("Aktuellen Stand als B merken", lambda: self.keep_variant("b"))
        self.a_use_a = act("Einstellungen von A übernehmen", lambda: self.use_variant("a"))
        self.a_use_b = act("Einstellungen von B übernehmen", lambda: self.use_variant("b"))
        vm.addActions([self.a_keep_a, self.a_keep_b, self.a_use_a, self.a_use_b])
        vm.addSeparator()
        vm.addAction(self.a_draft)
        vm.addSeparator()

        def view_flag(text, attr, shortcut=None):
            a = act(text, lambda: None, shortcut, checkable=True)
            a.setChecked(str(self.settings.value("view_" + attr, "false")).lower() == "true")
            setattr(self.canvas, attr, a.isChecked())

            def toggled(on, attr=attr):
                setattr(self.canvas, attr, on)
                self.settings.setValue("view_" + attr, on)
                self.canvas.update()
            a.toggled.connect(toggled)
            return a
        self.a_rulers = view_flag("Lineale", "show_rulers", "Ctrl+Alt+R")
        self.a_grid = view_flag("Raster", "show_grid", "Ctrl+'")
        self.a_snap = view_flag("Am Raster und an Hilfslinien einrasten", "snap", "Ctrl+Shift+'")
        a_grid_size = act("Rasterweite …", self.choose_grid)
        a_guides = act("Hilfslinien löschen", self.clear_guides)
        self.a_layer_dialog = act("Ebenen …", self.show_layers, "Ctrl+Shift+Y")
        vm.addActions([self.a_rulers, self.a_grid, self.a_snap, a_grid_size, a_guides])
        vm.addSeparator()
        vm.addAction(self.a_layer_dialog)
        tb.addSeparator()
        tb.addActions([a_fit, a_100])
        tb.addSeparator()
        tb.addActions([self.a_save, self.a_dxf, self.a_layers])

        self.addToolBarBreak()
        tools = self.tool_bar = SafeToolBar("Werkzeuge")
        tools.setMovable(False)
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(tools)
        wm = self.menuBar().addMenu("Werkzeug")
        self.tool_group = QActionGroup(self)
        self.tool_actions: dict[str, QAction] = {}
        for key, text, sc in TOOLS:
            a = act(text, lambda k=key: self.set_tool(k), sc, checkable=True)
            a.setToolTip(f"{text} (Taste {sc})")
            self.tool_group.addAction(a)
            self.tool_actions[key] = a
            tools.addAction(a)
            wm.addAction(a)
        tools.addSeparator()
        tools.addActions([self.a_undo, self.a_redo])
        tools.addSeparator()
        a_rot_r2 = act("↻ 90°", lambda: self.add_op(("rot", 90)))
        a_flip2 = act("⇋ Spiegeln", lambda: self.add_op(("flip", "h")))
        self.image_actions += [a_rot_r2, a_flip2]
        tools.addActions([a_rot_r2, a_flip2])
        tools.addSeparator()
        self.a_check = act("Schnittpfade prüfen …", self.check_paths, "Ctrl+Shift+P")
        self.a_marks = act("Markierungen ausblenden", lambda: self.canvas.set_markers([]))
        tools.addActions([self.a_check, self.a_keep_a, self.a_ai])
        wm.addSeparator()
        wm.addActions([self.a_check, self.a_marks])

        lm = self.menuBar().addMenu("Laser")
        self.a_thick = act("Mindeststärke prüfen …", self.check_thickness)
        self.a_time = act("Laufzeit abschätzen …", lambda: gui_extra.TimeDialog(self).exec(), "Ctrl+Shift+T")
        a_profiles = act("Materialprofile …", lambda: gui_extra.ProfilesDialog(self).exec())
        self.a_nest = act("Mehrfachanordnung …", lambda: gui_extra.NestDialog(self).exec(), "Ctrl+Shift+N")
        self.a_order = act("Schnittreihenfolge optimieren (DXF, LightBurn)", lambda: self.settings.setValue(
            "cut_order", self.a_order.isChecked()), checkable=True)
        self.a_order.setChecked(self.pref("cut_order"))
        self.a_order.setToolTip("Innenkonturen vor Außenkonturen und kurze Leerfahrten.")
        lm.addActions([self.a_check, self.a_repair, self.a_thick, self.a_bridges])
        lm.addSeparator()
        lm.addActions([self.a_time, a_profiles, self.a_nest])
        lm.addSeparator()
        lm.addActions([self.a_order, self.a_lightburn])
        self.result_actions = [self.a_lightburn, self.a_repair, self.a_bridges, self.a_thick, self.a_time,
                               self.a_nest, self.a_layer_dialog]
        self.apply_shortcuts()

    def choose_grid(self):
        mm, ok = QInputDialog.getDouble(self, "Rasterweite", "Abstand der Rasterlinien in mm:",
                                        self.canvas.grid_mm, 0.5, 500.0, 1)
        if ok:
            self.canvas.grid_mm = mm
            self.settings.setValue("grid_mm", mm)
            self.a_grid.setChecked(True)
            self.canvas.update()

    def clear_guides(self):
        self.canvas.guides = []
        self.canvas.update()

    def show_layers(self):
        if getattr(self, "_layer_dialog", None) is None:
            self._layer_dialog = gui_extra.LayersDialog(self)
        self._layer_dialog.fill()
        self._layer_dialog.show()
        self._layer_dialog.raise_()

    # --- Werkzeuge
    def set_tool(self, tool: str):
        self.tool_actions[tool].setChecked(True)
        self.canvas.set_tool(tool)
        self.tool_hint.setText(TOOL_HINTS[tool])
        self.brush_row.setVisible(tool in ("erase", "restore"))
        self.wand_row.setVisible(tool == "wand")
        self.wand_contig.setVisible(tool == "wand")
        self.paint_reset.setVisible(tool in PAINT_TOOLS)
        self.select_box.setVisible(tool == "select")
        self.crop_box.setVisible(tool == "crop")
        self.node_box.setVisible(tool == "node")
        self.region_box.setVisible(tool == "region")
        if tool in ("select", "node") and self.canvas.mode not in ("svg", "outline"):
            self.set_view("svg")  # Flächen sieht man nur in der SVG-Ansicht
        if tool == "node":
            only = next(iter(self.selection)) if len(self.selection) == 1 else None
            self._load_nodes(only)
        else:
            self._load_nodes(None)
        self._update_selection()

    def on_canvas_key(self, key: int):
        if key == Qt.Key.Key_Escape:
            if self.canvas.measure is not None:
                self.canvas.measure = None
                self.canvas.update()
            elif self.canvas.tool == "node" and self.node_el is not None:
                self._load_nodes(None)
                self.clear_selection()
            elif self.selection:
                self.clear_selection()
            elif self.canvas.markers:
                self.canvas.set_markers([])
            else:
                self.set_tool("pan")
        elif self.canvas.tool == "select":
            self.delete_selection()
        elif self.canvas.tool == "node":
            self.node_delete()
        elif self.canvas.tool == "region":
            self.region_delete()

    def on_color_picked(self, color: str):
        self.controls["bg_color"].set_value(color)
        self.controls["bg_remove"].set_value(True)
        self.set_tool("pan")
        self.on_param_changed()

    # --- Parameter
    def params(self) -> dict:
        return {k: c.value() for k, c in self.controls.items()}

    def apply_params(self, values: dict, trace: bool = True):
        for key, ctrl in self.controls.items():
            if key in values:
                ctrl.set_value(values[key])
        self._update_visibility()
        if trace:
            self.on_param_changed(preset=True)

    def _update_visibility(self):
        p = self.params()
        laser = p["laser_enable"]
        center = p["clustering"] == "centerline"
        mode = "centerline" if center else (
            ("bw" if p["laser_tones"] <= 1 else "laser") if laser else p["clustering"])
        color, bw, ws = (mode == k for k in ("color", "bw", "watershed"))
        spline = p["mode"] == "spline"
        cut = p["cut_enable"]
        show = {
            "saturation": not laser,
            "laser_tones": laser and not center, "laser_detail": laser and not center,
            "laser_smooth": laser,
            "cut_offset": cut, "cut_close": cut, "cut_smooth": cut, "cut_tolerance": cut,
            "cut_min_area": cut, "cut_largest": cut, "cut_color": cut,
            "cut_kerf": cut, "cut_kerf_inside": cut and p["cut_kerf"] > 0,
            "bg_tolerance": p["bg_remove"], "bg_connected": p["bg_remove"],
            "bg_chroma": p["bg_remove"], "bg_smooth": p["bg_remove"],
            "color_precision": color, "layer_difference": color, "limit_colors": color,
            "max_colors": color and p["limit_colors"], "hierarchical": color or ws,
            "bw_threshold": (bw and not p["bw_adaptive"]) or center, "bw_adaptive": bw,
            "bw_adaptive_t": bw and p["bw_adaptive"], "watershed_detail": ws,
            "center_spur": center,
            "filter_speckle": not center, "optimize": not center,
            "cad_tolerance": p["mode"] == "cad" and not center,
            "shapes": not center, "shape_tolerance": p["shapes"] and not center,
            "corner_threshold": spline or p["mode"] == "cad", "length_threshold": spline and not center,
            "splice_threshold": spline and not center,
        }
        for key, visible in show.items():
            self.controls[key].setVisible(bool(visible))

    def on_param_changed(self, preset: bool = False):
        self._update_visibility()
        if self._restoring:
            return
        if not preset:
            self.preset_combo.setCurrentIndex(-1)
        self.commit(None if preset else self.sender())
        self.stale = True
        if self.live_check.isChecked():
            self.debounce.start()
        self._update_buttons()

    def _update_buttons(self):
        has = self.path is not None
        self.trace_button.setEnabled(has)
        self.trace_button.setText("Tracen ●" if has and self.stale and not self.live_check.isChecked() else "Tracen")
        for w in (self.save_button, self.a_save, self.a_save_outline, self.a_layers, self.a_copy,
                  self.a_dxf, self.a_check, self.a_keep_a, self.a_keep_b, *self.result_actions):
            w.setEnabled(self.result is not None)
        many = len(self.selection) > 1
        for w in (self.b_union, self.b_subtract, self.b_intersect, *self.bool_actions):
            w.setEnabled(many)
        self.select_measure.setText(self._selection_info())
        for a in self.image_actions + [self.a_project]:
            a.setEnabled(has)
        self.a_undo.setEnabled(self.hist_pos > 0)
        self.a_redo.setEnabled(self.hist_pos < len(self.history) - 1)
        self.a_use_a.setEnabled("a" in self.variants)
        self.a_use_b.setEnabled("b" in self.variants)
        self.a_marks.setEnabled(bool(self.canvas.markers))
        sel = bool(self.selection)
        for w in (self.b_sel_delete, self.b_sel_color, self.a_sel_delete, self.a_sel_color):
            w.setEnabled(sel)
        self.b_edits_reset.setEnabled(self._has_edits())
        self.paint_reset.setEnabled(any(op[0] not in engine.GEOM_OPS for op in self.ops))
        self.b_merge.setEnabled(len(self.palette_list.selectedItems()) > 1)
        self.preset_delete.setEnabled(self.preset_combo.currentText() in self.user_presets)
        n = len(self.selection)
        self.select_info.setText("Keine Fläche ausgewählt" if not n else
                                 "1 Fläche ausgewählt" if n == 1 else f"{n} Flächen ausgewählt")

    # --- Vorlagen
    def _fill_presets(self, select: str | None = None):
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(list(engine.PRESETS))
        if self.user_presets:
            self.preset_combo.insertSeparator(self.preset_combo.count())
            self.preset_combo.addItems(sorted(self.user_presets))
        self.preset_combo.setCurrentIndex(self.preset_combo.findText(select) if select else -1)
        self.preset_combo.blockSignals(False)

    def apply_preset(self, name: str):
        if name in self.user_presets:  # eigene Vorlagen stellen alles wieder her
            values = {**engine.DEFAULTS, **self.user_presets[name]}
        else:  # mitgelieferte lassen Laser und Schnittkontur in Ruhe
            values = {k: v for k, v in engine.preset_params(name).items()
                      if not k.startswith(("cut_", "laser_")) and k != "width_mm"}
        self.apply_params(values)

    def save_preset(self):
        current = self.preset_combo.currentText()
        name, ok = QInputDialog.getText(self, "Vorlage speichern", "Name der Vorlage:",
                                        text=current if current in self.user_presets else "")
        name = name.strip()
        if not ok or not name:
            return
        if name in engine.PRESETS:
            QMessageBox.information(self, APP_NAME, "Diesen Namen trägt schon eine mitgelieferte "
                                                    "Vorlage. Bitte einen anderen wählen.")
            return
        if name in self.user_presets and QMessageBox.question(
                self, APP_NAME, f"Die Vorlage „{name}“ überschreiben?") != QMessageBox.StandardButton.Yes:
            return
        self.user_presets[name] = self.params()
        self.settings.setValue("presets", json.dumps(self.user_presets))
        self._fill_presets(name)
        self._update_buttons()

    def delete_preset(self):
        name = self.preset_combo.currentText()
        if name not in self.user_presets or QMessageBox.question(
                self, APP_NAME, f"Die Vorlage „{name}“ löschen?") != QMessageBox.StandardButton.Yes:
            return
        del self.user_presets[name]
        self.settings.setValue("presets", json.dumps(self.user_presets))
        self._fill_presets()
        self._update_buttons()

    # --- Verlauf (Rückgängig / Wiederholen)
    def snapshot(self) -> tuple:
        e = self.edits
        return (tuple(sorted(self.params().items())), tuple(self.ops), frozenset(self.hidden),
                tuple(sorted(self.recolor.items())), frozenset(e["deleted"]),
                tuple(sorted(e["moved"].items())), tuple(sorted(e["colored"].items())), self.edits_sig,
                tuple(sorted(e["paths"].items())), tuple(e["added"]), self._regions_key(),
                tuple(self.layer_order), frozenset(self.locked), tuple(sorted(self.groups.items())))

    def _regions_key(self) -> tuple:
        return tuple((tuple(box), tuple(sorted(rp.items()))) for box, rp in self.regions)

    def _reset_history(self):
        self.history = [self.snapshot()]
        self.hist_pos = 0
        self._hist_key = None
        self.dirty = False

    def commit(self, key=None):
        """Hält den aktuellen Stand fest. Gleicher `key` kurz hintereinander (ein Regler,
        der gezogen wird) ergibt nur einen Schritt."""
        if self._restoring or not self.history:
            return
        snap = self.snapshot()
        if snap == self.history[self.hist_pos]:
            return
        now = time.monotonic()
        del self.history[self.hist_pos + 1:]
        if key is not None and key is self._hist_key and now - self._hist_time < 1.0 and self.hist_pos > 0:
            self.history[self.hist_pos] = snap
        else:
            self.history.append(snap)
            del self.history[:-200]
            self.hist_pos = len(self.history) - 1
        self._hist_key, self._hist_time = key, now
        self.dirty = True
        self._update_buttons()

    def _sync_history(self):
        """Der aktuelle Schritt bekommt den jetzigen Stand, ohne dass ein neuer entsteht."""
        if self.history:
            self.history[self.hist_pos] = self.snapshot()

    def undo(self):
        if self.hist_pos > 0:
            self.hist_pos -= 1
            self._restore(self.history[self.hist_pos])

    def redo(self):
        if self.hist_pos < len(self.history) - 1:
            self.hist_pos += 1
            self._restore(self.history[self.hist_pos])

    def _restore(self, snap: tuple):
        (params, ops, hidden, recolor, deleted, moved, colored, sig,
         paths, added, regions, order, locked, groups) = snap
        old_params, old_ops, old_regions = self.params(), tuple(self.ops), self._regions_key()
        self._restoring = True
        self.apply_params(dict(params), trace=False)
        self._restoring = False
        self.preset_combo.setCurrentIndex(-1)
        self.ops = list(ops)
        self.hidden = set(hidden)
        self.recolor = dict(recolor)
        self.edits = {"deleted": set(deleted), "moved": dict(moved), "colored": dict(colored),
                      "paths": dict(paths), "added": list(added)}
        self.edits_sig = sig
        self.regions = [[tuple(box), dict(rp)] for box, rp in regions]
        self.layer_order, self.locked, self.groups = list(order), set(locked), dict(groups)
        self.selection.clear()
        self._bboxes, self._qpaths = {}, {}
        self._load_nodes(None)
        self._sync_regions()
        self._hist_key = None
        self.dirty = True
        if [o for o in ops if o[0] in engine.GEOM_OPS] != [o for o in old_ops if o[0] in engine.GEOM_OPS]:
            self._update_base()
        if self.path and (self.params() != old_params or tuple(ops) != old_ops or regions != old_regions):
            self.stale = True
            self.start_trace()
        elif self.result:
            self._fill_palette()
            self.refresh_svg()
        self._update_selection()

    # --- Datei
    def open_dialog(self):
        start = self.settings.value("last_dir", os.path.expanduser("~/Pictures"))
        path, _ = QFileDialog.getOpenFileName(
            self, "Bild oder Projekt öffnen", start,
            f"Bilder, SVG und Projekte (*{PROJECT_EXT} *.svg {IMAGE_GLOBS});;{IMAGE_FILTER};;"
            f"SVG (*.svg);;Projekte (*{PROJECT_EXT})")
        if path:
            self.open_path(path)

    def open_path(self, path: str):
        low = path.lower()
        if low.endswith(".json"):
            self.load_config(path)
            return
        if not self.confirm_discard():
            return
        if low.endswith(PROJECT_EXT):
            self.load_project(path)
        elif low.endswith(".svg"):
            self.import_svg(path)
        else:
            self._open_image(path)

    # --- ungespeicherte Änderungen, automatische Sicherung
    def _ask_unsaved(self) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("Es gibt ungespeicherte Änderungen.")
        box.setInformativeText("Einstellungen, Radierungen und bearbeitete Flächen gehen verloren, wenn "
                               "sie nicht als Projekt gespeichert werden.")
        save = box.addButton("Projekt speichern …", QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton("Verwerfen", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return "save" if box.clickedButton() is save else "discard" if box.clickedButton() is discard else "cancel"

    def confirm_discard(self) -> bool:
        """Fragt bei ungespeicherten Änderungen nach. Liefert False, wenn abgebrochen wurde."""
        if not self.dirty or not self.path or self.headless or not self.pref("warn_unsaved"):
            return True
        answer = self._ask_unsaved()
        if answer == "save":
            return self.save_project()
        return answer == "discard"

    def _autosave_path(self) -> str | None:
        return os.path.join(self.data_dir, "autosave" + PROJECT_EXT) if self.data_dir else None

    def autosave(self):
        """Sichert den Stand regelmäßig, damit er nach einem Absturz wiederhergestellt werden kann."""
        target = self._autosave_path()
        if not target or not self.dirty or not self.path or not self.pref("autosave"):
            return
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            self._write_project(target, origin=self.project_path or self.path)
        except OSError:
            pass

    def _drop_autosave(self):
        target = self._autosave_path()
        if target and os.path.exists(target):
            try:
                os.remove(target)
            except OSError:
                pass

    def offer_recovery(self) -> bool:
        """Bietet beim Start an, eine automatisch gesicherte Sitzung wiederherzustellen."""
        target = self._autosave_path()
        if not target or not os.path.isfile(target):
            return False
        try:
            with zipfile.ZipFile(target) as z:
                origin = json.loads(z.read("project.json")).get("origin", "")
            when = time.strftime("%d.%m.%Y %H:%M", time.localtime(os.path.getmtime(target)))
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            self._drop_autosave()
            return False
        if not self._ask_recovery(os.path.basename(origin) or "unbenannt", when):
            self._drop_autosave()
            return False
        self.load_project(target, recovered=origin)
        return True

    def _ask_recovery(self, name: str, when: str) -> bool:
        return QMessageBox.question(
            self, APP_NAME, f"SVG Tracer wurde zuletzt nicht sauber beendet.\n\nEs gibt eine automatische "
            f"Sicherung von „{name}“ ({when}). Wiederherstellen?") == QMessageBox.StandardButton.Yes

    # --- zuletzt geöffnet
    def recent(self) -> list[str]:
        try:
            items = json.loads(self.settings.value("recent", "[]") or "[]")
        except ValueError:
            items = []
        return [p for p in items if isinstance(p, str) and os.path.isfile(p)]

    def thumb_path(self, path: str) -> str | None:
        if not self.data_dir:
            return None
        import hashlib
        return os.path.join(self.data_dir, "thumbs", hashlib.md5(path.encode("utf-8")).hexdigest() + ".png")

    def _remember(self, path: str):
        if not self.data_dir or not path:
            return
        items = [path] + [p for p in self.recent() if p != path]
        self.settings.setValue("recent", json.dumps(items[:16]))
        thumb = self.thumb_path(path)
        try:
            os.makedirs(os.path.dirname(thumb), exist_ok=True)
            if self.canvas._orig is not None:
                self.canvas._orig.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation).save(thumb, "PNG")
        except OSError:
            pass
        self._fill_recent()

    def _fill_recent(self):
        self.recent_menu.clear()
        items = self.recent()
        for path in items[:12]:
            thumb = self.thumb_path(path)
            a = self.recent_menu.addAction(os.path.basename(path))
            a.setToolTip(path)
            if thumb and os.path.isfile(thumb):
                a.setIcon(QIcon(thumb))
                a.setIconVisibleInMenu(True)
            a.triggered.connect(lambda _=False, q=path: self.open_path(q))
        if items:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction("Übersicht mit Vorschaubildern …").triggered.connect(
                lambda _=False: gui_extra.RecentDialog(self).exec())
            self.recent_menu.addAction("Liste leeren").triggered.connect(self._clear_recent)
        else:
            self.recent_menu.addAction("Noch nichts geöffnet").setEnabled(False)

    def _clear_recent(self):
        self.settings.setValue("recent", "[]")
        self._fill_recent()

    # --- SVG importieren
    def import_svg(self, path: str, project: dict | None = None, project_path: str | None = None,
                   text: str | None = None):
        try:
            if text is None:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            data = svgimport.load(text)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, APP_NAME, f"Die SVG konnte nicht geöffnet werden.\n\n{exc}")
            return
        w, h = data["size"]
        f = min(2400 / max(w, h), 8.0) if max(w, h) < 2400 else 2400 / max(w, h) if max(w, h) > 4800 else 1.0
        size = (max(1, round(w * f)), max(1, round(h * f)))
        img = QImage(size[0], size[1], QImage.Format.Format_RGBA8888)
        img.fill(QColor("#ffffff"))
        result = engine.TraceResult(data["paths"], (w, h), size)
        painter = QPainter(img)
        QSvgRenderer(QByteArray(engine.build_svg(result).encode("utf-8"))).render(painter)
        painter.end()
        folder = tempfile.TemporaryDirectory(prefix="svgtracer-")
        target = os.path.join(folder.name, os.path.splitext(os.path.basename(path))[0] + ".png")
        img.save(target, "PNG")
        import hashlib
        result.sig = "svg" + hashlib.md5(text.encode("utf-8")).hexdigest()[:13]
        count: dict = {}
        for fill, el in result.paths:
            n, wgt = count.get(fill, (0, 0))
            count[fill] = (n + 1, wgt + len(el))
        result.palette = sorted(((c, n, wgt) for c, (n, wgt) in count.items()), key=lambda t: -t[2])
        self._tmpdirs = [folder]
        self._open_image(target, project, project_path,
                         imported={"text": text, "result": result, "width_mm": data["width_mm"],
                                   "name": path})

    def _open_image(self, path: str, project: dict | None = None, project_path: str | None = None,
                    imported: dict | None = None):
        try:
            im = engine.load_image(path)
        except Exception as exc:
            QMessageBox.warning(self, APP_NAME, f"Das Bild konnte nicht geladen werden.\n\n{exc}")
            return
        self.path = path
        self.project_path = project_path
        self.source = im
        self.result = None
        self.hidden.clear()
        self.recolor.clear()
        self.ops = []
        self.edits = engine.new_edits()
        self.edits_sig = ""
        self._edit_ref = {}
        self.selection.clear()
        self.variants.clear()
        self.palette_list.clear()
        self.regions = []
        self.layer_order, self.locked, self.groups = [], set(), {}
        self.imported = imported
        self.canvas.guides = []
        self.canvas.set_markers([])
        self._load_nodes(None)
        self._bboxes, self._qpaths, self._geo_sig = {}, {}, None
        if project:
            self._restoring = True
            self.apply_params({**engine.DEFAULTS, **{k: v for k, v in project.get("params", {}).items()
                                                    if k in engine.DEFAULTS}}, trace=False)
            self._restoring = False
            self.preset_combo.setCurrentIndex(-1)
            self.ops = list(engine.normalize_ops(project.get("ops", [])))
            self.hidden = set(project.get("hidden", []))
            self.recolor = dict(project.get("recolor", {}))
            e = project.get("edits", {})
            self.edits = {"deleted": {int(i) for i in e.get("deleted", [])},
                          "moved": {int(i): (float(v[0]), float(v[1])) for i, v in e.get("moved", {}).items()},
                          "colored": {int(i): str(c) for i, c in e.get("colored", {}).items()},
                          "paths": {int(i): str(d) for i, d in e.get("paths", {}).items()},
                          "added": [(str(c), str(d)) for c, d in e.get("added", [])]}
            self.edits_sig = e.get("sig", "") if self._has_edits() else ""
            self._edit_ref = {int(i): (str(v[0]), tuple(v[1])) for i, v in e.get("ref", {}).items()}
            self.regions = [[tuple(float(v) for v in box), dict(rp)] for box, rp in project.get("regions", [])]
            self.layer_order = [str(c) for c in project.get("layer_order", [])]
            self.locked = set(project.get("locked", []))
            self.groups = dict(project.get("groups", {}))
            self.canvas.guides = [[str(a), float(v)] for a, v in project.get("guides", [])]
            self.material_row.set_value(project.get("material", ""))
            self.material = self.material_row.value() or None
            self.canvas.material = self.material
        shown = project_path or (imported["name"] if imported else path)
        if not project_path and not imported:
            self.settings.setValue("last_dir", os.path.dirname(path))
        self._sync_regions()
        self.canvas.set_original(None)
        self._update_base(first=True)
        self.setWindowTitle(f"{os.path.basename(shown)} – {APP_NAME}")
        self.setWindowFilePath(shown)
        self._reset_history()
        self._remember(shown)
        config = engine.config_path(path)
        if not project and not imported and self.a_autoconfig.isChecked() and os.path.isfile(config):
            # zum Bild gehörende Export-Konfiguration: gleich wieder anwenden (löst den Trace aus)
            if self.load_config(config):
                self.statusBar().showMessage(
                    f"Zugehörige Konfiguration geladen: {os.path.basename(config)}  ·  "
                    "⌘Z stellt die vorigen Einstellungen wieder her", 9000)
                return
        self.start_trace()

    def _update_base(self, first: bool = False):
        """Zeigt das Bild so, wie es nach Zuschneiden, Drehen und Spiegeln aussieht."""
        im = engine.apply_geometry(self.source, self.ops)
        qimg = QImage(im.tobytes(), im.width, im.height, im.width * 4,
                      QImage.Format.Format_RGBA8888).copy()
        old = self.canvas._orig
        same = old is not None and (old.width(), old.height()) == (im.width, im.height)
        if first:
            self.canvas.set_original(qimg)
        else:
            self.canvas.set_base(qimg, refit=not same)
            self.canvas.set_svg(None)
        if not same:  # gemerkte Varianten passen nicht mehr aufs Bild
            self.variants.clear()
            for name in ("a", "b"):
                self.canvas.set_svg(None, name=name)
        self.stats_label.setText(f"{im.width} × {im.height} px")

    def dragEnterEvent(self, e):
        self.canvas.dragEnterEvent(e)

    def dropEvent(self, e):
        self.canvas.dropEvent(e)

    # --- Projekt
    def save_project(self) -> bool:
        if not self.path:
            return False
        suggestion = self.project_path or self._stem() + PROJECT_EXT
        path, _ = QFileDialog.getSaveFileName(self, "Projekt speichern", suggestion,
                                              f"SVG-Tracer-Projekt (*{PROJECT_EXT})")
        if not path:
            return False
        if not path.lower().endswith(PROJECT_EXT):
            path += PROJECT_EXT
        try:
            self._write_project(path)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Das Projekt konnte nicht gespeichert werden.\n\n{exc}")
            return False
        self.project_path = path
        self.dirty = False
        self._drop_autosave()
        self._remember(path)
        self.setWindowTitle(f"{os.path.basename(path)} – {APP_NAME}")
        self.setWindowFilePath(path)
        self.statusBar().showMessage(f"Projekt gespeichert: {path}", 5000)
        return True

    def _write_project(self, path: str, origin: str | None = None):
        e = self.edits
        image_name = "image" + os.path.splitext(self.path)[1].lower()
        data = {
            "version": 2, "image": image_name, "source_name": os.path.basename(self.path),
            "params": self.params(), "ops": self.ops,
            "hidden": sorted(self.hidden), "recolor": self.recolor,
            "edits": {"deleted": sorted(e["deleted"]), "moved": {str(i): list(v) for i, v in e["moved"].items()},
                      "colored": {str(i): c for i, c in e["colored"].items()},
                      "paths": {str(i): d for i, d in e["paths"].items()},
                      "added": [list(t) for t in e["added"]], "sig": self.edits_sig,
                      "ref": {str(i): [c, list(b)] for i, (c, b) in self._edit_ref.items()}},
            "regions": [[list(box), rp] for box, rp in self.regions],
            "layer_order": self.layer_order, "locked": sorted(self.locked), "groups": self.groups,
            "guides": self.canvas.guides,
            "material": self.material or "",
        }
        if origin is not None:
            data["origin"] = origin
        if self.imported:
            data["import"] = "import.svg"
            data["import_name"] = os.path.basename(self.imported["name"])
        with open(self.path, "rb") as fh:
            image = fh.read()
        tmp = path + ".tmp"
        with zipfile.ZipFile(tmp, "w") as z:
            z.writestr("project.json", json.dumps(data, indent=1), zipfile.ZIP_DEFLATED)
            z.writestr(image_name, image, zipfile.ZIP_STORED)
            if self.imported:
                z.writestr("import.svg", self.imported["text"], zipfile.ZIP_DEFLATED)
        os.replace(tmp, path)

    def load_project(self, path: str, recovered: str | None = None):
        """Öffnet ein Projekt. `recovered` ist bei einer automatischen Sicherung der
        ursprüngliche Speicherort (leer, wenn es noch keinen gab)."""
        try:
            with zipfile.ZipFile(path) as z:
                data = json.loads(z.read("project.json"))
                name = os.path.basename(str(data["image"]))
                folder = tempfile.TemporaryDirectory(prefix="svgtracer-")
                target = os.path.join(folder.name, name)
                with open(target, "wb") as fh:
                    fh.write(z.read(name))
                svg_text = z.read("import.svg").decode("utf-8") if data.get("import") else None
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
            QMessageBox.warning(self, APP_NAME, f"Das Projekt konnte nicht geladen werden.\n\n{exc}")
            return
        shown = path
        if recovered is not None:
            shown = recovered if recovered.lower().endswith(PROJECT_EXT) and os.path.isfile(recovered) else None
        else:
            self.settings.setValue("last_dir", os.path.dirname(path))
        if svg_text is not None:
            self.import_svg(data.get("import_name") or "import.svg", data, shown, text=svg_text)
        else:
            self._tmpdirs = [folder]  # das vorige Bild wird nicht mehr gebraucht
            self._open_image(target, data, shown)
        if recovered is not None:
            self.dirty = True
            self.setWindowTitle(f"{os.path.basename(recovered) or 'Wiederhergestellt'} (wiederhergestellt) – {APP_NAME}")

    # --- Bildbearbeitung
    def add_op(self, op):
        if not self.path:
            return
        geom = op[0] in engine.GEOM_OPS
        self.ops.append(op)
        if geom:
            self.selection.clear()
            self._update_base()
            self._update_selection()
        self.commit()
        self.stale = True
        if geom or self.live_check.isChecked():
            self.start_trace()
        else:
            self._update_buttons()

    def _set_ops(self, ops: list):
        if ops == self.ops or not self.path:
            return
        geom_changed = [o for o in ops if o[0] in engine.GEOM_OPS] != [o for o in self.ops if o[0] in engine.GEOM_OPS]
        self.ops = ops
        if geom_changed:
            self._update_base()
        self.commit()
        self.stale = True
        self.start_trace()

    def clear_erasures(self):
        self._set_ops([op for op in self.ops if op[0] in engine.GEOM_OPS])

    def clear_ops(self):
        self._set_ops([])

    # --- Tracing
    def start_trace(self, final: bool = False):
        self.debounce.stop()
        if not self.path:
            return
        self.job += 1
        if self.imported:  # geöffnete SVG: nichts zu tracen
            self._show_import()
            return
        p = self.params()
        if self.bypass:
            p[self.bypass] = engine.DEFAULTS[self.bypass]
        if self.regions:
            p["_regions"] = self._regions_key()
        size = self.canvas._img_size()
        draft = (not final and self.a_draft.isChecked() and self.canvas.mode != "prepared"
                 and engine.needs_draft(size, engine.effective_params(p, size)))
        self.client.request(self.job, self.path, p, self.canvas.mode == "prepared", tuple(self.ops), draft)
        self.canvas.set_busy(True)
        self._update_buttons()

    def _show_import(self):
        from dataclasses import replace
        p = self.params()
        width = float(p["width_mm"]) if (p["laser_enable"] or p["cut_enable"]) else self.imported["width_mm"]
        result = replace(self.imported["result"], width_mm=width)
        self.on_result(self.job, result, {"prepared": None, "mask": None, "draft": False})

    def on_result(self, job_id: int, result, extra):
        if job_id != self.job:
            return
        if extra.get("draft"):
            # nur anzeigen – Export, Palette und Flächen bleiben beim letzten vollen Ergebnis
            self.canvas.set_svg(engine.build_svg(result, self.hidden, self.recolor, preview=True,
                                                 outline=self.canvas.mode == "outline").encode("utf-8"), 0.0)
            self.stats_label.setText("Schnellvorschau – volle Auflösung wird berechnet …")
            self.start_trace(final=True)
            return
        self.result = result
        self.stale = False
        self.canvas.set_busy(False)
        if extra["prepared"]:
            w, h, raw = extra["prepared"]
            self.canvas.set_prepared(QImage(raw, w, h, w * 4, QImage.Format.Format_RGBA8888).copy())
        if extra["mask"]:
            w, h, raw = extra["mask"]
            self.canvas.set_mask(QImage(raw, w, h, w, QImage.Format.Format_Grayscale8).copy())
        else:
            self.canvas.set_mask(None)
        if self._has_edits() and result.sig != self.edits_sig:
            # Die Elemente des neuen Traces sind andere – Änderungen so weit wie möglich übertragen
            kept, lost = self._carry_edits(result)
            self._sync_history()
            if lost:
                self.statusBar().showMessage(
                    f"Neuer Trace: {kept} Flächen-Änderungen übernommen, {lost} ließen sich nicht mehr "
                    "zuordnen (Rückgängig stellt den vorigen Stand wieder her).", 9000)
            elif kept:
                self.statusBar().showMessage(f"Neuer Trace: {kept} Flächen-Änderungen übernommen.", 6000)
        if result.sig != self._geo_sig:
            self._geo_sig, self._bboxes, self._qpaths = result.sig, {}, {}
            self.selection.clear()
            self._load_nodes(None)
        self.canvas.set_markers([])
        per = result.out_size[0] / float(self.params()["width_mm"])
        if abs(per - self.canvas.px_per_mm) > 1e-9:
            self.canvas.px_per_mm = per
            self.canvas.update()
        self._fill_palette()
        self.refresh_svg()
        self._update_selection()

    def _ref_box(self, result, i: int):
        """Umschließende Box eines Elements in Originalpixeln."""
        bb = vector.bbox(vector.element_subs(result.paths[i][1]))
        if bb is None:
            return None
        k = result.trace_size[0] / result.out_size[0]
        return tuple(round(v / k, 2) for v in bb)

    def _note_edit_refs(self):
        """Merkt sich, wo die bearbeiteten Elemente liegen, um sie nach einem neuen Trace wiederzufinden."""
        r, e = self.result, self.edits
        if not r:
            return
        used = set(e["deleted"]) | set(e["moved"]) | set(e["colored"]) | set(e["paths"])
        ref = {}
        for i in used:
            if i < len(r.paths):
                ref[i] = self._edit_ref.get(i) if (i in self._edit_ref and self.edits_sig == r.sig) else None
                if ref[i] is None:
                    box = self._ref_box(r, i)
                    if box is not None:
                        ref[i] = (r.paths[i][0], box)
                    else:
                        del ref[i]
        self._edit_ref = ref

    def _carry_edits(self, result) -> tuple[int, int]:
        """Überträgt Flächen-Änderungen auf einen neuen Trace: Jedes bearbeitete Element wird
        über Farbe und Lage wiedergefunden. Liefert (übernommen, verloren)."""
        old, ref = self.edits, self._edit_ref
        new = engine.new_edits()
        k = result.trace_size[0] / result.out_size[0]
        old_k = getattr(self, "_edit_k", k) or k
        f = k / old_k
        by_color: dict = {}
        for j, (fill, el) in enumerate(result.paths):
            by_color.setdefault(fill, []).append(j)
        boxes: dict = {}
        taken: set = set()
        mapping: dict = {}
        for i, (fill, box) in sorted(ref.items()):
            best = None
            area = max(1e-6, (box[2] - box[0]) * (box[3] - box[1]))
            for j in by_color.get(fill, ()):
                if j in taken:
                    continue
                if j not in boxes:
                    boxes[j] = self._ref_box(result, j)
                b = boxes[j]
                if b is None:
                    continue
                iw = min(box[2], b[2]) - max(box[0], b[0])
                ih = min(box[3], b[3]) - max(box[1], b[1])
                if iw <= 0 or ih <= 0:
                    continue
                union = area + (b[2] - b[0]) * (b[3] - b[1]) - iw * ih
                score = iw * ih / max(union, 1e-6)
                if score >= 0.6 and (best is None or score > best[0]):
                    best = (score, j)
            if best:
                mapping[i] = best[1]
                taken.add(best[1])
        used = set(old["deleted"]) | set(old["moved"]) | set(old["colored"]) | set(old["paths"])
        n_old = getattr(self, "_edit_n", len(result.paths))
        added_map = {}
        for j, (color, d) in enumerate(old["added"]):
            if f != 1.0:
                d = vector.subs_d(vector.transform_subs(vector.parse_d(d), f), 2)
            new["added"].append((color, d))
            added_map[n_old + j] = len(result.paths) + j
        lost = 0
        for i in used:
            j = mapping.get(i, added_map.get(i))
            if j is None:
                lost += 1
                continue
            if i in old["deleted"]:
                new["deleted"].add(j)
            if i in old["moved"]:
                new["moved"][j] = (round(old["moved"][i][0] * f, 3), round(old["moved"][i][1] * f, 3))
            if i in old["colored"]:
                new["colored"][j] = old["colored"][i]
            if i in old["paths"]:
                d = old["paths"][i]
                if f != 1.0:
                    d = vector.subs_d(vector.transform_subs(vector.parse_d(d), f), 2)
                new["paths"][j] = d
        self.edits = new
        self.result = result
        self.edits_sig = result.sig if self._has_edits() else ""
        self._edit_ref = {}
        self._edit_k, self._edit_n = k, len(result.paths)
        self._note_edit_refs()
        return len(used) - lost + len(new["added"]), lost

    def on_failed(self, message: str):
        self.canvas.set_busy(False)
        self.stats_label.setText(f"Fehler: {message}")

    def set_view(self, mode: str):
        for a in self.view_group.actions():
            if a.data() == mode:
                a.setChecked(True)
        self.canvas.set_mode(mode)
        if self.result:
            if mode == "prepared" and self.canvas._prepared is None:
                self.start_trace()
            self.refresh_svg()
        if mode == "ab" and "a" not in self.variants:
            self.statusBar().showMessage("Für den A/B-Vergleich zuerst einen Stand merken: "
                                         "Ansicht → „Aktuellen Stand als A merken“ (⇧⌘A).", 8000)

    def current_svg(self, outline: bool = False, preview: bool = False, material: str | None = None) -> str:
        return engine.build_svg(self.result, self.hidden, self.recolor, outline=outline,
                                preview=preview, edits=self.edits, material=material,
                                layers=self._layers())

    def _layers(self) -> dict | None:
        return {"order": self.layer_order, "groups": self.groups} if self.layer_order else None

    def _preview_svg(self) -> str:
        r = self.result
        if self.canvas.mode == "outline":
            return self.current_svg(True, preview=True)
        material = self.material if self.canvas.mode in ("svg", "split") else None
        lines = bool(r.paths) and "stroke=" in r.paths[0][1]
        if material or r.cut or lines:
            return self.current_svg(preview=True, material=material)
        return self.current_svg()

    def refresh_svg(self):
        if not self.result:
            return
        r = self.result
        final = self.current_svg()
        self.canvas.set_svg(self._preview_svg().encode("utf-8"), r.cut_margin)
        pal = [t for t in engine.final_palette(r, self.recolor, self.edits) if t[0] not in self.hidden]
        tw, th = r.trace_size
        self.stats_label.setText(
            f"{fmt_int(sum(n for _, n, _ in pal))} Pfade  ·  {fmt_int(len(pal))} "
            f"{'Farbe' if len(pal) == 1 else 'Farben'}  ·  "
            f"{fmt_int(r.node_count)} Knoten  ·  {fmt_size(len(final.encode('utf-8')))}  ·  "
            + (f"SVG geöffnet ({tw:g} × {th:g})" if self.imported else
               f"getract in {tw} × {th} px  ·  " + f"{r.elapsed:.1f} s".replace(".", ","))
            + self._shape_info() + self._laser_info())
        self._update_buttons()

    def _shape_info(self) -> str:
        names = {"circle": ("Kreis", "Kreise"), "ellipse": ("Ellipse", "Ellipsen"),
                 "rect": ("Rechteck", "Rechtecke"), "poly": ("Vieleck", "Vielecke")}
        parts = [f"{n} {names[k][0] if n == 1 else names[k][1]}" for k, n in self.result.shapes.items() if k in names]
        return ("  ·  erkannt: " + ", ".join(parts)) if parts else ""

    def _laser_info(self) -> str:
        r = self.result
        total = r.total_mm()
        if not total:
            return ""
        lines = "1 Schnittlinie" if len(r.cut) == 1 else f"{len(r.cut)} Schnittlinien"
        return f"  ·  {lines}  ·  " + f"{total[0]:.1f} × {total[1]:.1f} mm".replace(".", ",")

    def on_material_changed(self):
        self.material = self.material_row.value() or None
        self.canvas.material = self.material
        if self.material and self.canvas.mode not in ("svg", "split"):
            self.set_view("svg")
        else:
            self.refresh_svg()
            self.canvas.update()

    # --- A/B-Vergleich
    def keep_variant(self, slot: str):
        if not self.result:
            return
        self.variants[slot] = self.params()
        self.canvas.set_svg(self.current_svg(preview=True).encode("utf-8"), self.result.cut_margin, name=slot)
        self.statusBar().showMessage(
            f"Stand {slot.upper()} gemerkt. In der Ansicht „A/B“ (⌘6) steht er dem "
            f"{'aktuellen Ergebnis' if slot == 'a' and 'b' not in self.variants else 'anderen Stand'} gegenüber.", 6000)
        self._update_buttons()

    def use_variant(self, slot: str):
        if slot in self.variants:
            self.apply_params(self.variants[slot])

    # --- Palette
    def _fill_palette(self):
        if getattr(self, "_layer_dialog", None) is not None and self._layer_dialog.isVisible():
            self._layer_dialog.fill()
        pal = engine.final_palette(self.result, self.recolor, self.edits)
        self.palette_list.blockSignals(True)
        self.palette_list.clear()
        for color, count, _ in pal[:PALETTE_LIMIT]:
            item = QListWidgetItem(swatch(color), f"{color}   ·   {fmt_int(count)} Pfade")
            item.setData(Qt.ItemDataRole.UserRole, color)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked if color in self.hidden else Qt.CheckState.Checked)
            self.palette_list.addItem(item)
        self.palette_list.blockSignals(False)
        if len(pal) > PALETTE_LIMIT:
            self.palette_hint.setText(
                f"{fmt_int(len(pal))} Farben – angezeigt werden die {PALETTE_LIMIT} größten. "
                "„Ähnliche Farben zusammenführen“ oder „Farbanzahl begrenzen“ macht die Liste überschaubar.")
        else:
            self.palette_hint.setText("Häkchen blendet eine Farbe aus, Doppelklick ersetzt sie. "
                                      "Mehrere markieren, um sie zusammenzuführen.")
        self._update_buttons()

    def _palette_changed(self):
        self._fill_palette()
        self.refresh_svg()
        self.commit()

    def on_palette_toggled(self, item: QListWidgetItem):
        color = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.hidden.discard(color)
        else:
            self.hidden.add(color)
        self.refresh_svg()
        self.commit()

    def _recolor_group(self, old: str, new: str):
        """Alles, was derzeit in `old` erscheint, bekommt die Farbe `new`."""
        if old == new:
            return
        for color, _, _ in self.result.palette:
            if self.recolor.get(color, color) == old:
                self.recolor[color] = new
        colored = self.edits["colored"]
        for i, c in colored.items():
            if c == old:
                colored[i] = new
        if old in self.hidden:
            self.hidden.discard(old)
            self.hidden.add(new)

    def on_palette_recolor(self, item: QListWidgetItem):
        color = item.data(Qt.ItemDataRole.UserRole)
        chosen = QColorDialog.getColor(QColor(color), self, "Farbe ersetzen")
        if not chosen.isValid():
            return
        self._recolor_group(color, chosen.name().upper())
        self._palette_changed()

    def merge_selected(self):
        colors = [self.palette_list.item(i).data(Qt.ItemDataRole.UserRole)
                  for i in range(self.palette_list.count()) if self.palette_list.item(i).isSelected()]
        if len(colors) < 2:
            return
        for color in colors[1:]:  # die Liste ist nach Größe sortiert
            self._recolor_group(color, colors[0])
        self._palette_changed()

    def merge_similar(self):
        if not self.result:
            return
        pal = engine.final_palette(self.result, self.recolor, self.edits)
        mapping = engine.merge_similar(pal, int(self.merge_row.value()))
        for color, head in mapping.items():
            self._recolor_group(color, head)
        self._palette_changed()
        self.statusBar().showMessage(
            f"{fmt_int(len(mapping))} Farben zusammengeführt – es bleiben {fmt_int(len(pal) - len(mapping))}."
            if mapping else "Keine ähnlichen Farben gefunden – höhere Ähnlichkeit wählen.", 5000)

    def _palette_reset(self, colors_too: bool):
        self.hidden.clear()
        if colors_too:
            self.recolor.clear()
        if self.result:
            self._palette_changed()

    # --- einzelne Flächen
    def _has_edits(self) -> bool:
        return any(self.edits.values())

    def _element(self, i: int):
        return engine.element(self.result, self.edits, i)

    def _bbox(self, i: int):
        """(Box, ist Linie) eines Elements – mit ersetztem Pfad, ohne Verschiebung."""
        hit = self._bboxes.get(i)
        if hit is None:
            item = self._element(i)
            hit = (vector.bbox(vector.element_subs(item[1])), "stroke=" in item[1]) if item else (None, False)
            self._bboxes[i] = hit
        return hit

    def _forget_geo(self, i: int):
        self._bboxes.pop(i, None)
        self._qpaths.pop(i, None)

    def _qpath(self, i: int) -> QPainterPath:
        path = self._qpaths.get(i)
        if path is None:
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.WindingFill)
            item = self._element(i)
            for start, segs, closed in (vector.element_subs(item[1]) if item else ()):
                path.moveTo(*start)
                for seg in segs:
                    path.lineTo(*seg) if len(seg) == 2 else path.cubicTo(*seg)
                if closed:
                    path.closeSubpath()
            self._qpaths[i] = path
        return path

    def pick_element(self, x: float, y: float, additive: bool) -> bool:
        """Klick mit dem Flächen-Werkzeug. Liefert, ob eine ausgewählte Fläche getroffen wurde."""
        r = self.result
        if not r or self.canvas.mode not in ("svg", "outline", "split"):
            return False
        k = r.trace_size[0] / r.out_size[0]
        tol = 5 * k / self.canvas.zoom
        found = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor) if not self._bboxes else None
        waiting = not self._bboxes
        items = engine.ordered_elements(r, self.hidden, self.recolor, self.edits, self._layers())
        for i, final, _, (dx, dy) in reversed(items):  # oberste Fläche zuerst
            if final in self.locked:
                continue
            bb, line = self._bbox(i)
            if bb is None:
                continue
            qx, qy = x * k - dx, y * k - dy
            pad = tol if line else 0.0
            if not (bb[0] - pad <= qx <= bb[2] + pad and bb[1] - pad <= qy <= bb[3] + pad):
                continue
            path = self._qpath(i)
            if line:
                stroker = QPainterPathStroker()
                stroker.setWidth(2 * tol)
                hit = stroker.createStroke(path).contains(QPointF(qx, qy))
            else:
                hit = path.contains(QPointF(qx, qy))
            if hit:
                found = i
                break
        if waiting:
            QApplication.restoreOverrideCursor()
        if self.canvas.tool == "node":
            if found is not None:
                self.selection = {found}
                self._load_nodes(found)
            self._update_selection()
            return found is not None
        if found is None:
            if not additive:
                self.selection.clear()
        elif additive:
            self.selection.symmetric_difference_update({found})
        elif found not in self.selection:
            self.selection = {found}
        self._update_selection()
        return found is not None and found in self.selection

    def _update_selection(self):
        r = self.result
        if not r or self.canvas.tool != "select":
            self.canvas.set_selection([], 1.0)
        else:
            moved = self.edits["moved"]
            paths = [self._qpath(i).translated(*moved.get(i, (0.0, 0.0))) for i in sorted(self.selection)
                     if self._element(i) is not None]
            self.canvas.set_selection(paths, r.trace_size[0] / r.out_size[0])
        self._update_buttons()

    def _edits_changed(self):
        self.edits_sig = self.result.sig if self._has_edits() else ""
        self._edit_k = self.result.trace_size[0] / self.result.out_size[0]
        self._edit_n = len(self.result.paths)
        self._note_edit_refs()
        self._fill_palette()
        self.refresh_svg()
        self._update_selection()
        self.commit()

    def clear_selection(self):
        self.selection.clear()
        self._update_selection()

    def delete_selection(self):
        if not self.selection or not self.result:
            return
        self.edits["deleted"] |= self.selection
        self.selection.clear()
        self._edits_changed()

    def recolor_selection(self):
        if not self.selection or not self.result:
            return
        first = min(self.selection)
        base = self._element(first)[0]
        start = self.edits["colored"].get(first) or self.recolor.get(base, base)
        chosen = QColorDialog.getColor(QColor(start), self, "Fläche umfärben")
        if not chosen.isValid():
            return
        for i in self.selection:
            self.edits["colored"][i] = chosen.name().upper()
        self._edits_changed()

    def move_selection(self, dx: float, dy: float):
        if not self.selection or not self.result:
            return
        k = self.result.trace_size[0] / self.result.out_size[0]
        moved = self.edits["moved"]
        for i in self.selection:
            ox, oy = moved.get(i, (0.0, 0.0))
            moved[i] = (round(ox + dx * k, 3), round(oy + dy * k, 3))
        self._edits_changed()

    def clear_edits(self):
        if not self._has_edits():
            return
        self.edits = engine.new_edits()
        self.selection.clear()
        self._bboxes, self._qpaths = {}, {}
        self._load_nodes(None)
        if self.result:
            self._edits_changed()

    # --- Maße der Auswahl
    def _selection_info(self) -> str:
        r = self.result
        if not r or not self.selection:
            return ""
        mm = float(self.params()["width_mm"]) / r.trace_size[0]  # mm je Trace-Einheit
        area = length = 0.0
        for i in self.selection:
            item = self._element(i)
            if not item:
                continue
            signed = 0.0
            for sub in vector.element_subs(item[1]):
                pts = vector.flatten(sub, 1.0, 16)
                length += vector.path_length(pts, sub[2])
                if sub[2]:
                    signed += vector.signed_area(pts)
            area += abs(signed)
        text = f"Umfang {length * mm:.1f} mm"
        if area > 0:
            text = f"Fläche {area * mm * mm:.1f} mm²  ·  " + text
        return text.replace(".", ",")

    # --- Knoten-Editor
    def _load_nodes(self, i: int | None):
        self.node_el = i
        self.node_active = None
        self.node_subs = []
        if i is not None and self.result:
            item = self._element(i)
            if item:
                self.node_subs = [[start, list(segs), closed] for start, segs, closed in vector.element_subs(item[1])]
        self._show_nodes()

    def _anchors(self) -> list:
        """[(Teilpfad, Nummer)] – Nummer 0 ist der Startpunkt, j der Endpunkt von Segment j-1.
        Fällt bei geschlossenen Pfaden der letzte Endpunkt auf den Start, zählt er nicht eigens."""
        out = []
        for si, (start, segs, closed) in enumerate(self.node_subs):
            out.append((si, 0))
            n = len(segs)
            for j in range(1, n + 1):
                if j == n and closed and math.hypot(segs[-1][-2] - start[0], segs[-1][-1] - start[1]) < 1e-6:
                    continue
                out.append((si, j))
        return out

    def _anchor_pos(self, si: int, j: int):
        start, segs, _ = self.node_subs[si]
        return start if j == 0 else (segs[j - 1][-2], segs[j - 1][-1])

    def _anchor_handles(self, si: int, j: int) -> list:
        """Anfasser eines Ankers: [(„in“/„out“, Segmentnummer)]."""
        start, segs, closed = self.node_subs[si]
        n = len(segs)
        out = []
        wraps = closed and n and math.hypot(segs[-1][-2] - start[0], segs[-1][-1] - start[1]) < 1e-6
        incoming = (j - 1) if j >= 1 else (n - 1 if wraps else None)
        outgoing = j if j < n else None
        if incoming is not None and len(segs[incoming]) == 6:
            out.append(("in", incoming))
        if outgoing is not None and len(segs[outgoing]) == 6:
            out.append(("out", outgoing))
        return out

    def _show_nodes(self):
        r = self.result
        if self.node_el is None or not r or not self.node_subs:
            self.canvas.nodes = None
            self.canvas.update()
            self._update_node_info()
            return
        outline = QPainterPath()
        for start, segs, closed in self.node_subs:
            outline.moveTo(*start)
            for seg in segs:
                outline.lineTo(*seg) if len(seg) == 2 else outline.cubicTo(*seg)
            if closed:
                outline.closeSubpath()
        anchors = self._anchors()
        handles = []
        if self.node_active in anchors:
            si, j = self.node_active
            ax, ay = self._anchor_pos(si, j)
            for kind, n in self._anchor_handles(si, j):
                seg = self.node_subs[si][1][n]
                handles.append((ax, ay, seg[2], seg[3]) if kind == "in" else (ax, ay, seg[0], seg[1]))
        self.canvas.nodes = {
            "scale": r.trace_size[0] / r.out_size[0], "offset": self.edits["moved"].get(self.node_el, (0.0, 0.0)),
            "anchors": [self._anchor_pos(si, j) for si, j in anchors], "handles": handles,
            "active": anchors.index(self.node_active) if self.node_active in anchors else None,
            "outline": outline,
        }
        self.canvas.update()
        self._update_node_info()

    def _update_node_info(self):
        if self.node_el is None or not self.node_subs:
            self.node_info.setText("Fläche anklicken, um ihre Knoten zu bearbeiten.")
        else:
            n = len(self._anchors())
            self.node_info.setText(f"{fmt_int(n)} Knoten"
                                   + ("  ·  1 ausgewählt" if self.node_active is not None else ""))
        self.b_node_delete.setEnabled(self.node_active is not None)

    def _node_coords(self, x: float, y: float) -> tuple[float, float]:
        r = self.result
        k = r.trace_size[0] / r.out_size[0]
        dx, dy = self.edits["moved"].get(self.node_el, (0.0, 0.0))
        return x * k - dx, y * k - dy

    def node_press(self, x: float, y: float, reach: float) -> bool:
        if self.node_el is None or not self.result:
            return False
        k = self.result.trace_size[0] / self.result.out_size[0]
        qx, qy = self._node_coords(x, y)
        reach *= k
        best = None
        if self.node_active is not None:  # Anfasser des aktiven Knotens haben Vorrang
            si, j = self.node_active
            for kind, n in self._anchor_handles(si, j):
                seg = self.node_subs[si][1][n]
                hx, hy = (seg[2], seg[3]) if kind == "in" else (seg[0], seg[1])
                dist = math.hypot(hx - qx, hy - qy)
                if dist <= reach and (best is None or dist < best[0]):
                    best = (dist, ("handle", si, n, kind))
        if best is None:
            for si, j in self._anchors():
                ax, ay = self._anchor_pos(si, j)
                dist = math.hypot(ax - qx, ay - qy)
                if dist <= reach and (best is None or dist < best[0]):
                    best = (dist, ("anchor", si, j))
        if best is None:
            if self.node_active is not None:
                self.node_active = None
                self._show_nodes()
            return False
        grab = best[1]
        if grab[0] == "anchor":
            self.node_active = (grab[1], grab[2])
        self._node_grab = grab
        self._node_moved = False
        self._show_nodes()
        return True

    def node_drag(self, x: float, y: float):
        grab = self._node_grab
        if grab is None:
            return
        qx, qy = self._node_coords(x, y)
        sub = self.node_subs[grab[1]]
        segs = sub[1]
        if grab[0] == "handle":
            n, kind = grab[2], grab[3]
            seg = segs[n]
            segs[n] = (seg[0], seg[1], qx, qy, seg[4], seg[5]) if kind == "in" else (qx, qy) + tuple(seg[2:])
        else:
            si, j = grab[1], grab[2]
            ax, ay = self._anchor_pos(si, j)
            dx, dy = qx - ax, qy - ay
            for kind, n in self._anchor_handles(si, j):
                seg = segs[n]
                segs[n] = ((seg[0], seg[1], seg[2] + dx, seg[3] + dy, seg[4], seg[5]) if kind == "in"
                           else (seg[0] + dx, seg[1] + dy) + tuple(seg[2:]))
            if j == 0:
                wraps = sub[2] and segs and math.hypot(segs[-1][-2] - ax, segs[-1][-1] - ay) < 1e-6
                sub[0] = (qx, qy)
                if wraps:
                    segs[-1] = tuple(segs[-1][:-2]) + (qx, qy)
            else:
                segs[j - 1] = tuple(segs[j - 1][:-2]) + (qx, qy)
        self._node_moved = True
        self._show_nodes()

    def node_release(self):
        grab, self._node_grab = self._node_grab, None
        if grab is not None and getattr(self, "_node_moved", False):
            self._commit_nodes()

    def _commit_nodes(self):
        i = self.node_el
        if i is None or not self.result:
            return
        subs = [(s[0], s[1], s[2]) for s in self.node_subs if s[1]]
        d = vector.subs_d(subs, 2)
        if not d:
            self.edits["deleted"].add(i)
            self._load_nodes(None)
            self.selection.clear()
        elif i < len(self.result.paths):
            self.edits["paths"][i] = d
        else:
            j = i - len(self.result.paths)
            self.edits["added"][j] = (self.edits["added"][j][0], d)
        self._forget_geo(i)
        self._edits_changed()
        self._show_nodes()

    def node_delete(self):
        """Löscht den ausgewählten Knoten; die Nachbarn werden direkt verbunden."""
        if self.node_active is None or self.node_el is None:
            return
        si, j = self.node_active
        sub = self.node_subs[si]
        start, segs, closed = sub
        n = len(segs)
        if j == 0:
            if not segs:
                return
            first = segs.pop(0)
            new_start = (first[-2], first[-1])
            if closed and segs and math.hypot(segs[-1][-2] - start[0], segs[-1][-1] - start[1]) < 1e-6:
                last = segs[-1]  # die Kurve, die am gelöschten Knoten ankam, führt jetzt zum neuen Start
                before = self._anchor_pos(si, len(segs) - 1) if len(segs) > 1 else new_start
                segs[-1] = self._merge_segs(before, last, start, first)
            sub[0] = new_start
        elif j >= n:
            segs.pop()
        else:
            a, b = segs[j - 1], segs[j]
            prev = self._anchor_pos(si, j - 1)
            segs[j - 1:j + 1] = [self._merge_segs(prev, a, (a[-2], a[-1]), b)]
        if len(sub[1]) < (2 if closed else 1):
            del self.node_subs[si]
        self.node_active = None
        self._commit_nodes()

    @staticmethod
    def _merge_segs(p0, a, mid, b):
        """Ersetzt zwei aufeinanderfolgende Segmente (p0 –a→ mid –b→ Ende) durch eines. Die
        Anfasser werden so verlängert, als wäre die Kurve an dieser Stelle geteilt worden –
        das erhält die Form weitgehend."""
        end = (b[-2], b[-1])
        if len(a) == 2 and len(b) == 2:
            return end
        la = math.hypot(mid[0] - p0[0], mid[1] - p0[1])
        lb = math.hypot(end[0] - mid[0], end[1] - mid[1])
        t = la / (la + lb) if la + lb > 1e-9 else 0.5
        t = max(0.1, min(0.9, t))
        c1 = (a[0], a[1]) if len(a) == 6 else (p0[0] + (mid[0] - p0[0]) / 3, p0[1] + (mid[1] - p0[1]) / 3)
        c2 = (b[2], b[3]) if len(b) == 6 else (end[0] + (mid[0] - end[0]) / 3, end[1] + (mid[1] - end[1]) / 3)
        return (p0[0] + (c1[0] - p0[0]) / t, p0[1] + (c1[1] - p0[1]) / t,
                end[0] + (c2[0] - end[0]) / (1 - t), end[1] + (c2[1] - end[1]) / (1 - t), end[0], end[1])

    def node_insert(self, x: float, y: float, reach: float):
        """Doppelklick auf die Kontur fügt dort einen Knoten ein."""
        if self.node_el is None or not self.result:
            return
        k = self.result.trace_size[0] / self.result.out_size[0]
        qx, qy = self._node_coords(x, y)
        best = None
        for si, (start, segs, closed) in enumerate(self.node_subs):
            px, py = start
            chain = list(enumerate(segs))
            if closed and segs and math.hypot(segs[-1][-2] - start[0], segs[-1][-1] - start[1]) > 1e-6:
                chain.append((len(segs), (start[0], start[1])))  # Schlusslinie
            for n, seg in chain:
                for step in range(1, 16):
                    t = step / 16
                    if len(seg) == 2:
                        cx, cy = px + (seg[0] - px) * t, py + (seg[1] - py) * t
                    else:
                        mt = 1 - t
                        a, b, c, d = mt ** 3, 3 * mt * mt * t, 3 * mt * t * t, t ** 3
                        cx = a * px + b * seg[0] + c * seg[2] + d * seg[4]
                        cy = a * py + b * seg[1] + c * seg[3] + d * seg[5]
                    dist = math.hypot(cx - qx, cy - qy)
                    if best is None or dist < best[0]:
                        best = (dist, si, n, t, (px, py))
                px, py = seg[-2], seg[-1]
        if best is None or best[0] > reach * k:
            return
        _, si, n, t, p0 = best
        segs = self.node_subs[si][1]
        if n >= len(segs):  # auf der Schlusslinie
            start = self.node_subs[si][0]
            segs.append((p0[0] + (start[0] - p0[0]) * t, p0[1] + (start[1] - p0[1]) * t))
        else:
            seg = segs[n]
            if len(seg) == 2:
                mid = (p0[0] + (seg[0] - p0[0]) * t, p0[1] + (seg[1] - p0[1]) * t)
                segs[n:n + 1] = [mid, seg]
            else:
                segs[n:n + 1] = list(vector.split_cubic(p0, seg, t))
        self.node_active = (si, n + 1)
        self._commit_nodes()

    # --- Boolesche Operationen
    def _path_to_subs(self, path: QPainterPath) -> list:
        subs, cur = [], None
        i, n = 0, path.elementCount()
        while i < n:
            el = path.elementAt(i)
            if el.isMoveTo():
                cur = [(el.x, el.y), [], True]
                subs.append(cur)
                i += 1
            elif el.isLineTo():
                cur[1].append((el.x, el.y))
                i += 1
            else:  # Kurve: drei Elemente
                c2, end = path.elementAt(i + 1), path.elementAt(i + 2)
                cur[1].append((el.x, el.y, c2.x, c2.y, end.x, end.y))
                i += 3
        out = []
        for start, segs, closed in subs:
            if segs and math.hypot(segs[-1][-2] - start[0], segs[-1][-1] - start[1]) < 1e-6 and len(segs[-1]) == 2:
                segs = segs[:-1]  # doppelten Schlusspunkt weglassen
            if len(segs) >= 2:
                out.append((start, segs, closed))
        return vector.orient_subs(out)

    def _filled_selection(self) -> list[int]:
        return [i for i in sorted(self.selection)
                if self._element(i) is not None and "stroke=" not in self._element(i)[1]]

    def _store_path(self, i: int, d: str):
        if i < len(self.result.paths):
            self.edits["paths"][i] = d
        else:
            j = i - len(self.result.paths)
            self.edits["added"][j] = (self.edits["added"][j][0], d)
        self.edits["moved"].pop(i, None)
        self._forget_geo(i)

    def boolean(self, op: str):
        """Vereinigen, abziehen (unterste Fläche minus die übrigen) oder Schnittmenge bilden."""
        items = self._filled_selection()
        if len(items) < 2 or not self.result:
            self.statusBar().showMessage("Dafür mindestens zwei Flächen auswählen (⇧ + Klick).", 6000)
            return
        moved = self.edits["moved"]
        paths = [self._qpath(i).translated(*moved.get(i, (0.0, 0.0))) for i in items]
        result = paths[0]
        for other in paths[1:]:
            result = (result.united(other) if op == "union" else
                      result.subtracted(other) if op == "subtract" else result.intersected(other))
        d = vector.subs_d(self._path_to_subs(result), 2)
        base = items[0]
        if d:
            self._store_path(base, d)
        else:
            self.edits["deleted"].add(base)
        self.edits["deleted"] |= set(items[1:])
        self.selection = {base} if d else set()
        self._load_nodes(base if (d and self.canvas.tool == "node") else None)
        self._edits_changed()
        if not d:
            self.statusBar().showMessage("Das Ergebnis ist leer – die Flächen überlappen sich nicht.", 6000)

    # --- Pfadreparatur
    def repair_paths(self):
        """Schließt offene Pfade, verbindet Linien mit berührenden Enden und entfernt Doppelte."""
        r = self.result
        if not r:
            return
        k = r.trace_size[0] / r.out_size[0]
        mm = r.trace_size[0] / float(self.params()["width_mm"])  # Trace-Einheiten je mm
        tol = max(0.5 * mm, 2.0 * k)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            items = []
            per_el: dict = {}
            for i, final, el, (dx, dy) in engine.visible_elements(r, self.hidden, self.recolor, self.edits):
                if final in self.locked:
                    continue
                subs = vector.element_subs(el, dx, dy)
                per_el[i] = len(subs)
                for n, sub in enumerate(subs):
                    items.append(((i, n), (sub[0], list(sub[1]), sub[2])))
            out = vector.repair_lines(items, tol, tol, max(0.05 * mm, 0.3 * k))
        finally:
            QApplication.restoreOverrideCursor()
        changed = 0
        if out["closed"] or out["joined"] or out["dups"]:
            before = dict(items)
            for i, count in per_el.items():
                subs = [out["subs"][(i, n)] for n in range(count)]
                if all(s is not None and s is before[(i, n)] for n, s in enumerate(subs)):
                    continue
                keep = [s for s in subs if s is not None]
                changed += 1
                if not keep:
                    self.edits["deleted"].add(i)
                    self._forget_geo(i)
                    continue
                self._store_path(i, vector.subs_d(keep, 2))
            self.selection.clear()
            self._load_nodes(None)
            self._edits_changed()
        QMessageBox.information(
            self, "Pfade reparieren",
            f"Geschlossene Pfade: {fmt_int(out['closed'])}\nVerbundene Linien: {fmt_int(out['joined'])}\n"
            f"Entfernte doppelte Pfade: {fmt_int(out['dups'])}\n\n"
            + (f"{fmt_int(changed)} Elemente wurden geändert. Rückgängig (⌘Z) nimmt die Reparatur zurück."
               if changed else "Es war nichts zu reparieren.")
            + ("\n\nDie Schnittkontur wird immer geschlossen erzeugt und ist davon nicht betroffen."
               if r.cut else ""))

    # --- Stege für Inseln (Schablonen)
    def add_bridges(self):
        """Verbindet Innenflächen, die beim Ausschneiden herausfallen würden, über schmale
        Stege mit dem umgebenden Material."""
        r = self.result
        if not r:
            return
        count, ok = QInputDialog.getInt(self, "Stege für Inseln", "Stege je Insel:", 2, 1, 6)
        if not ok:
            return
        width_mm, ok = QInputDialog.getDouble(self, "Stege für Inseln", "Stegbreite in mm:", 1.5, 0.2, 20.0, 1)
        if not ok:
            return
        mm = r.trace_size[0] / float(self.params()["width_mm"])
        w = width_mm * mm
        targets = self._filled_selection() or [
            i for i, final, el, _ in engine.visible_elements(r, self.hidden, self.recolor, self.edits)
            if "stroke=" not in el and final not in self.locked]
        made = islands = 0
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for i in targets:
                item = self._element(i)
                subs = vector.element_subs(item[1])
                if len(subs) < 2:
                    continue
                depths = vector.sub_depths(subs)
                polys = [vector.flatten(sub, 1.0, 16) for sub in subs]
                cutters = QPainterPath()
                for h, depth in enumerate(depths):
                    if depth % 2 != 1 or not subs[h][2] or len(polys[h]) < 3:
                        continue
                    if vector.polygon_area(polys[h]) < (2 * w) ** 2:
                        continue  # winzige Löcher brauchen keinen Steg
                    islands += 1
                    cx = sum(p[0] for p in polys[h]) / len(polys[h])
                    cy = sum(p[1] for p in polys[h]) / len(polys[h])
                    rays = []
                    for step in range(24):
                        ang = step * math.tau / 24
                        ux, uy = math.cos(ang), math.sin(ang)
                        own = self._ray_hits(cx, cy, ux, uy, polys[h])
                        if not own:
                            continue
                        leave = max(own)
                        beyond = [t for n, poly in enumerate(polys) if n != h
                                  for t in self._ray_hits(cx, cy, ux, uy, poly) if t > leave + 1e-6]
                        if beyond:
                            rays.append((min(beyond) - leave, ang, leave, min(beyond)))
                    if not rays:
                        continue
                    rays.sort()
                    chosen = []
                    for ray in rays:  # kürzeste zuerst, aber gut verteilt
                        if all(min(abs(ray[1] - c[1]), math.tau - abs(ray[1] - c[1])) >= math.tau / (2 * count) for c in chosen):
                            chosen.append(ray)
                        if len(chosen) == count:
                            break
                    for _, ang, t0, t1 in chosen:
                        ux, uy = math.cos(ang), math.sin(ang)
                        nx, ny = -uy * w / 2, ux * w / 2
                        a = (cx + ux * (t0 - w * 0.3), cy + uy * (t0 - w * 0.3))
                        b = (cx + ux * (t1 + w * 0.3), cy + uy * (t1 + w * 0.3))
                        quad = QPainterPath()
                        quad.moveTo(a[0] + nx, a[1] + ny)
                        quad.lineTo(b[0] + nx, b[1] + ny)
                        quad.lineTo(b[0] - nx, b[1] - ny)
                        quad.lineTo(a[0] - nx, a[1] - ny)
                        quad.closeSubpath()
                        cutters = cutters.united(quad)
                        made += 1
                if cutters.isEmpty():
                    continue
                dx, dy = self.edits["moved"].get(i, (0.0, 0.0))
                d = vector.subs_d(self._path_to_subs(self._qpath(i).subtracted(cutters)), 2)
                if d:
                    self._store_path(i, d)
                    if dx or dy:
                        self.edits["moved"][i] = (dx, dy)
        finally:
            QApplication.restoreOverrideCursor()
        if made:
            self._load_nodes(None)
            self._edits_changed()
            self.statusBar().showMessage(f"{made} Stege an {islands} Inseln eingefügt "
                                         f"({width_mm:.1f} mm breit). ⌘Z nimmt sie zurück.".replace(".", ",", 1), 8000)
        else:
            QMessageBox.information(
                self, "Stege für Inseln",
                "Es wurden keine Inseln gefunden.\n\nInseln sind Löcher in einer Fläche (zum Beispiel das "
                "Innere eines „O“). Das funktioniert mit „Schwarzweiß“ oder „Ebenen: Ausgeschnitten“ – bei "
                "gestapelten Farbebenen liegen Innenflächen als eigene Flächen obenauf.")

    @staticmethod
    def _ray_hits(cx: float, cy: float, ux: float, uy: float, poly: list) -> list:
        """Abstände, in denen ein Strahl ab (cx, cy) in Richtung (ux, uy) ein Vieleck schneidet."""
        out = []
        n = len(poly)
        for a in range(n):
            x1, y1 = poly[a]
            x2, y2 = poly[(a + 1) % n]
            ex, ey = x2 - x1, y2 - y1
            den = ux * ey - uy * ex
            if abs(den) < 1e-12:
                continue
            t = ((x1 - cx) * ey - (y1 - cy) * ex) / den
            u = ((x1 - cx) * uy - (y1 - cy) * ux) / den
            if t > 1e-9 and 0 <= u < 1:
                out.append(t)
        return out

    # --- lokale Bereiche
    def _sync_regions(self):
        self.canvas.regions = [QRectF(QPointF(b[0], b[1]), QPointF(b[2], b[3])) for b, _ in self.regions]
        if self.canvas.region_active >= len(self.regions):
            self.canvas.region_active = len(self.regions) - 1
        self.canvas.update()
        self.region_list.blockSignals(True)
        self.region_list.clear()
        for n, (b, _) in enumerate(self.regions):
            self.region_list.addItem(f"Bereich {n + 1}  ·  {round(b[2] - b[0])} × {round(b[3] - b[1])} px")
        self.region_list.setCurrentRow(self.canvas.region_active)
        self.region_list.blockSignals(False)
        has = 0 <= self.canvas.region_active < len(self.regions)
        for b in (self.b_region_load, self.b_region_store, self.b_region_delete):
            b.setEnabled(has)

    def _regions_changed(self):
        self._sync_regions()
        self.commit()
        self.stale = True
        self.start_trace()

    def add_region(self, x0: float, y0: float, x1: float, y1: float):
        """Neuer Bereich mit den aktuellen Einstellungen – danach lassen sich die Regler für
        den Rest des Bildes frei verändern."""
        if not self.path or self.imported:
            return
        self.regions.append([(round(x0), round(y0), round(x1), round(y1)), self.params()])
        self.canvas.region_active = len(self.regions) - 1
        self._regions_changed()
        self.statusBar().showMessage(
            "Bereich angelegt: Er behält die jetzigen Einstellungen. Alle Regler wirken ab jetzt nur noch "
            "auf den Rest des Bildes.", 9000)

    def region_selected(self, row: int):
        self.canvas.region_active = row
        self._sync_regions()

    def region_load(self):
        n = self.canvas.region_active
        if 0 <= n < len(self.regions):
            self.apply_params({**engine.DEFAULTS, **self.regions[n][1]})

    def region_store(self):
        n = self.canvas.region_active
        if 0 <= n < len(self.regions):
            self.regions[n][1] = self.params()
            self._regions_changed()

    def region_delete(self):
        n = self.canvas.region_active
        if 0 <= n < len(self.regions):
            del self.regions[n]
            self._regions_changed()

    # --- Ebenen
    def layer_colors(self) -> list[str]:
        """Alle Farben des Ergebnisses, von unten nach oben."""
        if not self.result:
            return []
        seen: list[str] = []
        for _, final, _, _ in engine.visible_elements(self.result, frozenset(), self.recolor, self.edits):
            if final not in seen:
                seen.append(final)
        if self.layer_order:
            rank = {c: n for n, c in enumerate(self.layer_order)}
            seen.sort(key=lambda c: rank.get(c, -1))
        return seen

    def layers_changed(self):
        self.selection = {i for i in self.selection}
        self._fill_palette()
        self.refresh_svg()
        self._update_selection()
        self.commit()

    # --- Laser
    def _motif_mask(self, px_per_mm: float):
        """Das sichtbare Motiv als Maske (255 = Motiv) in der angegebenen Auflösung."""
        r = self.result
        width_mm = float(self.params()["width_mm"])
        w = max(8, round(width_mm * px_per_mm))
        h = max(8, round(w * r.trace_size[1] / r.trace_size[0]))
        img = QImage(w, h, QImage.Format.Format_Grayscale8)
        img.fill(QColor("#ffffff"))
        from dataclasses import replace
        svg = engine.build_svg(replace(r, cut=[], cut_margin=0.0), self.hidden, self.recolor,
                               edits=self.edits, layers=self._layers())
        painter = QPainter(img)
        QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
        painter.end()
        from PIL import Image
        stride = img.bytesPerLine()
        raw = bytes(img.constBits())[:stride * h]
        mask = Image.frombuffer("L", (w, h), raw, "raw", "L", stride, 1)
        return mask.point(lambda v: 255 if v < 235 else 0)

    def laser_lines(self, optimize: bool | None = None) -> list:
        """Ebenen für den Laser in mm; auf Wunsch in optimierter Reihenfolge."""
        layers = engine.laser_layers(self.result, float(self.params()["width_mm"]), self.hidden,
                                     self.recolor, self.edits, self._layers())
        if self.a_order.isChecked() if optimize is None else optimize:
            layers = [(name, color, kind, laser.sort_lines(lines)[0]) for name, color, kind, lines in layers]
        return layers

    def active_profile(self) -> dict:
        return {**gui_extra.PROFILE_DEFAULTS, **self.profiles.get(self.profile, {})}

    def laser_settings(self) -> dict:
        p = self.active_profile()
        return {"cut": {"speed": p["cut_speed"], "power": p["cut_power"], "passes": p["passes"]},
                "line": {"speed": p["engrave_speed"], "power": p["engrave_power"], "passes": 1},
                "fill": {"speed": p["engrave_speed"], "power": p["engrave_power"], "passes": 1,
                         "interval": p["interval"]}}

    def apply_profile(self, name: str):
        self.profile = name if name in self.profiles else ""
        self.settings.setValue("profile", self.profile)
        if self.profile:
            kerf = float(self.profiles[name].get("kerf", 0.0))
            self.controls["cut_kerf"].set_value(kerf)
            self.on_param_changed()
            self.statusBar().showMessage(
                f"Materialprofil „{name}“ aktiv: Schnittbreite {kerf:.2f} mm, Werte für Zeitabschätzung "
                "und LightBurn-Export übernommen.".replace(".", ",", 1), 8000)

    def check_thickness(self):
        """Markiert Stellen, an denen Motiv oder stehendes Material schmaler als ein Mindestmaß ist."""
        if not self.result:
            return
        mm, ok = QInputDialog.getDouble(self, "Mindeststärke prüfen", "Kleinste zulässige Breite in mm:",
                                        float(self.settings.value("min_thickness", 1.0) or 1.0), 0.1, 50.0, 1)
        if not ok:
            return
        self.settings.setValue("min_thickness", mm)
        width_mm = float(self.params()["width_mm"])
        res = min(6.0 / mm, 3000 / max(1.0, width_mm), 40.0)  # Maskenpixel je mm: Mindestmaß ≈ 6 px
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            mask = self._motif_mask(res)
            from PIL import ImageChops
            px = max(2.0, mm * res)
            thin = laser.thin_marks(mask, px, cell=max(6, round(px * 1.5)))
            frame = ImageChops.invert(mask)
            gap = laser.thin_marks(frame, px, cell=max(6, round(px * 1.5)))
        finally:
            QApplication.restoreOverrideCursor()
        f = self.result.out_size[0] / mask.width  # Maskenpixel -> Bildpixel
        marks = [(x * f, y * f, "thin") for x, y in thin] + [(x * f, y * f, "gap") for x, y in gap]
        self.canvas.set_markers(marks)
        self._update_buttons()
        text = (f"Geprüft mit {mm:.1f} mm bei {width_mm:.0f} mm Motivbreite.\n\n"
                f"●  Motiv zu schmal: {fmt_int(len(thin))} Stellen  (violett)\n"
                f"●  Material zwischen Motivteilen zu schmal: {fmt_int(len(gap))} Stellen  (gelb)\n\n").replace(".", ",", 1)
        text += ("Die Stellen sind in der Vorschau markiert (Esc blendet sie aus). Violett: dünne Linien "
                 "und Spitzen des Motivs. Gelb: schmale Stege, die beim Ausschneiden brechen können."
                 if marks else "Keine zu schmalen Stellen gefunden.")
        if res < 6.0 / mm - 1e-6:
            text += "\n\nHinweis: Bei dieser Motivgröße wurde gröber gerastert; sehr feine Stellen können fehlen."
        QMessageBox.information(self, "Mindeststärke prüfen", text)

    def save_lightburn(self):
        if not self.result:
            return
        path, _ = QFileDialog.getSaveFileName(self, "LightBurn-Projekt exportieren", self._stem() + ".lbrn2",
                                              "LightBurn-Projekt (*.lbrn2)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            layers = self.laser_lines()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(laser.lightburn(layers, self.laser_settings()))
        except OSError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
            return
        QApplication.restoreOverrideCursor()
        profile = f"Profil „{self.profile}“" if self.profile else "Standardwerte, kein Materialprofil aktiv"
        self.statusBar().showMessage(
            f"LightBurn-Projekt gespeichert ({len(layers)} Ebenen, {profile}): {path}" + self._write_config(path), 8000)

    # --- Filter zum Vergleich aussetzen
    def set_bypass(self, key: str | None):
        if self.bypass == key or not self.path:
            return
        self.bypass = key
        self.stale = True
        self.start_trace()
        if key:
            self.statusBar().showMessage("Vergleich: Dieser Filter ist ausgesetzt, solange die Taste gedrückt ist.", 3000)

    # --- Tastenkürzel
    def apply_shortcuts(self):
        try:
            custom = json.loads(self.settings.value("shortcuts", "{}") or "{}")
        except ValueError:
            custom = {}
        for name, action in self.actions_by_name.items():
            seq = custom.get(name)
            action.setShortcut(QKeySequence(seq) if seq is not None else action.property("default_shortcut"))

    # --- Prüfung
    def check_paths(self):
        if not self.result:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            c = engine.check_paths(self.result, self.hidden, self.recolor, self.edits)
        finally:
            QApplication.restoreOverrideCursor()
        marks = [(x, y, kind) for kind in ("open", "dup", "cross") for x, y in c[kind + "_marks"][:800]]
        self.canvas.set_markers(marks)
        lines = bool(self.result.paths) and "stroke=" in self.result.paths[0][1]
        scope = ("Geprüft wurden alle Umrisse des Motivs – es gibt weder Schnittkontur noch Mittellinien."
                 if c["scope"] == "all" else
                 "Geprüft wurden die Linien, die der Laser abfährt: Schnittkontur und Mittellinien.")
        rows = [f"{scope}\n", f"{fmt_int(c['paths'])} Pfade mit {fmt_int(c['segments'])} Segmenten\n",
                f"●  Offene Pfade: {fmt_int(c['open'])}  (rot)",
                f"●  Doppelte Linien: {fmt_int(c['dup'])} Stellen, {fmt_int(c['dup_segments'])} Segmente  (blau)",
                "●  Überschneidungen: " + ("nicht geprüft – zu viele Segmente" if c["cross_skipped"]
                                          else f"{fmt_int(c['cross'])}  (orange)")]
        notes = []
        if c["open"] and lines:
            notes.append("Mittellinien sind von Natur aus offen – sie eignen sich zum Gravieren "
                         "von Linien, nicht zum Ausschneiden.")
        if c["scope"] == "all" and (c["dup"] or c["cross"]) and self.params()["hierarchical"] == "stacked":
            notes.append("Gestapelte Ebenen überlappen sich absichtlich. Für den Laser „Ebenen: "
                         "Ausgeschnitten“ oder „Für Laser optimieren“ wählen.")
        if not (c["open"] or c["dup"] or c["cross"]):
            notes.append("Keine Auffälligkeiten gefunden.")
        elif marks:
            notes.append("Die Fundstellen sind in der Vorschau markiert (Esc blendet sie aus).")
        QMessageBox.information(self, "Schnittpfade prüfen", "\n".join(rows) + "\n\n" + "\n\n".join(notes))
        self._update_buttons()

    # --- Export
    def _write_config(self, export_path: str) -> str:
        """Begleitdatei mit den Einstellungen dieses Exports. Liefert einen Hinweistext."""
        if not self.a_config.isChecked():
            return ""
        try:
            path = engine.write_config(export_path, self.params(), self.path, self.hidden, self.recolor)
        except OSError as exc:
            return f"  ·  Konfiguration nicht gespeichert ({exc})"
        return f"  ·  Konfiguration: {os.path.basename(path)}"

    def _stem(self) -> str:
        if self.project_path:
            return os.path.splitext(self.project_path)[0]
        return os.path.splitext(self.path)[0] if self.path else "trace"

    def save_svg(self, outline: bool):
        if not self.result:
            return
        suggestion = self._stem() + ("_konturen.svg" if outline else ".svg")
        path, _ = QFileDialog.getSaveFileName(self, "SVG speichern", suggestion, "SVG (*.svg)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.current_svg(outline))
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Speichern fehlgeschlagen.\n\n{exc}")
            return
        note = self._write_config(path)
        if note.startswith("  ·  Konfiguration:") and not (self.ops or self._has_edits() or self.regions):
            self.dirty = False  # reine Reglerwerte stehen in der Konfiguration neben der SVG
        self.statusBar().showMessage(f"Gespeichert: {path}" + note, 6000)

    def save_dxf(self):
        if not self.result:
            return
        path, _ = QFileDialog.getSaveFileName(self, "DXF exportieren", self._stem() + ".dxf", "DXF (*.dxf)")
        if not path:
            return
        width = float(self.params()["width_mm"])
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data = engine.build_dxf(self.result, width, self.hidden, self.recolor, self.edits,
                                    self._layers(), self.a_order.isChecked())
            with open(path, "w", encoding="ascii", errors="replace") as fh:
                fh.write(data)
        except OSError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
            return
        QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(
            f"DXF gespeichert ({width:.0f} mm breit, Kurven als Linienzüge): {path}"
            + self._write_config(path), 6000)

    def export_layers(self):
        if not self.result:
            return
        colors = [c for c, _, _ in engine.final_palette(self.result, self.recolor, self.edits)
                  if c not in self.hidden]
        if len(colors) > 40:
            answer = QMessageBox.question(
                self, APP_NAME,
                f"Das Ergebnis enthält {fmt_int(len(colors))} Farben – es würden ebenso viele "
                "Dateien entstehen.\n\nTipp: vorher ähnliche Farben zusammenführen.\n\nTrotzdem exportieren?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        folder = QFileDialog.getExistingDirectory(self, "Ordner für die Farbebenen", os.path.dirname(self._stem()))
        if not folder:
            return
        base = os.path.basename(self._stem())
        try:
            for i, color in enumerate(colors, 1):
                with open(os.path.join(folder, f"{base}_{i:02d}_{color.lstrip('#')}.svg"), "w", encoding="utf-8") as fh:
                    fh.write(engine.build_svg(self.result, self.hidden, self.recolor, only=color,
                                              edits=self.edits, layers=self._layers()))
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
            return
        count = len(colors)
        if self.result.cut:
            try:
                with open(os.path.join(folder, f"{base}_schnittkontur.svg"), "w", encoding="utf-8") as fh:
                    fh.write(engine.build_svg(self.result, only=engine.CUT_ONLY))
                count += 1
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
                return
        self.statusBar().showMessage(f"{count} Dateien gespeichert in {folder}"
                                     + self._write_config(os.path.join(folder, base + ".svg")), 6000)

    def copy_svg(self):
        if self.result:
            QGuiApplication.clipboard().setText(self.current_svg())
            self.statusBar().showMessage("SVG in die Zwischenablage kopiert", 3000)

    def store_settings(self):
        path, _ = QFileDialog.getSaveFileName(self, "Einstellungen speichern", "trace-einstellungen.json", "JSON (*.json)")
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self.params(), fh, indent=2)

    def load_settings(self):
        start = os.path.dirname(self._stem()) if self.path else ""
        path, _ = QFileDialog.getOpenFileName(self, "Konfiguration laden", start, "JSON (*.json)")
        if path:
            self.load_config(path)

    def load_config(self, path: str) -> bool:
        """Lädt eine exportierte „….config.json“ oder eine reine Einstellungsdatei."""
        try:
            with open(path, encoding="utf-8") as fh:
                values = json.load(fh)
            params = values.get("params", values)  # Export-Konfiguration oder reine Reglerwerte
            self.preset_combo.setCurrentIndex(-1)
            if not isinstance(params, dict):
                raise ValueError("Die Datei enthält keine Einstellungen.")
            self.apply_params({**engine.DEFAULTS, **{k: v for k, v in params.items() if k in engine.DEFAULTS}})
            if "params" in values:
                self.hidden = set(values.get("hidden", []))
                self.recolor = dict(values.get("recolor", {}))
                self.commit()
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            QMessageBox.warning(self, APP_NAME, f"Die Einstellungen konnten nicht geladen werden.\n\n{exc}")
            return False
        self.statusBar().showMessage(f"Konfiguration geladen: {os.path.basename(path)}", 6000)
        return True

    def closeEvent(self, e):
        if not self.confirm_discard():
            e.ignore()
            return
        self.autosave_timer.stop()
        self._drop_autosave()
        self.client.shutdown()
        self._tmpdirs.clear()
        super().closeEvent(e)


class App(QApplication):
    """Nimmt Dateien an, die im Finder per „Öffnen mit“ oder aufs Dock-Symbol gezogen werden."""

    def __init__(self, argv):
        super().__init__(argv)
        self.window: MainWindow | None = None
        self.pending: str | None = None

    def event(self, e):
        if e.type() == QEvent.Type.FileOpen:
            if self.window:
                self.window.open_path(e.file())
            else:
                self.pending = e.file()
            return True
        return super().event(e)


def main():
    app = App(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    win = MainWindow()
    app.window = win
    win.show()
    start = app.pending or next((a for a in sys.argv[1:] if os.path.isfile(a)), None)
    if start:
        win._drop_autosave()
        QTimer.singleShot(0, lambda: win.open_path(start))
    else:
        QTimer.singleShot(0, win.offer_recovery)
    shot = os.environ.get("SVGTRACER_SCREENSHOT")
    if shot:  # nur für den automatischen Selbsttest
        def grab():
            if win.client.busy or win.result is None:
                QTimer.singleShot(200, grab)
                return
            QTimer.singleShot(400, lambda: (win.grab().save(shot), app.quit()))
        QTimer.singleShot(500, grab)
    sys.exit(app.exec())
