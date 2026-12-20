"""Hauptfenster, Teil „Dateien“: Öffnen, ungespeicherte Änderungen, automatische Sicherung,
zuletzt geöffnet, SVG-Import und Projektdateien."""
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


class FilesMixin:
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
        if self.show_open_doc(path):  # schon offen: zu diesem Tab wechseln
            return
        if low.endswith(PROJECT_EXT):  # jedes Dokument öffnet sich in einem eigenen Tab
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

    def autosave(self):
        """Sichert den Stand regelmäßig, damit er nach einem Absturz wiederhergestellt werden kann."""
        target = self._autosave_path()
        if not target or not self.dirty or not self.path or not self.pref("autosave"):
            return
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            # erst daneben schreiben: Eine vorhandene Sicherung bleibt heil, wenn das Schreiben scheitert
            self._write_project(target + ".tmp", origin=self.project_path or self.path)
            os.replace(target + ".tmp", target)
        except Exception as exc:  # auch unerwartete Fehler dürfen die Arbeit nicht unterbrechen
            try:
                os.remove(target + ".tmp")
            except OSError:
                pass
            if not self.autosave_error:
                self.autosave_error = str(exc) or type(exc).__name__
                self.statusBar().showMessage(
                    f"Achtung: Die automatische Sicherung ist fehlgeschlagen ({self.autosave_error}). "
                    "Bitte das Projekt von Hand speichern (⇧⌘S).", 0)
                if not self.headless:
                    QMessageBox.warning(
                        self, APP_NAME, "Die automatische Sicherung konnte nicht geschrieben werden.\n\n"
                        f"{self.autosave_error}\n\nDie Arbeit ist im Moment nicht gegen einen Absturz "
                        "geschützt. Bitte das Projekt von Hand speichern (⇧⌘S).")
            return
        if self.autosave_error:
            self.autosave_error = ""
            self.statusBar().showMessage("Die automatische Sicherung funktioniert wieder.", 6000)

    def _drop_autosave(self):
        target = self._autosave_path()
        if target and os.path.exists(target):
            try:
                os.remove(target)
            except OSError:
                pass

    def _ask_recovery(self, name: str, when: str) -> str:
        """„restore“, „discard“ oder „later“."""
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("SVG Tracer wurde zuletzt nicht sauber beendet.")
        box.setInformativeText(f"Es gibt eine automatische Sicherung von: {name} ({when}).")
        restore = box.addButton("Wiederherstellen", QMessageBox.ButtonRole.AcceptRole)
        later = box.addButton("Später entscheiden", QMessageBox.ButtonRole.RejectRole)
        box.addButton("Verwerfen", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(restore)
        box.exec()
        return "restore" if box.clickedButton() is restore else "later" if box.clickedButton() is later else "discard"

    # --- zuletzt geöffnet
    def recent(self) -> list[str]:
        try:
            items = json.loads(self.settings.value("recent", "[]") or "[]")
        except (ValueError, TypeError):  # beschädigter Eintrag: lieber eine leere Liste als ein Absturz
            items = []
        if not isinstance(items, list):
            items = []
        return [p for p in items if isinstance(p, str) and os.path.isfile(p)]

    def thumb_path(self, path: str) -> str | None:
        if not self.data_dir:
            return None
        import hashlib
        return os.path.join(self.data_dir, "thumbs", hashlib.md5(path.encode("utf-8")).hexdigest() + ".png")

    def _remember(self, path: str):
        if not self.data_dir or not path or (self.untitled and not self.project_path):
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
    def _text_subs(self, text: str, x: float, y: float, family: str, size: float, bold: bool, italic: bool):
        """Schrift als Pfade: (Teilpfade, Vorschub). Fehlt die Schriftart, nimmt Qt eine ähnliche."""
        font = QFont(family) if family else QFont()
        font.setPixelSize(100)  # groß setzen und herunterskalieren: genauere Umrisse
        font.setBold(bold)
        font.setItalic(italic)
        path = QPainterPath()
        path.addText(0.0, 0.0, font, text)
        k = size / 100.0
        subs = vector.transform_subs(self._path_to_subs(path), k, x, y)
        return subs, QFontMetricsF(font).horizontalAdvance(text) * k

    def import_svg(self, path: str, project: dict | None = None, project_path: str | None = None,
                   text: str | None = None):
        try:
            if text is None:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            data = svgimport.load(text, text_path=self._text_subs)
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
        self._pending_tmp = [folder]
        self._open_image(target, project, project_path,
                         imported={"text": text, "result": result, "width_mm": data["width_mm"],
                                   "name": path})
        self.import_notes = dict(data.get("notes") or {})
        hints = svgimport.notes_text(self.import_notes)
        if hints and not project:
            self.statusBar().showMessage("SVG-Import mit Einschränkungen: " + "; ".join(hints), 15000)
            if not self.headless:
                QMessageBox.information(
                    self, APP_NAME, "Die SVG wurde geöffnet, aber nicht alles ließ sich unverändert übernehmen:\n\n"
                    + "\n".join("•  " + h for h in hints)
                    + "\n\nBitte das Ergebnis mit dem Original vergleichen, bevor es weiterverwendet wird.")

    def _open_image(self, path: str, project: dict | None = None, project_path: str | None = None,
                    imported: dict | None = None, _switch: bool = False, work: str | None = None):
        """Lädt ein Bild als aktives Dokument. `_switch`: ein schon offenes Dokument (Tab-Wechsel);
        `work` ist dann dessen Arbeitskopie.

        Das Dokument arbeitet ab hier nur noch mit einer eigenen Kopie des Bildes (`work_path`):
        Anzeige, Trace und Projektdatei verwenden damit dasselbe Bild, auch wenn die Quelldatei
        später verändert, ersetzt, verschoben oder gelöscht wird."""
        reuse = bool(work) and os.path.isfile(work)
        try:
            with open(work if reuse else path, "rb") as fh:
                data = fh.read()
            im = engine.load_image_bytes(data)
        except Exception as exc:
            engine.release(self._pending_tmp)
            QMessageBox.warning(self, APP_NAME, f"Das Bild konnte nicht geladen werden.\n\n{exc}")
            return
        if not _switch:
            self._begin_doc()
            engine.release(self._tmpdirs)  # leerer Tab, in den das Dokument einzieht: nichts liegen lassen
            self._tmpdirs, self._pending_tmp = self._pending_tmp, []
        if reuse:
            self.work_path = work
        elif engine.is_scratch(path):
            self.work_path = path  # liegt schon in einem eigenen Zwischenordner (Projekt, SVG, neues Dokument)
        else:
            try:
                folder = tempfile.TemporaryDirectory(prefix="svgtracer-")
                self.work_path = os.path.join(folder.name, os.path.basename(path))
                with open(self.work_path, "wb") as fh:
                    fh.write(data)
                self._tmpdirs.append(folder)
            except OSError:
                self.work_path = path  # kein Platz für die Kopie: wie früher direkt mit der Datei arbeiten
        self.path = path
        self.load_stamp += 1  # für den Trace-Prozess: ab hier ist es ein anderes Bild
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
        self.versions = [v for v in (project or {}).get("versions", []) if isinstance(v, dict) and "state" in v]
        self.untitled = None if project_path else (project or {}).get("untitled") or None
        self.source_name = (project or {}).get("source_name") or os.path.basename(path)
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
                          "added": [tuple(str(v) for v in t) for t in e.get("added", [])]}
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
        if not _switch:
            self._remember(shown)
        self._sync_tabs()
        config = engine.config_path(path)
        if not project and not imported and self.a_autoconfig.isChecked() and os.path.isfile(config):
            # zum Bild gehörende Export-Konfiguration: gleich wieder anwenden (löst den Trace aus)
            if self.load_config(config):
                self.statusBar().showMessage(
                    f"Zugehörige Konfiguration geladen: {os.path.basename(config)}  ·  "
                    "⌘Z stellt die vorigen Einstellungen wieder her", 9000)
                return
        self.start_trace()

    def _reset_empty(self):
        """Leert das Fenster: kein Bild, keine Einstellungen eines Dokuments."""
        self.debounce.stop()
        self.job += 1                      # ein noch laufender Trace wird verworfen
        self.bypass = None
        self.path = self.project_path = self.source = self.result = self.imported = None
        self.work_path = None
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
        self.stale = False
        self._load_nodes(None)
        self._bboxes, self._qpaths, self._geo_sig = {}, {}, None
        self.canvas.guides = []
        self.canvas.measure = None
        self.canvas.set_markers([])
        self._sync_regions()
        self.canvas.set_busy(False)
        self.canvas.set_original(None)
        self.history, self.hist_pos, self._hist_key, self.dirty = [], -1, None, False
        self.versions, self.untitled = [], None
        engine.release(self._tmpdirs)
        self.setWindowTitle(APP_NAME)
        self.setWindowFilePath("")
        self.stats_label.setText("")
        self._update_buttons()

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
        path, _ = self.ask_save("Projekt speichern", suggestion,
                                              f"SVG-Tracer-Projekt (*{PROJECT_EXT})")
        if not path:
            return False
        if not path.lower().endswith(PROJECT_EXT):
            path += PROJECT_EXT
        owner = self._open_doc_index(path)
        if owner is not None and owner != self.doc_index:
            QMessageBox.warning(self, APP_NAME, "Dieses Projekt ist in einem anderen Tab geöffnet. "
                                "Bitte einen anderen Dateinamen wählen oder den anderen Tab zuerst schließen.")
            return False
        try:
            self._write_project(path)
        except (OSError, ValueError, TypeError) as exc:
            # auch: der Stand bestünde die eigene Prüfung nicht – die vorhandene Datei bleibt unberührt
            QMessageBox.warning(self, APP_NAME, f"Das Projekt konnte nicht gespeichert werden.\n\n{exc}")
            return False
        self.project_path = path
        self.untitled = None
        self.dirty = False
        self._drop_autosave()
        self._remember(path)
        self._sync_tabs()
        self.setWindowTitle(f"{os.path.basename(path)} – {APP_NAME}")
        self.setWindowFilePath(path)
        self.statusBar().showMessage(f"Projekt gespeichert: {path}", 5000)
        return True

    def _project_dict(self) -> dict:
        """Der Stand des Dokuments, wie er in der Projektdatei steht (ohne das Bild selbst)."""
        e = self.edits
        image_name = "image" + os.path.splitext(self.path)[1].lower()
        data = {
            "version": 2, "image": image_name, "source_name": self.source_name or os.path.basename(self.path),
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
            "versions": self.versions,
        }
        if self.untitled:
            data["untitled"] = self.untitled
        if self.imported:
            data["import"] = "import.svg"
            data["import_name"] = os.path.basename(self.imported["name"])
        return data

    def _write_project(self, path: str, origin: str | None = None):
        data = self._project_dict()
        image_name = data["image"]
        if origin is not None:
            data["origin"] = origin
        else:
            data.pop("untitled", None)  # nur die automatische Sicherung braucht den vorläufigen Namen
        # Nie etwas schreiben, das sich danach nicht mehr öffnen ließe: dieselbe Prüfung wie beim Laden.
        text = json.dumps(data, indent=1)
        engine.check_project(json.loads(text))
        if self.source is not None:
            engine.check_project_image(data, self.source)
        with open(self.work_path or self.path, "rb") as fh:  # die Arbeitskopie, nicht die Datei von jetzt
            image = fh.read()
        tmp = path + ".tmp"
        with zipfile.ZipFile(tmp, "w") as z:
            z.writestr("project.json", text, zipfile.ZIP_DEFLATED)
            z.writestr(image_name, image, zipfile.ZIP_STORED)
            if self.imported:
                z.writestr("import.svg", self.imported["text"], zipfile.ZIP_DEFLATED)
        os.replace(tmp, path)

    def load_project(self, path: str, recovered: str | None = None) -> bool:
        """Öffnet ein Projekt. `recovered` ist bei einer automatischen Sicherung der
        ursprüngliche Speicherort (leer, wenn es noch keinen gab). Liefert, ob es geöffnet wurde;
        bei einem Fehlschlag bleibt das aktive Dokument unverändert."""
        try:
            with zipfile.ZipFile(path) as z:
                data = engine.check_project(json.loads(z.read("project.json")))
                name = os.path.basename(data["image"])
                raw = z.read(name)
                picture = engine.load_image_bytes(raw)  # das Bild muss sich öffnen lassen, bevor etwas geschieht
                picture.load()
                engine.check_project_image(data, picture)
                del picture
                svg_text = z.read("import.svg").decode("utf-8") if data.get("import") else None
                if svg_text is not None:
                    svgimport.load(svg_text)
                folder = tempfile.TemporaryDirectory(prefix="svgtracer-")
                try:
                    target = os.path.join(folder.name, name)
                    with open(target, "wb") as fh:
                        fh.write(raw)
                except OSError:
                    folder.cleanup()
                    raise
        except Exception as exc:  # jede Art von beschädigter Datei: melden, nichts verändern
            text = str(exc) if isinstance(exc, (OSError, ValueError, zipfile.BadZipFile)) else \
                f"{type(exc).__name__}: {exc}"
            if isinstance(exc, KeyError):
                text = f"In der Datei fehlt {exc}."
            QMessageBox.warning(self, APP_NAME, f"Das Projekt konnte nicht geladen werden.\n\n{text}")
            return False
        stamp = self.load_stamp
        shown = path
        if recovered is not None:
            shown = recovered if recovered.lower().endswith(PROJECT_EXT) and os.path.isfile(recovered) else None
        else:
            self.settings.setValue("last_dir", os.path.dirname(path))
        if svg_text is not None:
            self.import_svg(data.get("import_name") or "import.svg", data, shown, text=svg_text)
        else:
            self._pending_tmp = [folder]
            self._open_image(target, data, shown)
        if self.load_stamp == stamp:
            folder.cleanup()
            return False  # nichts geöffnet: Titel und Speicherstatus des aktiven Dokuments bleiben
        if svg_text is not None:
            folder.cleanup()  # die SVG bekommt ihr eigenes Vorschaubild; dieses wird nicht gebraucht
        if recovered is not None:
            self.dirty = True
            self.setWindowTitle(f"{os.path.basename(recovered) or 'Wiederhergestellt'} (wiederhergestellt) – {APP_NAME}")
        self._sync_tabs()
        return True
