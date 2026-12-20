"""Hauptfenster, Teil „Laser, Prüfung und Export“."""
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


class ExportMixin:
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
        if not self.result or not self.ensure_fresh():
            return
        path, _ = self.ask_save("LightBurn-Projekt exportieren", self._stem() + ".lbrn2",
                                              "LightBurn-Projekt (*.lbrn2)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            layers, merged = laser.lightburn_plan(self.laser_lines())
            with engine.atomic(path, encoding="utf-8") as fh:
                fh.write(laser.lightburn(layers, self.laser_settings()))
        except OSError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
            return
        QApplication.restoreOverrideCursor()
        profile = f"Profil „{self.profile}“" if self.profile else "Standardwerte, kein Materialprofil aktiv"
        self.statusBar().showMessage(
            f"LightBurn-Projekt gespeichert ({len(layers)} Ebenen, {profile}): {path}" + self._write_config(path)
            + self.verify_export(path, layers), 9000)
        if merged and not self.headless:
            QMessageBox.information(
                self, APP_NAME, f"LightBurn kennt höchstens {laser.LIGHTBURN_LAYERS} Ebenen.\n\n"
                f"Die {merged} Farbebenen mit den wenigsten Flächen wurden deshalb zur Ebene "
                f"„Weitere Farben ({merged})“ zusammengelegt. Alle Pfade und die Schnittkontur sind enthalten.\n\n"
                "Wer jede Farbe einzeln einstellen möchte, fasst vorher Farben zusammen oder verringert "
                "die Farbanzahl.")
        self.last_lightburn = (len(layers), merged)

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

    def _config_covers(self) -> bool:
        """Ob die Konfigurationsdatei neben einem Export den ganzen Stand festhält. Nur dann
        darf ein Export die Nachfrage beim Schließen ersparen: Die Konfiguration kennt Regler,
        ausgeblendete und umgefärbte Farben – alles andere steht allein in der Projektdatei."""
        if self.project_path or self.untitled or self.imported or not self.path or engine.is_scratch(self.path) \
                or not self.source_unchanged():
            return False  # Projekt wäre veraltet bzw. das bearbeitete Bild gibt es nur noch als Arbeitskopie
        if self.ops or self._has_edits() or self.regions or self.versions:
            return False
        return not (self.layer_order or self.locked or self.groups or self.canvas.guides)

    def source_unchanged(self) -> bool:
        """Ob die Quelldatei noch da ist und Byte für Byte dem Bild entspricht, mit dem gearbeitet wird.
        Wurde sie ersetzt oder verändert, steckt das bearbeitete Bild nur noch in der Arbeitskopie –
        dann genügt ein Export mit Konfigurationsdatei nicht, um den Stand wiederzubekommen."""
        if not self.path or not self.work_path:
            return False
        if self.work_path == self.path:
            return os.path.isfile(self.path)
        return engine.same_file(self.path, self.work_path)

    def _stem(self) -> str:
        if self.project_path:
            return os.path.splitext(self.project_path)[0]
        if self.untitled:  # neues Dokument: nicht den temporären Ordner vorschlagen
            start = self.settings.value("last_dir", os.path.expanduser("~/Documents"))
            return os.path.join(start if os.path.isdir(str(start)) else os.path.expanduser("~"), self.untitled)
        if self.imported and os.path.isabs(self.imported["name"]) \
                and os.path.isdir(os.path.dirname(self.imported["name"])) \
                and not engine.is_scratch(self.imported["name"]):
            return os.path.splitext(os.path.abspath(self.imported["name"]))[0]  # neben der geöffneten SVG
        if self.path and engine.is_scratch(self.path):
            # Das Bild liegt nur in einem Zwischenordner (geöffnete SVG, Projekt, Wiederherstellung):
            # Dort darf nichts gespeichert werden – der Ordner verschwindet mit dem Dokument.
            start = self.settings.value("last_dir", os.path.expanduser("~/Documents"))
            name = os.path.splitext(os.path.basename(self.source_name or "trace"))[0]
            return os.path.join(start if os.path.isdir(str(start)) and not engine.is_scratch(str(start))
                                else os.path.expanduser("~/Documents"), name)
        return os.path.splitext(self.path)[0] if self.path else "trace"

    def scratch_refused(self, path: str) -> bool:
        """Warnt, wenn das Ziel in einem Zwischenordner der App liegt. Liefert, ob abgelehnt wurde."""
        if not path or not engine.is_scratch(path):
            return False
        QMessageBox.warning(
            self, APP_NAME, "Dieser Ordner ist ein Zwischenordner der App und wird beim Schließen des "
            "Dokuments gelöscht.\n\nBitte einen anderen Speicherort wählen – es wurde nichts gespeichert.")
        return True

    def ask_save(self, title: str, suggestion: str, pattern: str) -> tuple[str, str]:
        """Speichern-Dialog; ein Ziel im Zwischenordner der App wird abgelehnt."""
        path, chosen = QFileDialog.getSaveFileName(self, title, suggestion, pattern)
        return ("", chosen) if self.scratch_refused(path) else (path, chosen)

    def save_svg(self, outline: bool):
        if not self.result or not self.ensure_fresh():
            return
        suggestion = self._stem() + ("_konturen.svg" if outline else ".svg")
        path, _ = self.ask_save("SVG speichern", suggestion, "SVG (*.svg)")
        if not path:
            return
        try:
            with engine.atomic(path, encoding="utf-8") as fh:
                fh.write(self.current_svg(outline))
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Speichern fehlgeschlagen.\n\n{exc}")
            return
        note = self._write_config(path)
        if note.startswith("  ·  Konfiguration:") and self._config_covers():
            self.dirty = False  # reine Reglerwerte stehen in der Konfiguration neben der SVG
        self.statusBar().showMessage(f"Gespeichert: {path}" + note + self.verify_export(path), 9000)

    def save_dxf(self):
        if not self.result or not self.ensure_fresh():
            return
        path, _ = self.ask_save("DXF exportieren", self._stem() + ".dxf", "DXF (*.dxf)")
        if not path:
            return
        width = float(self.params()["width_mm"])
        error = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data = engine.build_dxf(self.result, width, self.hidden, self.recolor, self.edits,
                                    self._layers(), self.a_order.isChecked())
            with engine.atomic(path, encoding="ascii", errors="replace") as fh:
                fh.write(data)
        except Exception as exc:  # auch ein Rechenfehler darf den Wartecursor nicht stehen lassen
            error = exc
        finally:
            QApplication.restoreOverrideCursor()
        if error is not None:
            QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{error}")
            return
        self.statusBar().showMessage(
            f"DXF gespeichert ({width:.0f} mm breit, Kurven als Linienzüge): {path}"
            + self._write_config(path) + self.verify_export(path), 9000)

    def export_layers(self):
        if not self.result or not self.ensure_fresh():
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
        if not folder or self.scratch_refused(os.path.join(folder, "x")):
            return
        base = os.path.basename(self._stem())
        checks = []  # (Datei, Soll-Ebenen) für die Exportprüfung
        all_layers = engine.laser_layers(self.result, float(self.params()["width_mm"]), self.hidden, self.recolor,
                                         self.edits, self._layers()) if self.a_verify.isChecked() else []
        try:
            for i, color in enumerate(colors, 1):
                target = os.path.join(folder, f"{base}_{i:02d}_{color.lstrip('#')}.svg")
                with engine.atomic(target, encoding="utf-8") as fh:
                    fh.write(engine.build_svg(self.result, self.hidden, self.recolor, only=color,
                                              edits=self.edits, layers=self._layers()))
                checks.append((target, [l for l in all_layers if l[1] == color and l[2] != "cut"]))
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
            return
        count = len(colors)
        if self.result.cut:
            try:
                target = os.path.join(folder, f"{base}_schnittkontur.svg")
                with engine.atomic(target, encoding="utf-8") as fh:
                    fh.write(engine.build_svg(self.result, only=engine.CUT_ONLY))
                checks.append((target, [l for l in all_layers if l[2] == "cut"]))
                count += 1
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, f"Export fehlgeschlagen.\n\n{exc}")
                return
        self.statusBar().showMessage(f"{count} Dateien gespeichert in {folder}"
                                     + self._write_config(os.path.join(folder, base + ".svg"))
                                     + self.verify_files(checks), 9000)

    def copy_svg(self):
        if self.result and self.ensure_fresh():
            QGuiApplication.clipboard().setText(self.current_svg())
            self.statusBar().showMessage("SVG in die Zwischenablage kopiert", 3000)

    def store_settings(self):
        path, _ = self.ask_save("Einstellungen speichern", "trace-einstellungen.json", "JSON (*.json)")
        if path:
            with engine.atomic(path, encoding="utf-8") as fh:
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
