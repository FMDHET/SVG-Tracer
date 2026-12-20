"""Weitere Funktionen des Hauptfensters als Mixin: eigene Elemente (Text, Formen), Konturversatz,
Ausrichten, Exportprüfung, Projektversionen und die Laser-Simulation."""
from __future__ import annotations

import json
import math
import os
import tempfile
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFontComboBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton,
                               QSlider, QVBoxLayout, QWidget)

import engine
import laser
import vector
import verify


def _spin(lo, hi, decimals, suffix, value, step=1.0):
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(decimals)
    w.setSuffix(suffix)
    w.setSingleStep(step)
    w.setValue(value)
    return w


class ColorButton(QPushButton):
    def __init__(self, color: str):
        super().__init__()
        self.color = color
        self.clicked.connect(self.choose)
        self._show()

    def _show(self):
        self.setText(self.color)
        dark = engine.luminance(self.color) < 0.5
        self.setStyleSheet(f"background: {self.color}; color: {'#fff' if dark else '#000'}; padding: 4px 10px;")

    def choose(self):
        c = QColorDialog.getColor(QColor(self.color), self, "Farbe")
        if c.isValid():
            self.color = c.name().upper()
            self._show()


# ------------------------------------------------------------------ Text

class TextDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("Text einfügen")
        s = win.settings
        lay = QVBoxLayout(self)
        self.text = QPlainTextEdit(s.value("text_last", "Text") or "Text")
        self.text.setFixedHeight(90)
        lay.addWidget(self.text)
        form = QFormLayout()
        self.font = QFontComboBox()
        if s.value("text_font"):
            self.font.setCurrentFont(QFont(s.value("text_font")))
        self.size = _spin(1.0, 500.0, 1, " mm", float(s.value("text_size", 10) or 10))
        self.bold = QCheckBox("Fett")
        self.bold.setChecked(str(s.value("text_bold", "false")).lower() == "true")
        self.italic = QCheckBox("Kursiv")
        self.italic.setChecked(str(s.value("text_italic", "false")).lower() == "true")
        self.align = QComboBox()
        for key, label in (("left", "Linksbündig"), ("center", "Zentriert"), ("right", "Rechtsbündig")):
            self.align.addItem(label, key)
        self.align.setCurrentIndex(max(0, self.align.findData(s.value("text_align", "center"))))
        self.color = ColorButton(win.draw_color)
        style = QHBoxLayout()
        style.addWidget(self.bold)
        style.addWidget(self.italic)
        style.addStretch(1)
        form.addRow("Schriftart", self.font)
        form.addRow("Schrifthöhe", self.size)
        form.addRow("Stil", style)
        form.addRow("Ausrichtung", self.align)
        form.addRow("Farbe", self.color)
        lay.addLayout(form)
        note = QLabel("Die Schrift wird sofort in Pfade umgewandelt und lässt sich danach wie jede Fläche "
                      "verschieben, umfärben und mit dem Knoten-Werkzeug bearbeiten – aber nicht mehr als Text ändern.")
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(note)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Ok).setText("Einfügen")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def values(self) -> dict:
        return {"text": self.text.toPlainText(), "font": self.font.currentFont().family(),
                "size": self.size.value(), "bold": self.bold.isChecked(), "italic": self.italic.isChecked(),
                "align": self.align.currentData(), "color": self.color.color}


# ------------------------------------------------------------------ Konturversatz

class OffsetDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("Kontur versetzen")
        s = win.settings
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.amount = _spin(0.01, 200.0, 2, " mm", float(s.value("offset_mm", 1.0) or 1.0), 0.1)
        self.outward = QRadioButton("nach außen")
        self.inward = QRadioButton("nach innen")
        (self.inward if s.value("offset_dir") == "in" else self.outward).setChecked(True)
        row = QHBoxLayout()
        row.addWidget(self.outward)
        row.addWidget(self.inward)
        row.addStretch(1)
        self.corners = QComboBox()
        for key, label in (("round", "Rund"), ("miter", "Spitz"), ("bevel", "Abgeschrägt")):
            self.corners.addItem(label, key)
        self.corners.setCurrentIndex(max(0, self.corners.findData(s.value("offset_join", "round"))))
        self.keep = QCheckBox("Original behalten (Versatz als neue Fläche)")
        self.keep.setChecked(str(s.value("offset_keep", "false")).lower() == "true")
        form.addRow("Versatz", self.amount)
        form.addRow("Richtung", row)
        form.addRow("Ecken", self.corners)
        form.addRow(self.keep)
        lay.addLayout(form)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Ok).setText("Versetzen")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)


