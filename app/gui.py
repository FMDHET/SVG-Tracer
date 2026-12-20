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


import gui_build
import gui_edit
import gui_export
import gui_extra
import gui_files
import gui_more
import gui_obj
import gui_tabs

from gui_dialogs import *  # noqa: F401,F403 – Zeichenfläche, Bausteine und Dialoge


class MainWindow(gui_build.BuildMixin, gui_files.FilesMixin, gui_edit.EditMixin, gui_export.ExportMixin,
                 gui_tabs.TabsMixin, gui_more.MoreMixin,
                 gui_obj.ObjMixin, QMainWindow):
    app_name = APP_NAME
    project_ext = PROJECT_EXT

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
        self.autosave_error = ""
        self.source_name = ""
        self._more_init()
        self._obj_init()
        self._tabs_init()
        self.last_lightburn = None
        self.import_notes: dict = {}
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
        self.load_stamp = 0
        self.work_path: str | None = None    # eigene Kopie des Bildes; siehe _open_image
        self._pending_key = self._result_key = None  # wozu der laufende Trace bzw. das Ergebnis gehört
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
        self.canvas.shapeDrawn.connect(self.shape_drawn)
        self.canvas.transformed.connect(self.canvas_transformed)
        self.canvas.knifeCut.connect(self.knife_cut)
        self.canvas.regionPicked.connect(lambda n: self._sync_regions())
        self.canvas.regionEdited.connect(self.region_resized)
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
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        left.addWidget(self.tabbar)
        left.addWidget(self.canvas, 1)
        lay.addLayout(left, 1)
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
        self.apply_appearance()
        cores = self.pref("cores") or (os.cpu_count() or 1)
        if os.environ.get("SVGTRACER_CORES") != str(cores):
            os.environ["SVGTRACER_CORES"] = str(cores)  # gilt für den Trace-Prozess ab dem nächsten Start
            if not self.client.busy:
                self.client._kill()
                self.client._spawn()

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
        self.draw_box.setVisible(tool == "draw")
        self.persp_box.setVisible(tool == "persp")
        if tool == "draw":
            self._draw_changed()
        self.node_box.setVisible(tool == "node")
        self.region_box.setVisible(tool == "region")
        if tool in ("select", "node", "draw", "knife") and self.canvas.mode not in ("svg", "outline"):
            self.set_view("svg")  # Flächen sieht man nur in der SVG-Ansicht
        if tool == "persp" and self.canvas.mode != "orig":
            self.set_view("orig")  # entzerrt wird das Originalbild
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
        for a in self.image_actions + [self.a_project, self.a_versions]:
            a.setEnabled(has)
        self.a_close.setEnabled(has or len(self.docs) > 1)
        self._sync_tabs()
        if self.regions and 0 <= self.canvas.region_active < len(self.regions):
            self.region_info.setText(self._region_diff(self.canvas.region_active))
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
        self._obj_sync()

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

    # --- Bildbearbeitung
    def add_op(self, op):
        if not self.path:
            return
        geom = op[0] in engine.GEOM_OPS
        self.ops.append(op)
        if op[0] == "persp":
            self.set_tool("pan")
            self.statusBar().showMessage(f"Entzerrt auf {op[9]} × {op[10]} px. ⌘Z nimmt das zurück.", 7000)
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
        self._pending_key = self._fresh_key()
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
        self.client.request(self.job, self.work_path or self.path, p, self.canvas.mode == "prepared",
                            tuple(self.ops), draft, self.load_stamp)
        self.canvas.set_busy(True)
        self._update_buttons()

    # --- Ist das Ergebnis aktuell?
    def _fresh_key(self):
        """Alles, wovon das Ergebnis abhängt: Bild, Einstellungen, Bildbearbeitung, lokale Bereiche."""
        return (self.load_stamp, repr(sorted(self.params().items())), repr(tuple(self.ops)),
                repr(self._regions_key()), self.bypass)

    def is_fresh(self) -> bool:
        return (self.result is not None and not self.debounce.isActive()
                and self._result_key == self._fresh_key())

    def ensure_fresh(self) -> bool:
        """Vor jedem Export: Stimmt das Ergebnis nicht mit den aktuellen Einstellungen überein (ein Trace
        läuft noch oder steht aus), wird es erst fertig gerechnet. Liefert False, wenn das abgebrochen
        wurde oder scheiterte – dann darf nichts exportiert werden."""
        if not self.path:
            return False
        if self.bypass:
            self.bypass = None  # ein zum Vergleich ausgesetzter Filter gehört nicht in den Export
        if self.is_fresh():
            return True
        running = self.client.busy and not self.debounce.isActive() and self._pending_key == self._fresh_key()
        if not running:
            self.start_trace(final=True)
        failed: list = []
        note = failed.append
        self.client.failed.connect(note)
        box = QProgressDialog("Die Einstellungen wurden geändert –\ndas Ergebnis wird erst fertig berechnet …",
                              "Abbrechen", 0, 0, self)
        box.setWindowTitle(APP_NAME)
        box.setWindowModality(Qt.WindowModality.WindowModal)
        box.setMinimumDuration(300)
        try:
            while not self.is_fresh() and not failed and not box.wasCanceled():
                QApplication.processEvents()
                time.sleep(0.005)
        finally:
            self.client.failed.disconnect(note)
            box.close()
        if self.is_fresh():
            return True
        self.statusBar().showMessage(
            "Nicht exportiert: " + (f"Der Trace ist fehlgeschlagen ({failed[0]})." if failed else
                                    "Die Berechnung wurde abgebrochen – das Ergebnis passt noch nicht zu den "
                                    "Einstellungen."), 9000)
        return False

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
        self._result_key = self._pending_key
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
                extra = (f" ({self._carry_loose} davon nur über die Lage zugeordnet, weil sich die Farbe "
                         "geändert hat – bitte kurz prüfen)") if getattr(self, "_carry_loose", 0) else ""
                self.statusBar().showMessage(f"Neuer Trace: {kept} Flächen-Änderungen übernommen{extra}.", 9000)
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
        # Zweiter Durchgang: Hat sich die Farbe geändert (andere Farbanzahl, andere Quantisierung),
        # zählt die Lage – unter gleich gut passenden Elementen gewinnt die ähnlichste Farbe.
        rgb = lambda c: tuple(int(c[n:n + 2], 16) for n in (1, 3, 5)) if isinstance(c, str) and len(c) == 7 else (0, 0, 0)
        loose = 0
        self._carry_log = []
        for i, (fill, box) in sorted(ref.items()):
            if i in mapping:
                continue
            best = None
            area = max(1e-6, (box[2] - box[0]) * (box[3] - box[1]))
            want = rgb(fill)
            for j, (other, _) in enumerate(result.paths):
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
                iou = iw * ih / max(union, 1e-6)
                if iou < 0.8:
                    continue
                have = rgb(other)
                dist = sum(abs(a - c) for a, c in zip(want, have)) / 765.0
                if dist > 0.2:    # deutlich andere Farbe an gleicher Stelle: ein anderes Element
                    continue
                score = iou - 0.4 * dist
                if best is None or score > best[0]:
                    best = (score, j)
            if best:
                mapping[i] = best[1]
                taken.add(best[1])
                loose += 1
                self._carry_log.append((fill, result.paths[best[1]][0], round(best[0], 2), box, boxes[best[1]]))
        self._carry_loose = loose
        used = set(old["deleted"]) | set(old["moved"]) | set(old["colored"]) | set(old["paths"])
        n_old = getattr(self, "_edit_n", len(result.paths))
        added_map = {}
        for j, item in enumerate(old["added"]):
            color, d = item[0], item[1]
            if f != 1.0:
                d = vector.subs_d(vector.transform_subs(vector.parse_d(d), f), 2)
            new["added"].append((color, d) + tuple(item[2:]))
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
        # auch beim Start über eine Datei zuerst die Sicherung anbieten – sie wird sonst überschrieben
        QTimer.singleShot(0, lambda: win.offer_recovery() or win.open_path(start))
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
