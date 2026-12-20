"""Dialoge: Stapelverarbeitung, KI-Bildbearbeitung und Einstellungen."""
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

import gui_obj

from gui_widgets import *  # noqa: F401,F403 – alles aus den vorigen Modulen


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
        self.verified = 0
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
                with engine.atomic(path, encoding="utf-8") as fh:
                    fh.write(engine.build_svg(result, win.hidden, win.recolor))
                self.written.append(path)
                self._verify(path, result)
            if fmt in ("dxf", "both"):
                path = self._target(source, ".dxf")
                with engine.atomic(path, encoding="ascii", errors="replace") as fh:
                    fh.write(engine.build_dxf(result, float(self.params["width_mm"]), win.hidden, win.recolor))
                self.written.append(path)
                self._verify(path, result)
        except OSError as exc:
            self.errors.append(f"{os.path.basename(source)}: {exc}")
        self.index += 1
        self._next()

    def _verify(self, path: str, result):
        """Exportprüfung für eine Datei des Stapels; Abweichungen landen in der Fehlerliste."""
        win = self.win
        if not win.a_verify.isChecked():
            return
        width = float(self.params["width_mm"])
        try:
            want = verify.expected(engine.laser_layers(result, width, win.hidden, win.recolor))
            res = verify.check(path, want, unit_mm=width / result.trace_size[0])
        except Exception as exc:  # die Prüfung darf den Stapel nie anhalten
            res = {"ok": False, "problems": [f"Prüfung nicht möglich: {exc}"]}
        if res["ok"]:
            self.verified += 1
        else:
            self.errors.append(f"{os.path.basename(path)} – Exportprüfung: " + "; ".join(res["problems"][:3]))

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
        if self.win.a_verify.isChecked() and self.written:
            text += (f" Alle wieder eingelesen und geprüft ✓" if self.verified == len(self.written)
                     else f" Exportprüfung: {self.verified} von {len(self.written)} in Ordnung.")
        self.summary = text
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
            with engine.atomic(os.path.splitext(target)[0] + ".prompt.txt", encoding="utf-8") as fh:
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
        self.appearance = combo(gui_obj.APPEARANCES, win.settings.value("appearance", "system"))
        g.addRow("Erscheinungsbild", self.appearance)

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
        self.appearance.setCurrentIndex(0)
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
                           ("appearance", self.appearance.currentData()),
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
    "select": "Fläche anklicken (⇧ für mehrere), ziehen zum Verschieben, ⌫ löscht. Ecken und Kanten skalieren "
              "(⇧ hält das Seitenverhältnis), der runde Anfasser dreht (⇧ in 15°-Schritten). Bei einem neuen "
              "Trace werden die Änderungen übernommen, soweit sich die Flächen wiederfinden lassen.",
    "crop": "Rechteck aufziehen, mit Enter oder Doppelklick zuschneiden.",
    "node": "Fläche anklicken, dann Knoten oder Anfasser ziehen. Doppelklick auf die Kontur fügt einen "
            "Knoten ein, ⌫ löscht den ausgewählten.",
    "measure": "Strecke aufziehen: zeigt Länge und Winkel. Die Millimeter ergeben sich aus der Motivbreite.",
    "draw": "Form aufziehen; sie wird zu einer eigenen Fläche bzw. Linie. ⇧ hält Quadrat, Kreis oder 45°-Schritte. "
            "Stift: Klick setzt eine Ecke, Ziehen eine Kurve, Enter beendet, ein Klick auf den Anfang schließt die Form.",
    "knife": "Linie quer über eine Fläche oder Linie ziehen: Sie wird dort getrennt. Mit Auswahl nur die "
             "ausgewählten Flächen, sonst alles unter der Linie. ⇧ hält 45°-Schritte.",
    "persp": "Die vier Ecken auf die Ecken des fotografierten Blatts oder Motivs ziehen, dann mit Enter entzerren. "
             "Das Viereck wird zu einem Rechteck gestreckt; ⌘Z nimmt es zurück.",
    "region": "Rechteck aufziehen: Der Bereich behält die jetzigen Einstellungen, danach gelten die Regler "
              "für den Rest des Bildes. Vorhandene Bereiche: anklicken wählt aus, ziehen verschiebt, an den "
              "Griffen ändert sich die Größe, ⌫ löscht. ⇧ + Ziehen legt einen Bereich in einem anderen an.",
}