# ------------------------------------------------------------------ Versionen

def _version_name(version: dict) -> str:
    return version.get("name") or "Unbenannte Version"


class VersionsDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Projektversionen")
        self.resize(460, 360)
        lay = QVBoxLayout(self)
        self.list = QListWidget()
        lay.addWidget(self.list)
        row = QHBoxLayout()
        self.b_new = QPushButton("Aktuellen Stand merken …")
        self.b_restore = QPushButton("Wiederherstellen")
        self.b_delete = QPushButton("Löschen")
        for b in (self.b_new, self.b_restore, self.b_delete):
            row.addWidget(b)
        lay.addLayout(row)
        note = QLabel("Versionen werden mit dem Projekt gespeichert (⇧⌘S). Wiederherstellen ersetzt Regler, "
                      "Radierungen und Flächen-Änderungen durch den gemerkten Stand; ⌘Z nimmt das zurück.")
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(note)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.button(QDialogButtonBox.StandardButton.Close).setText("Schließen")
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self.b_new.clicked.connect(self.add)
        self.b_restore.clicked.connect(self.restore)
        self.b_delete.clicked.connect(self.delete)
        self.list.itemDoubleClicked.connect(lambda _: self.restore())
        self.list.currentRowChanged.connect(lambda _: self.sync())
        self.fill()

    def fill(self):
        self.list.clear()
        for v in reversed(self.win.versions):
            when = v.get("time") or "Zeit unbekannt"
            self.list.addItem(QListWidgetItem(f"{_version_name(v)}   ·   {when}"))
        self.sync()

    def sync(self):
        has = self.list.currentRow() >= 0
        self.b_restore.setEnabled(has)
        self.b_delete.setEnabled(has)

    def index(self) -> int:
        return len(self.win.versions) - 1 - self.list.currentRow()

    def add(self):
        name, ok = QInputDialog.getText(self, "Version merken", "Name dieser Version:",
                                        text=f"Version {len(self.win.versions) + 1}")
        if ok:
            self.win.save_version(name.strip() or f"Version {len(self.win.versions) + 1}")
            self.fill()
            self.list.setCurrentRow(0)

    def restore(self):
        if self.list.currentRow() >= 0:
            if self.win.restore_version(self.index()):
                self.accept()

    def delete(self):
        if self.list.currentRow() >= 0:
            del self.win.versions[self.index()]
            self.win.dirty = True
            self.fill()


# ------------------------------------------------------------------ Simulation

class SimView(QWidget):
    COLORS = {"cut": "#ff3b30", "line": "#0a84ff", "fill": "#30d158"}

    def __init__(self, moves: list, size: tuple[float, float]):
        super().__init__()
        self.moves = moves  # [(Art, Punkte, Startzeit, Dauer, Länge)], Art „travel“ für Leerfahrt
        self.size_mm = size
        self.t = 0.0
        self.show_travel = True
        self.setMinimumSize(640, 420)

    def set_time(self, t: float):
        self.t = t
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#1c1c1e"))
        w, h = self.size_mm
        k = min((self.width() - 24) / max(w, 1e-6), (self.height() - 24) / max(h, 1e-6))
        ox, oy = (self.width() - w * k) / 2, (self.height() - h * k) / 2
        p.setPen(QPen(QColor("#48484a"), 1))
        p.drawRect(QRectF(ox, oy, w * k, h * k))
        to = lambda pt: QPointF(ox + pt[0] * k, oy + pt[1] * k)
        head = None
        for kind, pts, start, dur, length in self.moves:
            if start > self.t:
                p.setPen(QPen(QColor(255, 255, 255, 22), 1))
                if kind != "travel":
                    p.drawPolyline([to(q) for q in pts])
                continue
            done = 1.0 if dur <= 0 else min(1.0, (self.t - start) / dur)
            if kind == "travel":
                if not self.show_travel:
                    if done < 1.0:
                        a, b = pts
                        head = (a[0] + (b[0] - a[0]) * done, a[1] + (b[1] - a[1]) * done)
                    continue
                pen = QPen(QColor("#8e8e93"), 1, Qt.PenStyle.DashLine)
            else:
                pen = QPen(QColor(self.COLORS.get(kind, "#ffffff")), 1.6)
            p.setPen(pen)
            if done >= 1.0:
                p.drawPolyline([to(q) for q in pts])
                continue
            want, shown = length * done, [pts[0]]
            for a, b in zip(pts, pts[1:]):
                seg = math.hypot(b[0] - a[0], b[1] - a[1])
                if seg >= want:
                    f = want / seg if seg else 0.0
                    shown.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
                    break
                want -= seg
                shown.append(b)
            p.drawPolyline([to(q) for q in shown])
            head = shown[-1]
        if head is not None:
            p.setPen(QPen(QColor("#ffffff"), 1.5))
            p.setBrush(QColor("#ffd60a"))
            p.drawEllipse(to(head), 5, 5)
        p.end()


