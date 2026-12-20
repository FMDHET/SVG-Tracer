"""Hauptfenster, Teil „Aufbau“: Seitenleiste, Werkzeugleisten und Menüs."""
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

import gui_extra
import gui_more

from gui_dialogs import *  # noqa: F401,F403 – Zeichenfläche, Bausteine und Dialoge


class BuildMixin:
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
        self.build_obj_panel(sb)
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
        self.b_region_delete.setToolTip("Entfernt den Bereich; dort gelten wieder die Einstellungen des übrigen Bildes.")
        for b in (self.b_region_load, self.b_region_store, self.b_region_delete):
            row.addWidget(b)
        rb.addLayout(row)
        self.b_region_clear = self._button("Alle Bereiche entfernen", self.region_clear,
                                           "Entfernt alle Bereiche; das ganze Bild folgt wieder den Reglern.")
        rb.addWidget(self.b_region_clear)
        self.region_info = QLabel("")
        self.region_info.setWordWrap(True)
        self.region_info.setStyleSheet("color: palette(placeholder-text);")
        rb.addWidget(self.region_info)
        g.addWidget(self.region_box)
        self.draw_box = QWidget()
        db = QVBoxLayout(self.draw_box)
        db.setContentsMargins(0, 0, 0, 0)
        db.setSpacing(4)
        row = QHBoxLayout()
        self.draw_shape = QComboBox()
        for key, text in DRAW_SHAPES:
            self.draw_shape.addItem(text, key)
        self.draw_shape.currentIndexChanged.connect(lambda _: self._draw_changed())
        self.b_draw_color = gui_more.ColorButton(self.draw_color)
        self.b_draw_color.clicked.connect(lambda: self._draw_changed())
        row.addWidget(self.draw_shape, 1)
        row.addWidget(self.b_draw_color)
        db.addLayout(row)
        self.draw_outline = QCheckBox("Nur Kontur (Linie statt Fläche)")
        self.draw_outline.setToolTip("Geschlossene Formen werden als Linie angelegt – zum Schneiden statt Gravieren.")
        db.addWidget(self.draw_outline)
        db.addWidget(self._button("Text einfügen …", self.add_text))
        g.addWidget(self.draw_box)
        self.persp_box = QWidget()
        pb = QHBoxLayout(self.persp_box)
        pb.setContentsMargins(0, 0, 0, 0)
        pb.addWidget(self._button("Entzerren", self.canvas.apply_persp))
        pb.addWidget(self._button("Ecken zurücksetzen", self.canvas.reset_persp))
        g.addWidget(self.persp_box)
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
        self.a_close = act("Bild schließen", self.close_image, "Ctrl+W")
        self.a_close.setToolTip("Schließt das geöffnete Bild; das Programm bleibt offen.")
        self.a_new = act("Neu …", self.new_document, "Ctrl+N")
        self.a_new.setToolTip("Leere Zeichenfläche für Text und eigene Formen.")
        self.a_versions = act("Versionen …", self.show_versions)
        self.a_verify = act("Export nach dem Speichern prüfen", lambda: self.settings.setValue(
            "verify_export", self.a_verify.isChecked()), checkable=True)
        self.a_verify.setChecked(str(self.settings.value("verify_export", "true")).lower() != "false")
        self.a_verify.setToolTip("Liest SVG, DXF und LightBurn-Dateien nach dem Speichern wieder ein und "
                                 "vergleicht Pfadanzahl und Maße mit dem Soll.")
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
        fm.addAction(self.a_new)
        fm.addAction(self.a_open)
        self.recent_menu = fm.addMenu("Zuletzt geöffnet")
        self._fill_recent()
        fm.addAction(self.a_close)
        fm.addAction(self.a_project)
        fm.addAction(self.a_versions)
        fm.addSeparator()
        self.a_lightburn = act("LightBurn-Projekt exportieren …", self.save_lightburn, "Ctrl+Shift+L")
        fm.addActions([self.a_save, self.a_save_outline, self.a_dxf, self.a_lightburn, self.a_layers, self.a_copy])
        fm.addAction(self.a_config)
        fm.addAction(self.a_verify)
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
        a_cut = act("Objekte ausschneiden", self.cut_selection, "Ctrl+X")
        a_copy_obj = act("Objekte kopieren", self.copy_selection, "Ctrl+C")
        self.a_paste = act("Objekte einfügen", self.paste_objects, "Ctrl+V")
        a_dup = act("Objekte duplizieren", self.duplicate_selection, "Ctrl+D")
        em.addActions([a_cut, a_copy_obj, self.a_paste, a_dup])
        tm = em.addMenu("Auswahl umformen")
        a_flip_h = act("Auswahl horizontal spiegeln", lambda: self.flip_selection("h"))
        a_flip_v = act("Auswahl vertikal spiegeln", lambda: self.flip_selection("v"))
        a_rot_r = act("Auswahl 90° im Uhrzeigersinn drehen", lambda: self.rotate_selection(90))
        a_rot_l = act("Auswahl 90° gegen den Uhrzeigersinn drehen", lambda: self.rotate_selection(-90))
        a_rot_180 = act("Auswahl um 180° drehen", lambda: self.rotate_selection(180))
        tm.addActions([a_flip_h, a_flip_v, a_rot_r, a_rot_l, a_rot_180])
        self.obj_actions = [a_cut, a_copy_obj, a_dup, a_flip_h, a_flip_v, a_rot_r, a_rot_l, a_rot_180]
        self.a_dupes = act("Doppelte Objekte entfernen", self.remove_duplicates)
        em.addAction(self.a_dupes)
        em.addSeparator()
        a_union = act("Flächen vereinigen", lambda: self.boolean("union"), "Ctrl+Shift+U")
        a_subtract = act("Flächen abziehen (unterste minus übrige)", lambda: self.boolean("subtract"))
        a_intersect = act("Schnittmenge bilden", lambda: self.boolean("intersect"))
        self.bool_actions = [a_union, a_subtract, a_intersect]
        em.addActions(self.bool_actions)
        self.a_offset = act("Kontur versetzen …", self.offset_selection, "Ctrl+Shift+O")
        em.addAction(self.a_offset)
        am = em.addMenu("Ausrichten und Verteilen")
        self.align_actions = []
        for key, text in gui_more.MoreMixin.ALIGN.items():
            a = act("Ausrichten: " + text, lambda k=key: self.align(k))
            self.align_actions.append(a)
            am.addAction(a)
            if key == "right":
                am.addSeparator()
        am.addSeparator()
        a_page = act("Auf der Zeichenfläche zentrieren", lambda: self.align("center", True))
        a_dist_h = act("Horizontal verteilen", lambda: self.distribute("h"))
        a_dist_v = act("Vertikal verteilen", lambda: self.distribute("v"))
        self.align_actions += [a_page, a_dist_h, a_dist_v]
        am.addActions([a_page, a_dist_h, a_dist_v])
        em.addSeparator()
        self.a_text = act("Text einfügen …", self.add_text, "Ctrl+T")
        em.addAction(self.a_text)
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
        a_next = act("Nächster Tab", lambda: self.next_doc(1), "Meta+Tab")
        a_prev = act("Voriger Tab", lambda: self.next_doc(-1), "Meta+Shift+Tab")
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
        vm.addSeparator()
        vm.addActions([a_next, a_prev])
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
        self.a_sim = act("Simulation …", self.show_simulation)
        self.a_sim.setToolTip("Spielt die Schnittreihenfolge mit Leerfahrten ab.")
        a_profiles = act("Materialprofile …", lambda: gui_extra.ProfilesDialog(self).exec())
        self.a_nest = act("Mehrfachanordnung …", lambda: self.ensure_fresh() and gui_extra.NestDialog(self).exec(), "Ctrl+Shift+N")
        self.a_order = act("Schnittreihenfolge optimieren (DXF, LightBurn)", lambda: self.settings.setValue(
            "cut_order", self.a_order.isChecked()), checkable=True)
        self.a_order.setChecked(self.pref("cut_order"))
        self.a_order.setToolTip("Innenkonturen vor Außenkonturen und kurze Leerfahrten.")
        lm.addActions([self.a_check, self.a_repair, self.a_thick, self.a_bridges])
        lm.addSeparator()
        lm.addActions([self.a_time, self.a_sim, a_profiles, self.a_nest])
        lm.addSeparator()
        lm.addActions([self.a_order, self.a_lightburn])
        self.result_actions = [self.a_lightburn, self.a_repair, self.a_bridges, self.a_thick, self.a_time,
                               self.a_nest, self.a_layer_dialog, self.a_sim, self.a_text, self.a_offset,
                               *self.align_actions]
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
