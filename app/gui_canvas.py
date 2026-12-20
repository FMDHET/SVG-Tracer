"""Die Zeichenfläche: Vorschau, Werkzeuge, Maus- und Tastaturbedienung."""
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

from gui_base import *  # noqa: F401,F403 – alles aus den vorigen Modulen


# ------------------------------------------------------------------ Vorschau

RULER = 22  # Breite der Lineale in Pixeln
EXTRA_TOOLS = [("node", "Knoten", "N"), ("measure", "Messen", "M"), ("region", "Bereich", "B"),
               ("draw", "Zeichnen", "D"), ("persp", "Entzerren", "P"),
               ("knife", "Messer", "K")]
DRAW_SHAPES = [("rect", "Rechteck"), ("ellipse", "Ellipse"), ("line", "Linie"), ("pen", "Stift (Kurven)"),
               ("free", "Freihand")]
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
    transformed = Signal(float, float, float, float, float, float)  # Auswahl skaliert/gedreht (Bildpixel)
    knifeCut = Signal(float, float, float, float)                   # Schnittlinie in Bildpixeln
    regionDrawn = Signal(float, float, float, float)
    regionPicked = Signal(int)
    shapeDrawn = Signal(str, object)
    regionEdited = Signal(int, float, float, float, float)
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
        self._xf = None              # laufendes Skalieren/Drehen der Auswahl (QTransform, Bildpixel)
        self._xf_text = ""
        self.knife = None            # laufende Schnittlinie ((x, y), (x, y)) in Bildpixeln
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
        # Zeichnen: laufende Form {"kind", "a", "b"} bzw. Stift {"kind": "pen", "nodes": [[x, y, hx, hy]], "cursor"}
        self.draw_shape = "rect"
        self.draw_color = QColor("#000000")
        self.draw: dict | None = None
        self.persp: list | None = None   # vier Ecken in Bildpixeln: links oben, rechts oben, rechts unten, links unten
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
        if tool != "draw":
            self.draw = None
        if tool != "persp":
            self.persp = None
        elif self.persp is None and self._orig:
            self.reset_persp()
        if tool != "crop":
            self.crop = None
        if tool != "measure":
            self.measure = None
        self._set_cursor()
        self.update()

    def reset_persp(self):
        w, h = self._img_size()
        dx, dy = w * 0.08, h * 0.08
        self.persp = [(dx, dy), (w - dx, dy), (w - dx, h - dy), (dx, h - dy)]
        self.update()

    def _persp_at(self, pos: QPointF) -> int:
        for n, (x, y) in enumerate(self.persp or ()):
            q = self.off + QPointF(x, y) * self.zoom
            if abs(q.x() - pos.x()) <= 10 and abs(q.y() - pos.y()) <= 10:
                return n
        return -1

    def apply_persp(self):
        if not self.persp:
            return
        w, h = engine.perspective_size(self.persp, self._img_size())
        flat = [v for pt in self.persp for v in pt]
        self.persp = None
        self.opAdded.emit(("persp", *flat, w, h))

    def finish_pen(self, closed: bool):
        d = self.draw
        self.draw = None
        self.update()
        if d and d.get("kind") == "pen" and len(d["nodes"]) >= 2:
            self.shapeDrawn.emit("pen", ([tuple(n) for n in d["nodes"]], closed))

    def _draw_path(self) -> QPainterPath | None:
        """Vorschau der laufenden Form in Bildpixeln."""
        d = self.draw
        if not d:
            return None
        path = QPainterPath()
        if d["kind"] == "pen":
            nodes = d["nodes"]
            if not nodes:
                return None
            path.moveTo(nodes[0][0], nodes[0][1])
            for a, b in zip(nodes, nodes[1:]):
                if not (a[2] or a[3] or b[2] or b[3]):
                    path.lineTo(b[0], b[1])
                else:
                    path.cubicTo(a[0] + a[2], a[1] + a[3], b[0] - b[2], b[1] - b[3], b[0], b[1])
            if self._drag is None and d.get("cursor"):
                last = nodes[-1]
                if last[2] or last[3]:
                    path.cubicTo(last[0] + last[2], last[1] + last[3], d["cursor"][0], d["cursor"][1], *d["cursor"])
                else:
                    path.lineTo(*d["cursor"])
            return path
        if d["kind"] == "free":
            pts = d["pts"]
            path.moveTo(*pts[0])
            for q in pts[1:]:
                path.lineTo(*q)
            return path
        (ax, ay), (bx, by) = d["a"], d["b"]
        if d["kind"] == "line":
            path.moveTo(ax, ay)
            path.lineTo(bx, by)
        elif d["kind"] == "ellipse":
            path.addEllipse(QRectF(QPointF(ax, ay), QPointF(bx, by)).normalized())
        else:
            path.addRect(QRectF(QPointF(ax, ay), QPointF(bx, by)).normalized())
        return path

    def _paint_draw(self, p: QPainter):
        path = self._draw_path()
        if path is None:
            return
        d = self.draw
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.translate(self.off)
        p.scale(self.zoom, self.zoom)
        for pen in (QPen(QColor("#ffffff"), 3), QPen(self.draw_color, 1.5)):
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.restore()
        if d["kind"] == "pen":
            p.setPen(QPen(QColor("#000000"), 1))
            for n, (x, y, hx, hy) in enumerate(d["nodes"]):
                q = self.off + QPointF(x, y) * self.zoom
                if hx or hy:
                    p.setPen(QPen(QColor("#0a84ff"), 1))
                    a = self.off + QPointF(x + hx, y + hy) * self.zoom
                    b = self.off + QPointF(x - hx, y - hy) * self.zoom
                    p.drawLine(a, b)
                    p.setBrush(QColor("#ffffff"))
                    p.drawEllipse(a, 3, 3)
                    p.drawEllipse(b, 3, 3)
                    p.setPen(QPen(QColor("#000000"), 1))
                p.setBrush(QColor("#ff9f0a") if n == 0 else QColor("#ffffff"))
                p.drawRect(QRectF(q.x() - 4, q.y() - 4, 8, 8))
            if d["nodes"]:
                q = self.off + QPointF(d["nodes"][0][0], d["nodes"][0][1]) * self.zoom
                self._pill(p, "Klick = Ecke  ·  Ziehen = Kurve  ·  Enter = fertig  ·  auf den Anfang klicken = schließen  ·  Esc = verwerfen",
                           12, self.height() - 44)
        elif d["kind"] == "free":
            pass
        else:
            (ax, ay), (bx, by) = d["a"], d["b"]
            per, unit = self._unit()
            text = (f"{math.hypot(bx - ax, by - ay) / per:.1f} {unit}" if d["kind"] == "line"
                    else f"{abs(bx - ax) / per:.1f} × {abs(by - ay) / per:.1f} {unit}")
            q = self.off + QPointF(max(ax, bx), max(ay, by)) * self.zoom
            self._pill(p, text.replace(".", ","), q.x() + 10, q.y() + 10)

    def _paint_persp(self, p: QPainter):
        pts = [self.off + QPointF(x, y) * self.zoom for x, y in self.persp]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        quad = QPainterPath()
        quad.moveTo(pts[0])
        for q in pts[1:]:
            quad.lineTo(q)
        quad.closeSubpath()
        p.fillPath(shade.subtracted(quad), QColor(0, 0, 0, 110))
        mix = lambda a, b, t: a + (b - a) * t
        p.setPen(QPen(QColor(255, 255, 255, 110), 1))
        for t in (1 / 3, 2 / 3):  # Hilfslinien: zeigen, wie das Raster nach dem Entzerren liegt
            p.drawLine(mix(pts[0], pts[1], t), mix(pts[3], pts[2], t))
            p.drawLine(mix(pts[0], pts[3], t), mix(pts[1], pts[2], t))
        for pen in (QPen(QColor("#000000"), 3), QPen(QColor("#ffd60a"), 1.5)):
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(quad)
        p.setPen(QPen(QColor("#000000"), 1))
        p.setBrush(QColor("#ffd60a"))
        for q in pts:
            p.drawEllipse(q, 7, 7)
        p.restore()
        if self._drag is None:
            w, h = engine.perspective_size(self.persp, self._img_size())
            self._pill(p, f"Ecken auf die Ecken des Motivs ziehen  ·  ergibt {w} × {h} px  ·  Enter = entzerren",
                       12, self.height() - 44)

    def _sel_box(self) -> QRectF | None:
        """Umriss-Rechteck der Auswahl in Bildpixeln."""
        if not self.selection:
            return None
        box = self.selection[0].boundingRect()
        for path in self.selection[1:]:
            box = box.united(path.boundingRect())
        s = self.sel_scale
        return QRectF(box.left() / s, box.top() / s, box.width() / s, box.height() / s)

    def _sel_grips(self) -> dict:
        """Anfasser der Auswahl in Fensterkoordinaten: acht zum Skalieren, einer zum Drehen."""
        box = self._sel_box()
        if box is None:
            return {}
        r = QRectF(self.off + box.topLeft() * self.zoom, box.size() * self.zoom)
        cx, cy = r.center().x(), r.center().y()
        grips = {"lt": r.topLeft(), "rt": r.topRight(), "rb": r.bottomRight(), "lb": r.bottomLeft()}
        if r.width() > 28:
            grips["t"], grips["b"] = QPointF(cx, r.top()), QPointF(cx, r.bottom())
        if r.height() > 28:
            grips["l"], grips["r"] = QPointF(r.left(), cy), QPointF(r.right(), cy)
        grips["rot"] = QPointF(cx, r.top() - 26)
        return grips

    def _sel_grip(self, pos: QPointF) -> str | None:
        if self.tool != "select" or self.mode not in ("svg", "outline", "split"):
            return None
        for name, q in self._sel_grips().items():
            if abs(q.x() - pos.x()) <= 7 and abs(q.y() - pos.y()) <= 7:
                return name
        return None

    def _xform(self, grip: str, box: QRectF, pt: tuple, shift: bool):
        """Transformation (Bildpixel) für das Ziehen eines Anfassers auf den Punkt `pt`."""
        t = QTransform()
        c = box.center()
        if grip == "rot":
            ang = math.degrees(math.atan2(pt[0] - c.x(), -(pt[1] - c.y())))
            if shift:
                ang = round(ang / 15) * 15
            t.translate(c.x(), c.y())
            t.rotate(ang)
            t.translate(-c.x(), -c.y())
            return t, f"{ang:.1f}°".replace(".", ",")
        ax = box.right() if "l" in grip else box.left() if "r" in grip else c.x()
        ay = box.bottom() if "t" in grip else box.top() if "b" in grip else c.y()
        hx = box.left() if "l" in grip else box.right()
        hy = box.top() if "t" in grip else box.bottom()
        sx = (pt[0] - ax) / (hx - ax) if ("l" in grip or "r" in grip) and abs(hx - ax) > 1e-6 else 1.0
        sy = (pt[1] - ay) / (hy - ay) if ("t" in grip or "b" in grip) and abs(hy - ay) > 1e-6 else 1.0
        if shift and len(grip) == 2:  # Seitenverhältnis halten
            m = max(abs(sx), abs(sy))
            sx, sy = math.copysign(m, sx), math.copysign(m, sy)
        elif shift:
            sx = sy = sx if len(grip) == 1 and grip in "lr" else sy
        sx = math.copysign(max(0.01, abs(sx)), sx)
        sy = math.copysign(max(0.01, abs(sy)), sy)
        t.translate(ax, ay)
        t.scale(sx, sy)
        t.translate(-ax, -ay)
        per, unit = self._unit()
        text = f"{abs(box.width() * sx) / per:.1f} × {abs(box.height() * sy) / per:.1f} {unit}"
        return t, text.replace(".", ",")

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
        if self.tool == "knife" and self.knife is not None:
            a = self.off + QPointF(*self.knife[0]) * self.zoom
            b = self.off + QPointF(*self.knife[1]) * self.zoom
            for pen in (QPen(QColor("#ffffff"), 3), QPen(QColor("#ff3b30"), 1.5, Qt.PenStyle.DashLine)):
                p.setPen(pen)
                p.drawLine(a, b)
        if self.tool in ("crop", "region") and self.crop is not None:
            self._paint_crop(p)
        if self.tool == "draw" and self.draw is not None:
            self._paint_draw(p)
        if self.tool == "persp" and self.persp:
            self._paint_persp(p)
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
        p.scale(self.zoom, self.zoom)
        if self._xf is not None:
            p.setTransform(self._xf, True)
        p.scale(1 / self.sel_scale, 1 / self.sel_scale)
        p.setBrush(QColor(10, 132, 255, 50))
        for pen in (QPen(QColor("#ffffff"), 3), QPen(QColor("#0a84ff"), 1.5, Qt.PenStyle.DashLine)):
            pen.setCosmetic(True)
            p.setPen(pen)
            for path in self.selection:
                p.drawPath(path)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.restore()
        if self._xf is not None:
            if self._hover is not None:
                self._pill(p, self._xf_text, self._hover.x() + 14, self._hover.y() + 14)
            return
        if self._drag is not None:
            return
        grips = self._sel_grips()
        if not grips:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF(grips["lt"], grips["rb"])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#0a84ff"), 1))
        p.drawRect(box)
        p.drawLine(QPointF(box.center().x(), box.top()), grips["rot"])
        p.setBrush(QColor("#ffffff"))
        for name, q in grips.items():
            if name == "rot":
                p.drawEllipse(q, 5, 5)
            else:
                p.drawRect(QRectF(q.x() - 4, q.y() - 4, 8, 8))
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
            if active and self.tool == "region":
                p.setPen(QPen(QColor("#000000"), 1))
                p.setBrush(QColor("#ff9f0a"))
                cx, cy = rect.center().x(), rect.center().y()
                for x in (rect.left(), cx, rect.right()):
                    for y in (rect.top(), cy, rect.bottom()):
                        if (x, y) != (cx, cy):
                            p.drawRect(QRectF(x - 4, y - 4, 8, 8))
                p.setBrush(Qt.BrushStyle.NoBrush)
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
        elif self.tool == "region" and pos is not None and self._region_hit(pos)[1]:
            grip = self._region_hit(pos)[1]
            shape = {"move": Qt.CursorShape.SizeAllCursor, "l": Qt.CursorShape.SizeHorCursor,
                     "r": Qt.CursorShape.SizeHorCursor, "t": Qt.CursorShape.SizeVerCursor,
                     "b": Qt.CursorShape.SizeVerCursor, "lt": Qt.CursorShape.SizeFDiagCursor,
                     "rb": Qt.CursorShape.SizeFDiagCursor}.get(grip, Qt.CursorShape.SizeBDiagCursor)
        elif pos is not None and self._sel_grip(pos):
            grip = self._sel_grip(pos)
            shape = {"rot": Qt.CursorShape.CrossCursor, "l": Qt.CursorShape.SizeHorCursor,
                     "r": Qt.CursorShape.SizeHorCursor, "t": Qt.CursorShape.SizeVerCursor,
                     "b": Qt.CursorShape.SizeVerCursor, "lt": Qt.CursorShape.SizeFDiagCursor,
                     "rb": Qt.CursorShape.SizeFDiagCursor}.get(grip, Qt.CursorShape.SizeBDiagCursor)
        elif self.tool in ("select", "node"):
            shape = Qt.CursorShape.ArrowCursor
        else:
            shape = Qt.CursorShape.CrossCursor
        self.setCursor(shape)

    def _region_hit(self, pos: QPointF):
        """Was unter dem Zeiger liegt: (Index, Griff). Griff ist eine Kombination aus l/r/t/b
        (Kante oder Ecke des aktiven Bereichs), "move" (Fläche eines Bereichs) oder None."""
        pt = (pos - self.off) / self.zoom
        reach = 7 / self.zoom
        n = self.region_active
        if 0 <= n < len(self.regions):
            r = self.regions[n]
            if r.adjusted(-reach, -reach, reach, reach).contains(pt):
                grip = ""
                if abs(pt.x() - r.left()) <= reach:
                    grip += "l"
                elif abs(pt.x() - r.right()) <= reach:
                    grip += "r"
                if abs(pt.y() - r.top()) <= reach:
                    grip += "t"
                elif abs(pt.y() - r.bottom()) <= reach:
                    grip += "b"
                if grip:
                    return n, grip
        order = sorted(range(len(self.regions)), key=lambda i: (i != n, self.regions[i].width() * self.regions[i].height()))
        for i in order:  # der aktive zuerst, sonst der kleinste (liegt innen)
            if self.regions[i].contains(pt):
                return i, "move"
        return -1, None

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
            n, grip = self._region_hit(pos)
            if grip and not shift:  # vorhandenen Bereich anfassen; mit ⇧ entsteht darin ein neuer
                if n != self.region_active:
                    self.region_active = n
                    self.regionPicked.emit(n)
                self._drag = ("region", pos, n, grip, QRectF(self.regions[n]), self._clamped(pos))
                self.update()
            else:
                start = self._clamped(pos)
                self.crop = QRectF(start, start)
                self._drag = ("crop", pos, start)
        elif tool == "draw":
            p0 = self.snap_point(*pt)
            if self.draw_shape == "pen":
                d = self.draw if self.draw and self.draw.get("kind") == "pen" else None
                if d and len(d["nodes"]) >= 2 and math.hypot(d["nodes"][0][0] - pt[0], d["nodes"][0][1] - pt[1]) <= 9 / self.zoom:
                    self.finish_pen(True)
                else:
                    if d is None:
                        d = self.draw = {"kind": "pen", "nodes": [], "cursor": p0}
                    d["nodes"].append([p0[0], p0[1], 0.0, 0.0])
                    self._drag = ("pen", pos)
            elif self.draw_shape == "free":
                self.draw = {"kind": "free", "pts": [pt]}
                self._drag = ("free", pos)
            else:
                self.draw = {"kind": self.draw_shape, "a": p0, "b": p0}
                self._drag = ("shape", pos)
            self.setFocus()
            self.update()
        elif tool == "persp":
            if self.persp is None:
                self.reset_persp()
            n = self._persp_at(pos)
            self._drag = ("persp", pos, n) if n >= 0 else ("pan", pos)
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
        elif tool == "select" and self._sel_grip(pos):
            self._drag = ("xform", pos, self._sel_grip(pos), self._sel_box())
        elif tool == "knife":
            self.knife = (pt, pt)
            self._drag = ("knife", pos)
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
            if self.draw is not None and self.draw.get("kind") == "pen":
                self.draw["cursor"] = self.snap_point(*self._to_image(pos))
                self.update()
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
        elif kind == "xform":
            shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._xf, self._xf_text = self._xform(self._drag[2], self._drag[3], self._to_image(pos), shift)
            self.update()
        elif kind == "knife":
            a = self.knife[0]
            b = self._to_image(pos)
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:  # in 45°-Schritten
                ang = round(math.atan2(b[1] - a[1], b[0] - a[0]) / (math.pi / 4)) * (math.pi / 4)
                dist = math.hypot(b[0] - a[0], b[1] - a[1])
                b = (a[0] + math.cos(ang) * dist, a[1] + math.sin(ang) * dist)
            self.knife = (a, b)
            self.update()
        elif kind == "free":
            pt = self._to_image(pos)
            pts = self.draw["pts"]
            if math.hypot(pt[0] - pts[-1][0], pt[1] - pts[-1][1]) >= 1.5 / self.zoom:
                pts.append(pt)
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
        elif kind == "shape":
            ax, ay = self.draw["a"]
            bx, by = self.snap_point(*self._to_image(pos))
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                if self.draw["kind"] == "line":  # in 45°-Schritten
                    ang = round(math.atan2(by - ay, bx - ax) / (math.pi / 4)) * (math.pi / 4)
                    dist = math.hypot(bx - ax, by - ay)
                    bx, by = ax + math.cos(ang) * dist, ay + math.sin(ang) * dist
                else:                            # Quadrat bzw. Kreis
                    side = max(abs(bx - ax), abs(by - ay))
                    bx, by = ax + math.copysign(side, bx - ax), ay + math.copysign(side, by - ay)
            self.draw["b"] = (bx, by)
            self.update()
        elif kind == "pen":
            node = self.draw["nodes"][-1]
            x, y = self._to_image(pos)
            node[2], node[3] = x - node[0], y - node[1]
            self.update()
        elif kind == "persp":
            q = self._clamped(pos)
            self.persp[self._drag[2]] = (q.x(), q.y())
            self.update()
        elif kind == "region":
            _, _, n, grip, start, origin = self._drag
            w, h = self._img_size()
            now = self._clamped(pos)
            r = QRectF(start)
            if grip == "move":
                d = now - origin
                d = QPointF(max(-start.left(), min(w - start.right(), d.x())),
                            max(-start.top(), min(h - start.bottom(), d.y())))
                r.translate(d)
            else:
                if "l" in grip:
                    r.setLeft(now.x())
                if "r" in grip:
                    r.setRight(now.x())
                if "t" in grip:
                    r.setTop(now.y())
                if "b" in grip:
                    r.setBottom(now.y())
                r = r.normalized()
            self.regions[n] = r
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
            elif drag[0] == "xform":
                t, self._xf = self._xf, None
                if t is not None and not t.isIdentity():
                    self.transformed.emit(t.m11(), t.m12(), t.m21(), t.m22(), t.dx(), t.dy())
            elif drag[0] == "knife":
                (ax, ay), (bx, by) = self.knife
                self.knife = None
                if math.hypot(bx - ax, by - ay) > 4 / self.zoom:
                    self.knifeCut.emit(ax, ay, bx, by)
            elif drag[0] == "free":
                d, self.draw = self.draw, None
                if d and len(d["pts"]) >= 4:
                    self.shapeDrawn.emit("free", (d["pts"], 9 / self.zoom))
            elif drag[0] == "crop":
                if self.crop.width() < 4 or self.crop.height() < 4:
                    self.crop = None
                elif self.tool == "region":
                    r, self.crop = self.crop, None
                    self.regionDrawn.emit(r.left(), r.top(), r.right(), r.bottom())
                self.setFocus()
            elif drag[0] == "shape":
                d, self.draw = self.draw, None
                self.update()
                if d and abs(d["b"][0] - d["a"][0]) + abs(d["b"][1] - d["a"][1]) > 3 / self.zoom:
                    self.shapeDrawn.emit(d["kind"], (d["a"], d["b"]))
            elif drag[0] == "pen":
                node = self.draw["nodes"][-1] if self.draw and self.draw["nodes"] else None
                if node and math.hypot(node[2], node[3]) < 4 / self.zoom:
                    node[2] = node[3] = 0.0  # nur geklickt: Ecke ohne Anfasser
                self.update()
            elif drag[0] == "persp":
                self.setFocus()
                self.update()
            elif drag[0] == "region":
                n, start = drag[2], drag[4]
                r = self.regions[n]
                if r.width() < 4 or r.height() < 4:
                    self.regions[n] = r = start
                    self.update()
                if r != start:
                    self.regionEdited.emit(n, r.left(), r.top(), r.right(), r.bottom())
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
        pen = self.draw is not None and self.draw.get("kind") == "pen"
        if pen and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish_pen(False)
        elif pen and key == Qt.Key.Key_Escape:
            self.draw = None
            self.update()
        elif pen and key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.draw["nodes"].pop()
            if not self.draw["nodes"]:
                self.draw = None
            self.update()
        elif self.tool == "persp" and self.persp and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.apply_persp()
        elif self.crop is not None and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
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
        elif self.tool == "draw" and self.draw is not None and self.draw.get("kind") == "pen":
            self.finish_pen(False)
        elif self.tool == "persp":
            self.apply_persp()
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