class SimulationDialog(QDialog):
    """Spielt ab, in welcher Reihenfolge der Laser die Pfade abfährt – mit Leerfahrten."""

    def __init__(self, win):
        super().__init__(win)
        self.setWindowTitle("Laser-Simulation")
        self.resize(900, 640)
        prof = win.active_profile()
        speeds = {"cut": float(prof["cut_speed"]), "line": float(prof["engrave_speed"]),
                  "fill": float(prof["engrave_speed"]), "travel": float(prof.get("travel_speed", 200.0) or 200.0)}
        layers = win.laser_lines()
        moves, t, pos = [], 0.0, (0.0, 0.0)
        self.cut_mm = self.travel_mm = 0.0
        xs, ys = [0.0], [0.0]
        for _, _, kind, lines in layers:
            for pts, closed in lines:
                if len(pts) < 2:
                    continue
                pts = list(pts) + ([pts[0]] if closed else [])
                d = math.hypot(pts[0][0] - pos[0], pts[0][1] - pos[1])
                if d > 1e-6:
                    dur = d / speeds["travel"]
                    moves.append(("travel", [pos, pts[0]], t, dur, d))
                    t += dur
                    self.travel_mm += d
                length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
                dur = length / max(speeds[kind], 1e-6)
                moves.append((kind, pts, t, dur, length))
                t += dur
                self.cut_mm += length
                pos = pts[-1]
                xs += [q[0] for q in pts]
                ys += [q[1] for q in pts]
        self.total = t
        self.moves = moves
        self.view = SimView(moves, (max(xs), max(ys)))
        lay = QVBoxLayout(self)
        lay.addWidget(self.view, 1)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        lay.addWidget(self.slider)
        row = QHBoxLayout()
        self.b_play = QPushButton("▶ Abspielen")
        self.speed = QComboBox()
        for label, f in (("Echtzeit", 1.0), ("5×", 5.0), ("20×", 20.0), ("100×", 100.0), ("In 10 Sekunden", 0.0)):
            self.speed.addItem(label, f)
        self.speed.setCurrentIndex(4)
        self.travel = QCheckBox("Leerfahrten zeigen")
        self.travel.setChecked(True)
        self.info = QLabel("")
        row.addWidget(self.b_play)
        row.addWidget(QLabel("Tempo"))
        row.addWidget(self.speed)
        row.addWidget(self.travel)
        row.addStretch(1)
        row.addWidget(self.info)
        lay.addLayout(row)
        legend = QLabel('<span style="color:#ff3b30">■</span> Schneiden &nbsp; '
                        '<span style="color:#0a84ff">■</span> Linien &nbsp; '
                        '<span style="color:#30d158">■</span> Gravur (nur Umrisse, ohne Zeilen) &nbsp; '
                        '<span style="color:#8e8e93">┄</span> Leerfahrt &nbsp;·&nbsp; '
                        "Geschwindigkeiten aus dem aktiven Materialprofil; ohne Beschleunigung gerechnet.")
        legend.setWordWrap(True)
        lay.addWidget(legend)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.button(QDialogButtonBox.StandardButton.Close).setText("Schließen")
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.tick)
        self.b_play.clicked.connect(self.toggle)
        self.slider.valueChanged.connect(self.seek)
        self.travel.toggled.connect(lambda on: (setattr(self.view, "show_travel", on), self.view.update()))
        self._last = 0.0
        self.seek(0)

    def factor(self) -> float:
        f = self.speed.currentData()
        return f if f else max(self.total / 10.0, 1e-6)

    def toggle(self):
        if self.timer.isActive():
            self.timer.stop()
            self.b_play.setText("▶ Abspielen")
            return
        if self.view.t >= self.total:
            self.view.set_time(0.0)
        self._last = time.monotonic()
        self.timer.start()
        self.b_play.setText("❚❚ Pause")

    def tick(self):
        now = time.monotonic()
        t = min(self.total, self.view.t + (now - self._last) * self.factor())
        self._last = now
        self.show_time(t)
        if t >= self.total:
            self.timer.stop()
            self.b_play.setText("▶ Abspielen")

    def seek(self, value: int):
        if not self.slider.signalsBlocked():
            self.show_time(self.total * value / 1000.0, slider=False)

    def show_time(self, t: float, slider: bool = True):
        self.view.set_time(t)
        if slider:
            self.slider.blockSignals(True)
            self.slider.setValue(round(1000 * t / self.total) if self.total else 0)
            self.slider.blockSignals(False)
        self.info.setText(f"{laser.fmt_time(t)} von {laser.fmt_time(self.total)}  ·  "
                          f"{self.cut_mm:.0f} mm Pfad, {self.travel_mm:.0f} mm Leerfahrt  ·  "
                          f"{sum(1 for m in self.moves if m[0] != 'travel')} Pfade")


# ------------------------------------------------------------------ Mixin

class MoreMixin:
    ALIGN = {"left": "Links", "hcenter": "Horizontal zentrieren", "right": "Rechts",
             "top": "Oben", "vcenter": "Vertikal zentrieren", "bottom": "Unten"}

    def _more_init(self):
        self.versions: list = []
        self.untitled: str | None = None
        self.draw_color: str = self.settings.value("draw_color", "#000000") or "#000000"
        self.last_verify: dict | None = None

    def _units(self) -> tuple[float, float]:
        """(Trace-Einheiten je Bildpixel, Trace-Einheiten je Millimeter)."""
        r = self.result
        return r.trace_size[0] / r.out_size[0], r.trace_size[0] / float(self.params()["width_mm"])

    # --- eigene Elemente
    def add_element(self, color: str, d: str, line: bool = False) -> int | None:
        """Fügt eine eigene Fläche oder Linie (Pfad in Trace-Einheiten) hinzu und wählt sie aus."""
        if not self.result or not d:
            return None
        self.edits["added"].append((color, d, "line") if line else (color, d))
        i = len(self.result.paths) + len(self.edits["added"]) - 1
        self.selection = {i}
        self._edits_changed()
        return i

    def new_document(self):
        """Leere Zeichenfläche, auf der sich Text und Formen anlegen lassen."""
        w, ok = QInputDialog.getDouble(self, "Neues Dokument", "Breite in mm:",
                                       float(self.settings.value("new_w", 200) or 200), 5, 3000, 1)
        if not ok:
            return
        h, ok = QInputDialog.getDouble(self, "Neues Dokument", "Höhe in mm:",
                                       float(self.settings.value("new_h", 150) or 150), 5, 3000, 1)
        if ok:
            self.settings.setValue("new_w", w)
            self.settings.setValue("new_h", h)
            self.create_blank(w, h)

    def create_blank(self, w_mm: float, h_mm: float):
        per = max(2.0, min(12.0, 3000 / max(w_mm, h_mm)))  # Bildpixel je mm
        img = QImage(max(8, round(w_mm * per)), max(8, round(h_mm * per)), QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        folder = tempfile.TemporaryDirectory(prefix="svgtracer-")
        target = os.path.join(folder.name, "Unbenannt.png")
        img.save(target, "PNG")
        self._pending_tmp = [folder]
        self._open_image(target, {"params": {**self.params(), "width_mm": w_mm, "bg_remove": True, "bg_color": ""},
                                  "untitled": "Unbenannt"})
        self.setWindowTitle(f"Unbenannt – {self.app_name}")
        self.set_tool("select")

    def text_subs(self, text: str, family: str, size: float, bold: bool, italic: bool, align: str = "left") -> list:
        """Mehrzeiliger Text als Teilpfade; `size` ist die Schrifthöhe (Geviert) in Zieleinheiten."""
        out = []
        font = QFont(family) if family else QFont()
        font.setPixelSize(100)
        font.setBold(bold)
        font.setItalic(italic)
        fm = QFontMetricsF(font)
        k = size / 100.0
        for n, row in enumerate(text.split("\n")):
            if not row.strip():
                continue
            width = fm.horizontalAdvance(row) * k
            x = -width / 2 if align == "center" else -width if align == "right" else 0.0
            subs, _ = self._text_subs(row, x, n * size * 1.25, family, size, bold, italic)
            out += subs
        return out

    def add_text(self):
        if not self.result:
            return
        dlg = TextDialog(self)
        if not dlg.exec():
            return
        v = dlg.values()
        if self.insert_text(**v) is None:
            QMessageBox.information(self, self.app_name, "Der Text ist leer oder enthält keine darstellbaren Zeichen.")
            return
        s = self.settings
        for key, val in (("text_last", v["text"]), ("text_font", v["font"]), ("text_size", v["size"]),
                         ("text_bold", v["bold"]), ("text_italic", v["italic"]), ("text_align", v["align"])):
            s.setValue(key, val)

    def insert_text(self, text: str, font: str, size: float, bold: bool, italic: bool, align: str,
                    color: str, at: tuple[float, float] | None = None) -> int | None:
        """Text mit `size` mm Schrifthöhe; `at` ist die Mitte in Trace-Einheiten (sonst Bildmitte)."""
        _, mm = self._units()
        subs = self.text_subs(text, font, size * mm, bold, italic, align)
        bb = vector.bbox(subs)
        if not subs or bb is None:
            return None
        tw, th = self.result.trace_size
        cx, cy = at if at else (tw / 2, th / 2)
        subs = vector.transform_subs(subs, 1.0, cx - (bb[0] + bb[2]) / 2, cy - (bb[1] + bb[3]) / 2)
        self.set_draw_color(color)
        i = self.add_element(color, vector.subs_d(subs, 2))
        self.set_tool("select")
        self.statusBar().showMessage("Text eingefügt – mit dem Flächen-Werkzeug verschieben, ⌘Z nimmt ihn zurück.", 7000)
        return i

    def set_draw_color(self, color: str):
        self.draw_color = color
        self.settings.setValue("draw_color", color)
        if hasattr(self, "b_draw_color"):
            self.b_draw_color.color = color
            self.b_draw_color._show()

    def _draw_changed(self):
        self.canvas.draw_shape = self.draw_shape.currentData()
        self.canvas.draw = None
        if self.b_draw_color.color != self.draw_color:
            self.draw_color = self.b_draw_color.color
            self.settings.setValue("draw_color", self.draw_color)
        self.canvas.draw_color = QColor(self.draw_color)
        self.draw_outline.setEnabled(self.canvas.draw_shape != "line")
        self.canvas.update()

    def shape_drawn(self, kind: str, data):
        """Eine mit dem Zeichenwerkzeug aufgezogene Form (Bildpixel) als eigenes Element anlegen."""
        if not self.result:
            self.statusBar().showMessage("Einen Moment – der erste Trace läuft noch.", 4000)
            return
        k, _ = self._units()
        outline = self.draw_outline.isChecked()
        if kind == "free":
            pts, near = data
            closed = len(pts) > 8 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= near
            if closed:
                pts = pts[:-1]
            pts = [(x * k, y * k) for x, y in pts]
            tol = max(0.4, near * k / 2.2)
            d = vector.redraw(pts, closed, tol, 70.0) or vector.polyline_d(vector.rdp(pts, tol / 2), closed)
            self.add_element(self.draw_color, d, outline or not closed)
            return
        if kind == "pen":
            nodes, closed = data
            segs = []
            for a, b in zip(nodes, nodes[1:] + ([nodes[0]] if closed else [])):
                if not (a[2] or a[3] or b[2] or b[3]):
                    segs.append((b[0], b[1]))
                else:
                    segs.append((a[0] + a[2], a[1] + a[3], b[0] - b[2], b[1] - b[3], b[0], b[1]))
            if closed and segs and len(segs[-1]) == 2:
                segs = segs[:-1]  # die gerade Schlusskante ergibt sich aus dem Schließen
            subs = [((nodes[0][0], nodes[0][1]), segs, closed)]
            line = outline or not closed
        else:
            (ax, ay), (bx, by) = data
            if kind == "line":
                subs, line = [((ax, ay), [(bx, by)], False)], True
            elif kind == "ellipse":
                subs = [vector._ellipse_sub((ax + bx) / 2, (ay + by) / 2, abs(bx - ax) / 2, abs(by - ay) / 2, True)]
                line = outline
            else:
                x0, x1, y0, y1 = min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)
                subs, line = [((x0, y0), [(x1, y0), (x1, y1), (x0, y1)], True)], outline
        d = vector.subs_d(vector.transform_subs(subs, k), 2)
        self.add_element(self.draw_color, d, line)

    # --- Konturversatz
    def offset_selection(self):
        items = self._filled_selection()
        if not items or not self.result:
            self.statusBar().showMessage("Dafür zuerst mit dem Flächen-Werkzeug mindestens eine Fläche auswählen.", 6000)
            return
        dlg = OffsetDialog(self)
        if not dlg.exec():
            return
        s = self.settings
        s.setValue("offset_mm", dlg.amount.value())
        s.setValue("offset_dir", "in" if dlg.inward.isChecked() else "out")
        s.setValue("offset_join", dlg.corners.currentData())
        s.setValue("offset_keep", dlg.keep.isChecked())
        done, gone = self.apply_offset(items, dlg.amount.value(), dlg.inward.isChecked(),
                                       dlg.corners.currentData(), dlg.keep.isChecked())
        text = f"{done} Fläche{'n' if done != 1 else ''} um {dlg.amount.value():g} mm versetzt."
        if gone:
            text += f" {gone} waren dafür zu schmal und sind unverändert geblieben."
        self.statusBar().showMessage(text, 8000)

    def apply_offset(self, items: list, mm_amount: float, inward: bool, join: str = "round",
                     keep: bool = False) -> tuple[int, int]:
        _, mm = self._units()
        stroker = QPainterPathStroker()
        stroker.setWidth(2 * mm_amount * mm)
        stroker.setJoinStyle({"miter": Qt.PenJoinStyle.MiterJoin, "bevel": Qt.PenJoinStyle.BevelJoin}
                             .get(join, Qt.PenJoinStyle.RoundJoin))
        stroker.setMiterLimit(4.0)
        stroker.setCurveThreshold(0.05)
        moved = self.edits["moved"]
        done = gone = 0
        fresh = set()
        for i in items:
            dx, dy = moved.get(i, (0.0, 0.0))
            path = self._qpath(i).translated(dx, dy)
            band = stroker.createStroke(path)
            band.setFillRule(Qt.FillRule.WindingFill)
            new = path.subtracted(band) if inward else path.united(band)
            d = vector.subs_d(self._path_to_subs(new.simplified()), 2)
            if not d:
                gone += 1
                continue
            color = self.edits["colored"].get(i) or self._element(i)[0]
            if keep:
                self.edits["added"].append((color, d))
                fresh.add(len(self.result.paths) + len(self.edits["added"]) - 1)
            else:
                self._store_path(i, d)
                fresh.add(i)
            done += 1
        if done:
            self.selection = fresh
            self._load_nodes(None)
            self._edits_changed()
        return done, gone

    # --- Ausrichten und Verteilen
    def _sel_boxes(self) -> dict:
        boxes = {}
        moved = self.edits["moved"]
        for i in sorted(self.selection):
            bb = self._bbox(i)[0]
            if bb is not None:
                dx, dy = moved.get(i, (0.0, 0.0))
                boxes[i] = (bb[0] + dx, bb[1] + dy, bb[2] + dx, bb[3] + dy)
        return boxes

    def align(self, mode: str, to_page: bool = False):
        """Richtet die Auswahl aus – mehrere Flächen aneinander, eine einzelne an der Zeichenfläche."""
        boxes = self._sel_boxes()
        if not boxes or not self.result:
            self.statusBar().showMessage("Dafür zuerst mit dem Flächen-Werkzeug Flächen auswählen.", 6000)
            return
        if len(boxes) < 2 or to_page:
            ref = (0.0, 0.0, float(self.result.trace_size[0]), float(self.result.trace_size[1]))
        else:
            ref = (min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values()),
                   max(b[2] for b in boxes.values()), max(b[3] for b in boxes.values()))
        moved = self.edits["moved"]
        for i, b in boxes.items():
            dx = dy = 0.0
            if mode == "left":
                dx = ref[0] - b[0]
            elif mode == "right":
                dx = ref[2] - b[2]
            elif mode == "hcenter":
                dx = (ref[0] + ref[2]) / 2 - (b[0] + b[2]) / 2
            elif mode == "top":
                dy = ref[1] - b[1]
            elif mode == "bottom":
                dy = ref[3] - b[3]
            elif mode == "vcenter":
                dy = (ref[1] + ref[3]) / 2 - (b[1] + b[3]) / 2
            elif mode == "center":
                dx = (ref[0] + ref[2]) / 2 - (b[0] + b[2]) / 2
                dy = (ref[1] + ref[3]) / 2 - (b[1] + b[3]) / 2
            ox, oy = moved.get(i, (0.0, 0.0))
            moved[i] = (round(ox + dx, 3), round(oy + dy, 3))
        self._edits_changed()

    def distribute(self, axis: str):
        """Gleiche Abstände zwischen den ausgewählten Flächen (äußere bleiben stehen)."""
        boxes = self._sel_boxes()
        if len(boxes) < 3:
            self.statusBar().showMessage("Zum Verteilen mindestens drei Flächen auswählen (⇧ + Klick).", 6000)
            return
        a, b = (0, 2) if axis == "h" else (1, 3)
        order = sorted(boxes, key=lambda i: (boxes[i][a] + boxes[i][b]) / 2)
        span = boxes[order[-1]][b] - boxes[order[0]][a]
        gap = (span - sum(boxes[i][b] - boxes[i][a] for i in order)) / (len(order) - 1)
        pos = boxes[order[0]][a]
        moved = self.edits["moved"]
        for i in order:
            delta = pos - boxes[i][a]
            ox, oy = moved.get(i, (0.0, 0.0))
            moved[i] = (round(ox + delta, 3), oy) if axis == "h" else (ox, round(oy + delta, 3))
            pos += boxes[i][b] - boxes[i][a] + gap
        self._edits_changed()

    # --- Exportprüfung
    def verify_export(self, path: str, layers: list | None = None) -> str:
        """Liest die geschriebene Datei wieder ein und vergleicht sie mit dem Soll. Liefert einen
        kurzen Text für die Statuszeile; bei Abweichungen erscheint zusätzlich eine Warnung."""
        if not self.a_verify.isChecked() or not self.result:
            return ""
        try:
            want = verify.expected(layers if layers is not None else engine.laser_layers(
                self.result, float(self.params()["width_mm"]), self.hidden, self.recolor, self.edits, self._layers()))
            res = verify.check(path, want, unit_mm=float(self.params()["width_mm"]) / self.result.trace_size[0])
        except Exception as exc:  # die Prüfung darf den Export nie verhindern
            self.last_verify = {"ok": False, "problems": [f"Prüfung nicht möglich: {exc}"], "found": {}}
            return "  ·  Exportprüfung nicht möglich"
        self.last_verify = res
        if res["ok"]:
            return f"  ·  geprüft ✓ ({verify.text(res)})"
        if not self.headless:
            QMessageBox.warning(
                self, self.app_name, "Die Exportprüfung hat Abweichungen gefunden.\n\n"
                f"Datei: {os.path.basename(path)}\n\n" + "\n".join("•  " + p for p in res["problems"])
                + "\n\nDie Datei wurde geschrieben, sollte aber vor dem Lasern kontrolliert werden.")
        return f"  ·  Exportprüfung: {len(res['problems'])} Abweichung(en) – {res['problems'][0]}"

    def verify_files(self, checks: list) -> str:
        """Exportprüfung für mehrere Dateien: [(Pfad, Soll-Ebenen)]. Liefert den Text für die Statuszeile."""
        if not self.a_verify.isChecked() or not self.result or not checks:
            return ""
        unit = float(self.params()["width_mm"]) / self.result.trace_size[0]
        bad = []
        for path, layers in checks:
            try:
                res = verify.check(path, verify.expected(layers), unit_mm=unit)
            except Exception as exc:
                res = {"ok": False, "problems": [f"Prüfung nicht möglich: {exc}"], "found": {}}
            if not res["ok"]:
                bad.append(f"{os.path.basename(path)}: " + "; ".join(res["problems"][:2]))
        self.last_verify = {"ok": not bad, "problems": bad, "found": {}, "files": len(checks)}
        if not bad:
            return f"  ·  {len(checks)} Dateien geprüft ✓"
        if not self.headless:
            QMessageBox.warning(
                self, self.app_name, "Die Exportprüfung hat Abweichungen gefunden.\n\n"
                + "\n".join("•  " + b for b in bad[:10])
                + "\n\nDie Dateien wurden geschrieben, sollten aber vor dem Lasern kontrolliert werden.")
        return f"  ·  Exportprüfung: {len(bad)} von {len(checks)} Dateien mit Abweichungen"

    # --- Versionen
    def _snap_json(self, snap: tuple) -> dict:
        (params, ops, hidden, recolor, deleted, moved, colored, sig, paths, added, regions, order, locked, groups) = snap
        return {"params": dict(params), "ops": [list(o) for o in ops], "hidden": sorted(hidden),
                "recolor": dict(recolor), "deleted": sorted(deleted),
                "moved": {str(i): list(v) for i, v in moved}, "colored": {str(i): c for i, c in colored},
                "sig": sig, "paths": {str(i): d for i, d in paths}, "added": [list(t) for t in added],
                "regions": [[list(box), dict(rp)] for box, rp in regions],
                "order": list(order), "locked": sorted(locked), "groups": dict(groups)}

    def _snap_from(self, data: dict) -> tuple:
        params = {**engine.DEFAULTS, **{k: v for k, v in data.get("params", {}).items() if k in engine.DEFAULTS}}
        ops = []
        for o in engine.normalize_ops(data.get("ops", [])):
            ops.append(o)
        return (tuple(sorted(params.items())), tuple(ops), frozenset(data.get("hidden", [])),
                tuple(sorted(data.get("recolor", {}).items())), frozenset(int(i) for i in data.get("deleted", [])),
                tuple(sorted((int(i), (float(v[0]), float(v[1]))) for i, v in data.get("moved", {}).items())),
                tuple(sorted((int(i), str(c)) for i, c in data.get("colored", {}).items())), data.get("sig", ""),
                tuple(sorted((int(i), str(d)) for i, d in data.get("paths", {}).items())),
                tuple(tuple(str(v) for v in t) for t in data.get("added", [])),
                tuple((tuple(float(v) for v in box), tuple(sorted(rp.items()))) for box, rp in data.get("regions", [])),
                tuple(data.get("order", [])), frozenset(data.get("locked", [])),
                tuple(sorted(data.get("groups", {}).items())))

    def save_version(self, name: str):
        if not self.path:
            return
        self.versions.append({"name": name, "time": time.strftime("%d.%m.%Y %H:%M"),
                              "state": self._snap_json(self.snapshot())})
        self.dirty = True
        self.statusBar().showMessage(f"Version „{name}“ gemerkt. Sie wird mit dem Projekt gespeichert (⇧⌘S).", 7000)

    def restore_version(self, index: int):
        if not (0 <= index < len(self.versions)):
            return False
        v = self.versions[index]
        try:  # erst vollständig prüfen und umwandeln – bei einem Fehler bleibt der Stand, wie er ist
            engine.check_version_state(v.get("state"))
            if self.source is not None:
                engine.check_ops_apply(self.source, v["state"].get("ops", []))
            snap = self._snap_from(v["state"])
        except Exception as exc:
            QMessageBox.warning(self, "SVG Tracer", f"Die Version „{_version_name(v)}“ ist beschädigt und wurde nicht "
                                                f"wiederhergestellt. Das Dokument ist unverändert.\n\n{exc}")
            return False
        self._restore(snap)
        self.commit()
        self.statusBar().showMessage(f"Version „{_version_name(v)}“ wiederhergestellt. ⌘Z nimmt das zurück.", 7000)
        return True

    def show_versions(self):
        if self.path:
            VersionsDialog(self).exec()

    def show_simulation(self):
        if self.result:
            SimulationDialog(self).exec()
