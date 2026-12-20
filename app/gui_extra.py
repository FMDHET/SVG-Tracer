"""Dialoge, die das Hauptfenster ergänzen: Ebenen, Materialprofile, Laufzeit,
Mehrfachanordnung, zuletzt geöffnete Dateien und Tastenkürzel."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QHeaderView, QInputDialog, QKeySequenceEdit, QLabel, QLineEdit,
                               QListView, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                               QSpinBox, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)

import engine
import laser
import vector

# Werte eines Materialprofils. Die Vorgaben sind neutrale Platzhalter – die richtigen Werte
# hängen von Laser und Werkstoff ab und müssen selbst ermittelt werden.
PROFILE_DEFAULTS = {"material": "", "thickness": 3.0, "kerf": 0.0, "cut_speed": 10.0, "cut_power": 80.0,
                    "passes": 1, "engrave_speed": 150.0, "engrave_power": 30.0, "interval": 0.1,
                    "travel_speed": 200.0}
PROFILE_FIELDS = [("thickness", "Materialstärke", " mm", 0.0, 100.0, 1),
                  ("kerf", "Schnittbreite (Kerf)", " mm", 0.0, 2.0, 2),
                  ("cut_speed", "Schneiden: Geschwindigkeit", " mm/s", 0.1, 2000.0, 1),
                  ("cut_power", "Schneiden: Leistung", " %", 0.0, 100.0, 0),
                  ("passes", "Schneiden: Durchgänge", "", 1, 50, 0),
                  ("engrave_speed", "Gravieren: Geschwindigkeit", " mm/s", 0.1, 5000.0, 1),
                  ("engrave_power", "Gravieren: Leistung", " %", 0.0, 100.0, 0),
                  ("interval", "Gravieren: Zeilenabstand", " mm", 0.01, 2.0, 2),
                  ("travel_speed", "Leerfahrt: Geschwindigkeit", " mm/s", 1.0, 5000.0, 0)]


def _spin(lo, hi, decimals, suffix, value):
    if decimals == 0 and isinstance(lo, int):
        w = QSpinBox()
        w.setRange(int(lo), int(hi))
        w.setValue(int(value))
    else:
        w = QDoubleSpinBox()
        w.setDecimals(decimals)
        w.setRange(float(lo), float(hi))
        w.setValue(float(value))
    w.setSuffix(suffix)
    return w


def swatch(color: str, size: int = 16) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(QColor(color))
    return QIcon(pm)


# ------------------------------------------------------------------ Ebenen

class LayersDialog(QDialog):
    """Ebenen = Farben des Ergebnisses. Oben in der Liste liegt oben im Bild."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Ebenen")
        self.resize(460, 480)
        lay = QVBoxLayout(self)
        hint = QLabel("Häkchen: sichtbar. Schloss: gesperrt – die Flächen lassen sich nicht anklicken oder "
                      "verändern. Die Reihenfolge bestimmt, was oben liegt; sie gilt auch für SVG, DXF und "
                      "LightBurn. Gruppen werden gemeinsam geschaltet und in der SVG zusammengefasst.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Sichtbar", "Gesperrt", "Ebene", "Gruppe", "Pfade"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tree.itemChanged.connect(self._changed)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for text, slot in (("Nach oben", lambda: self.move(-1)), ("Nach unten", lambda: self.move(1)),
                           ("Gruppieren …", self.group), ("Gruppe auflösen", self.ungroup)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, s=slot: s())
            row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        for text, slot in (("Dunkel nach oben", lambda: self.sort(True)), ("Hell nach oben", lambda: self.sort(False)),
                           ("Reihenfolge des Traces", self.reset)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, s=slot: s())
            row.addWidget(b)
        lay.addLayout(row)

    def colors(self) -> list[str]:
        return [self.tree.topLevelItem(n).data(2, Qt.ItemDataRole.UserRole)
                for n in range(self.tree.topLevelItemCount())]

    def fill(self, select: list[str] | None = None):
        win = self.win
        keep = select if select is not None else [i.data(2, Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()]
        counts = {c: n for c, n, _ in engine.final_palette(win.result, win.recolor, win.edits)} if win.result else {}
        self.tree.blockSignals(True)
        self.tree.clear()
        for color in reversed(win.layer_colors()):  # oberste Ebene zuerst
            item = QTreeWidgetItem(["", "", color, win.groups.get(color, ""), str(counts.get(color, 0))])
            item.setData(2, Qt.ItemDataRole.UserRole, color)
            item.setIcon(2, swatch(color))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked if color in win.hidden else Qt.CheckState.Checked)
            item.setCheckState(1, Qt.CheckState.Checked if color in win.locked else Qt.CheckState.Unchecked)
            self.tree.addTopLevelItem(item)
            if color in keep:
                item.setSelected(True)
        self.tree.blockSignals(False)

    def _changed(self, item: QTreeWidgetItem, column: int):
        win = self.win
        color = item.data(2, Qt.ItemDataRole.UserRole)
        group = win.groups.get(color)
        members = [c for c, g in win.groups.items() if g == group] if group else [color]
        if column == 0:
            on = item.checkState(0) == Qt.CheckState.Checked
            for c in members:
                win.hidden.discard(c) if on else win.hidden.add(c)
        elif column == 1:
            on = item.checkState(1) == Qt.CheckState.Checked
            for c in members:
                win.locked.add(c) if on else win.locked.discard(c)
            win.selection.clear()
        else:
            return
        win.layers_changed()
        self.fill()

    def _apply_order(self, top_first: list[str], select: list[str]):
        self.win.layer_order = list(reversed(top_first))
        self.win.layers_changed()
        self.fill(select)

    def move(self, step: int):
        order = self.colors()
        chosen = [i.data(2, Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()]
        if not chosen:
            return
        rows = sorted((order.index(c) for c in chosen), reverse=step > 0)
        for r in rows:
            t = r + step
            if 0 <= t < len(order) and order[t] not in chosen:
                order[r], order[t] = order[t], order[r]
        self._apply_order(order, chosen)

    def sort(self, dark_on_top: bool):
        order = sorted(self.colors(), key=engine.luminance, reverse=not dark_on_top)
        self._apply_order(order, [])

    def reset(self):
        self.win.layer_order = []
        self.win.layers_changed()
        self.fill([])

    def group(self):
        chosen = [i.data(2, Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()]
        if len(chosen) < 2:
            QMessageBox.information(self, "Ebenen", "Zum Gruppieren mindestens zwei Ebenen markieren (⌘ + Klick).")
            return
        name, ok = QInputDialog.getText(self, "Ebenen gruppieren", "Name der Gruppe:", text="Gruppe")
        name = name.strip()
        if not ok or not name:
            return
        order = self.colors()
        first = min(order.index(c) for c in chosen)
        rest = [c for c in order if c not in chosen]
        block = [c for c in order if c in chosen]
        order = rest[:first] + block + rest[first:]  # Gruppenmitglieder liegen beieinander
        for c in chosen:
            self.win.groups[c] = name
        self._apply_order(order, chosen)

    def ungroup(self):
        chosen = [i.data(2, Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()]
        names = {self.win.groups.get(c) for c in chosen} - {None}
        if not names:
            return
        self.win.groups = {c: g for c, g in self.win.groups.items() if g not in names}
        self.win.layers_changed()
        self.fill(chosen)


# ------------------------------------------------------------------ Materialprofile

class ProfilesDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Materialprofile")
        self.resize(640, 420)
        self.profiles = {k: dict(v) for k, v in win.profiles.items()}
        lay = QVBoxLayout(self)
        hint = QLabel("Eigene Werte je Material und Stärke. Das aktive Profil setzt die Schnittbreite und "
                      "liefert die Werte für die Laufzeit-Abschätzung und den LightBurn-Export. Die Vorgaben "
                      "sind Platzhalter – die passenden Werte hängen von deinem Laser ab.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        body = QHBoxLayout()
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, slot in (("Neu …", self.add), ("Löschen", self.remove)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, s=slot: s())
            row.addWidget(b)
        left.addLayout(row)
        body.addLayout(left, 1)
        form = QFormLayout()
        self.material = QLineEdit()
        self.material.setPlaceholderText("z. B. Pappel-Sperrholz")
        form.addRow("Material", self.material)
        self.fields = {}
        for key, label, suffix, lo, hi, dec in PROFILE_FIELDS:
            w = _spin(lo, hi, dec, suffix, PROFILE_DEFAULTS[key])
            self.fields[key] = w
            form.addRow(label, w)
        body.addLayout(form, 2)
        lay.addLayout(body, 1)
        self.active = QLabel("")
        lay.addWidget(self.active)
        box = QDialogButtonBox()
        use = box.addButton("Sichern und als aktives Profil verwenden", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Sichern", QDialogButtonBox.ButtonRole.ApplyRole).clicked.connect(lambda: self.store(False))
        box.addButton("Schließen", QDialogButtonBox.ButtonRole.RejectRole)
        use.clicked.connect(lambda: self.store(True))
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self._current = None
        self._fill(win.profile)

    def _fill(self, select: str = ""):
        self.list.blockSignals(True)
        self.list.clear()
        self.list.addItems(sorted(self.profiles))
        self.list.blockSignals(False)
        names = sorted(self.profiles)
        self._current = None
        self.list.setCurrentRow(names.index(select) if select in names else (0 if names else -1))
        if not names:
            self._show(-1)
        self.active.setText(f"Aktives Profil: {self.win.profile}" if self.win.profile else "Kein Profil aktiv.")

    def _read(self):
        if self._current in self.profiles:
            values = {key: w.value() for key, w in self.fields.items()}
            values["material"] = self.material.text().strip()
            self.profiles[self._current] = values

    def _show(self, row: int):
        self._read()
        item = self.list.item(row) if row >= 0 else None
        self._current = item.text() if item else None
        values = {**PROFILE_DEFAULTS, **self.profiles.get(self._current, {})}
        self.material.setText(values["material"])
        for key, w in self.fields.items():
            w.setValue(values[key])
            w.setEnabled(item is not None)
        self.material.setEnabled(item is not None)

    def add(self):
        name, ok = QInputDialog.getText(self, "Neues Materialprofil", "Name (z. B. „Pappel 3 mm“):")
        name = name.strip()
        if not ok or not name:
            return
        self._read()
        self.profiles.setdefault(name, dict(PROFILE_DEFAULTS))
        self._fill(name)

    def remove(self):
        if self._current in self.profiles:
            del self.profiles[self._current]
            self._current = None
            self._fill()

    def store(self, activate: bool):
        self._read()
        win = self.win
        win.profiles = {k: dict(v) for k, v in self.profiles.items()}
        win.settings.setValue("profiles", json.dumps(win.profiles))
        if win.profile not in win.profiles:
            win.profile = ""
            win.settings.setValue("profile", "")
        if activate:
            if self._current:
                win.apply_profile(self._current)
            self.accept()
        else:
            self.active.setText(f"Aktives Profil: {win.profile}" if win.profile else "Kein Profil aktiv.")


# ------------------------------------------------------------------ Laufzeit

class TimeDialog(QDialog):
    """Schätzt Schneid- und Gravurzeit aus Pfadlänge, Fläche, Geschwindigkeit und Durchgängen."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Laufzeit abschätzen")
        self.resize(520, 520)
        p = win.active_profile()
        lay = QVBoxLayout(self)
        note = QLabel((f"Werte aus dem Materialprofil „{win.profile}“. " if win.profile else
                       "Kein Materialprofil aktiv – es gelten Platzhalterwerte. ")
                      + "Maße ergeben sich aus der Motivbreite.")
        note.setWordWrap(True)
        lay.addWidget(note)
        form = QFormLayout()
        self.cut_speed = _spin(0.1, 2000.0, 1, " mm/s", p["cut_speed"])
        self.passes = _spin(1, 50, 0, "", p["passes"])
        self.engrave_speed = _spin(0.1, 5000.0, 1, " mm/s", p["engrave_speed"])
        self.interval = _spin(0.01, 2.0, 2, " mm", p["interval"])
        self.travel_speed = _spin(1.0, 5000.0, 0, " mm/s", p["travel_speed"])
        self.fill = QCheckBox("Flächen zeilenweise gravieren (füllen)")
        self.fill.setChecked(True)
        self.fill.setToolTip("Aus: Die Umrisse der Flächen werden nur abgefahren.")
        self.optimize = QCheckBox("Schnittreihenfolge optimieren")
        self.optimize.setChecked(win.a_order.isChecked())
        form.addRow("Schneiden: Geschwindigkeit", self.cut_speed)
        form.addRow("Schneiden: Durchgänge", self.passes)
        form.addRow("Gravieren: Geschwindigkeit", self.engrave_speed)
        form.addRow("Gravieren: Zeilenabstand", self.interval)
        form.addRow("Leerfahrt: Geschwindigkeit", self.travel_speed)
        form.addRow(self.fill)
        form.addRow(self.optimize)
        lay.addLayout(form)
        self.out = QLabel("")
        self.out.setWordWrap(True)
        self.out.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.out, 1)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self._cache: dict = {}
        for w in (self.cut_speed, self.passes, self.engrave_speed, self.interval, self.travel_speed):
            w.valueChanged.connect(self.compute)
        self.fill.toggled.connect(self.compute)
        self.optimize.toggled.connect(self.compute)
        self.compute()

    def measure(self, optimize: bool) -> dict:
        if optimize in self._cache:
            return self._cache[optimize]
        win = self.win
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            layers = win.laser_lines(optimize)
            cut = [ln for _, _, kind, lines in layers if kind in ("cut", "line") for ln in lines]
            outline = [ln for _, _, kind, lines in layers if kind == "fill" for ln in lines]
            width = float(win.params()["width_mm"])
            res = max(1.0, min(10.0, 2000 / max(1.0, width)))
            mask = win._motif_mask(res)
            area = (mask.histogram()[255] / (res * res)) if outline else 0.0
            data = {"cut_mm": laser.cut_length(cut), "cut_travel": laser.travel(cut), "cut_n": len(cut),
                    "outline_mm": laser.cut_length(outline), "outline_travel": laser.travel(outline),
                    "outline_n": len(outline), "area": area, "width": width}
        finally:
            QApplication.restoreOverrideCursor()
        self._cache[optimize] = data
        return data

    def compute(self):
        m = self.measure(self.optimize.isChecked())
        fill = self.fill.isChecked()
        vector_mm = m["cut_mm"]
        travel_mm = m["cut_travel"]
        est = laser.estimate(vector_mm, travel_mm, self.cut_speed.value(), self.travel_speed.value(),
                             self.passes.value(), m["area"] if fill else 0.0, self.interval.value(),
                             self.engrave_speed.value(), m["width"])
        extra = 0.0
        if not fill and m["outline_mm"]:  # Umrisse abfahren statt füllen
            extra = m["outline_mm"] / max(0.1, self.engrave_speed.value()) \
                + m["outline_travel"] / max(0.1, self.travel_speed.value())
        num = lambda v, d=0: f"{v:,.{d}f}".replace(",", " ").replace(".", ",")
        rows = [f"<b>Gesamt: etwa {laser.fmt_time(est['total'] + extra)}</b>", ""]
        rows.append(f"Schneiden und Linien: {num(vector_mm)} mm in {m['cut_n']} Pfaden × {self.passes.value()} "
                    f"Durchgänge → {laser.fmt_time(est['cut'])}")
        rows.append(f"Leerfahrten dabei: {num(travel_mm)} mm → {laser.fmt_time(est['travel'])}")
        if fill:
            rows.append(f"Gravur: {num(m['area'])} mm² Fläche, {num(est['rows'])} Zeilen → {laser.fmt_time(est['engrave'])}")
        elif m["outline_mm"]:
            rows.append(f"Umrisse der Flächen: {num(m['outline_mm'])} mm in {m['outline_n']} Pfaden → {laser.fmt_time(extra)}")
        rows += ["", "Grobe Schätzung: Beschleunigen, Abbremsen und Überfahrwege des Lasers sind nur "
                     "pauschal berücksichtigt. Die echte Zeit liegt meist etwas höher."]
        self.out.setText("<br>".join(rows))


# ------------------------------------------------------------------ Mehrfachanordnung

class NestDialog(QDialog):
    """Verteilt Kopien des Motivs auf einer Materialplatte – im Raster oder nach der Form."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Mehrfachanordnung")
        s = win.settings
        val = lambda key, default: float(s.value("nest_" + key, default) or default)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.sheet_w = _spin(10.0, 5000.0, 0, " mm", val("w", 400))
        self.sheet_h = _spin(10.0, 5000.0, 0, " mm", val("h", 300))
        self.margin = _spin(0.0, 200.0, 1, " mm", val("margin", 5))
        self.gap = _spin(0.0, 200.0, 1, " mm", val("gap", 3))
        self.count = _spin(0, 9999, 0, "", int(val("count", 0)))
        self.count.setSpecialValueText("Platte füllen")
        self.rotate = QCheckBox("Um 90° drehen, wenn dadurch mehr passen")
        self.rotate.setChecked(str(s.value("nest_rotate", "true")).lower() != "false")
        form.addRow("Plattenbreite", self.sheet_w)
        form.addRow("Plattenhöhe", self.sheet_h)
        form.addRow("Rand", self.margin)
        form.addRow("Abstand zwischen Motiven", self.gap)
        form.addRow("Anzahl", self.count)
        form.addRow(self.rotate)
        self.shape = QCheckBox("Nach der Form anordnen (Kopien greifen ineinander)")
        self.shape.setChecked(str(s.value("nest_shape", "true")).lower() != "false")
        self.shape.setToolTip("Legt jede Kopie so dicht wie möglich an die schon gelegten – auch um 180° "
                              "gedreht in deren Lücken. Ohne Haken wird im Raster nach dem umschließenden "
                              "Rechteck angeordnet.")
        form.addRow(self.shape)
        lay.addLayout(form)
        self._cache: dict = {}
        self._outline = None
        self.shape_area = 0.0
        self.grid_wins = False
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        box = QDialogButtonBox()
        self.export_button = box.addButton("Exportieren …", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Schließen", QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.export)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        for w in (self.sheet_w, self.sheet_h, self.margin, self.gap, self.count):
            w.valueChanged.connect(self.update_info)
        self.rotate.toggled.connect(self.update_info)
        self.shape.toggled.connect(self.update_info)
        self.update_info()

    def item_size(self) -> tuple[float, float, float, float]:
        """(Breite, Höhe in mm, mm je Trace-Einheit, Rand in Trace-Einheiten)."""
        r = self.win.result
        tw, th = r.trace_size
        s = float(self.win.params()["width_mm"]) / tw
        m = r.cut_margin * tw / r.out_size[0]
        return (tw + 2 * m) * s, (th + 2 * m) * s, s, m

    def outline(self) -> list:
        """Was ein Motiv an Fläche belegt: die Schnittkontur, sonst alle Pfade (in mm)."""
        if self._outline is None:
            layers = self.win.laser_lines(optimize=False)
            cut = [l for l in layers if l[2] == "cut"]
            self._outline = [line for l in (cut or layers) for line in l[3]]
        return self._outline

    def places(self, count: int | None = None) -> list:
        w, h, _, _ = self.item_size()
        count = int(self.count.value()) if count is None else count
        args = (self.sheet_w.value(), self.sheet_h.value(), self.gap.value(), self.margin.value(),
                self.rotate.isChecked())
        if not self.shape.isChecked():
            return laser.nest(w, h, args[0], args[1], args[2], args[3], count, args[4])
        if args not in self._cache:  # das Füllen der Platte dauert einen Moment – nur einmal je Einstellung
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self._cache = {args: laser.nest_shapes(self.outline(), w, h, args[0], args[1], args[2], args[3],
                                                       0, args[4])}
            finally:
                QApplication.restoreOverrideCursor()
        full, self.shape_area = self._cache[args]
        grid = laser.nest(w, h, args[0], args[1], args[2], args[3], 0, args[4])
        self.grid_wins = len(grid) > len(full)  # kompakte Formen (Rechtecke) liegen im Raster dichter
        if self.grid_wins:
            full = grid
        return full[:count] if count else full

    def update_info(self):
        w, h, _, _ = self.item_size()
        places = self.places()
        fits = len(self.places(0))
        by_shape = self.shape.isChecked()
        each = self.shape_area if by_shape and not self.grid_wins else w * h
        used = len(places) * each / max(1.0, self.sheet_w.value() * self.sheet_h.value()) * 100
        turned = sum(1 for p in places if p[2])
        grid = len(laser.nest(w, h, self.sheet_w.value(), self.sheet_h.value(), self.gap.value(),
                              self.margin.value(), 0, self.rotate.isChecked()))
        text = (f"Motiv: {w:.1f} × {h:.1f} mm (mit Schnittrand). Auf die Platte passen {fits} Stück; "
                f"angeordnet werden {len(places)}" + (f", davon {turned} gedreht" if turned else "")
                + f". Ausnutzung der Platte: {used:.0f} %.").replace(".", ",")
        text = text.replace(", Auf", ". Auf").replace(", Ausnutzung", ". Ausnutzung").rstrip(",") + "."
        want = int(self.count.value())
        if want and want > fits:
            text += f" Gewünscht sind {want} – {want - fits} passen nicht mehr auf diese Platte."
        if by_shape:
            text += (" Bei diesem Motiv liegt das Raster dichter als die Anordnung nach der Form – es wird verwendet."
                     if self.grid_wins else
                     f" Nach der Form angeordnet; im Raster wären es {grid} Stück." if fits != grid
                     else " Nach der Form angeordnet – bei diesem Motiv bringt das gegenüber dem Raster nichts.")

        else:
            text += " Angeordnet wird nach dem umschließenden Rechteck, nicht nach der Form."
        self.info.setText(text)
        self.export_button.setEnabled(bool(places))

    def export(self):
        win = self.win
        s = win.settings
        for key, w in (("w", self.sheet_w), ("h", self.sheet_h), ("margin", self.margin), ("gap", self.gap),
                       ("count", self.count)):
            s.setValue("nest_" + key, w.value())
        s.setValue("nest_rotate", self.rotate.isChecked())
        s.setValue("nest_shape", self.shape.isChecked())
        path, chosen = win.ask_save(
            "Anordnung exportieren", win._stem() + "_platte.svg",
            "SVG (*.svg);;DXF (*.dxf);;LightBurn-Projekt (*.lbrn2)")
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".svg", ".dxf", ".lbrn2"):
            ext = ".dxf" if "DXF" in chosen else ".lbrn2" if "LightBurn" in chosen else ".svg"
            path += ext
        try:
            data = self.build(ext)
            with engine.atomic(path, encoding="utf-8" if ext != ".dxf" else "ascii", errors="replace") as fh:
                fh.write(data)
        except OSError as exc:
            QMessageBox.warning(self, "Mehrfachanordnung", f"Export fehlgeschlagen.\n\n{exc}")
            return
        self.accept()
        win.statusBar().showMessage(f"{len(self.places())} Motive auf der Platte gespeichert: {path}", 8000)

    def build(self, ext: str) -> str:
        win = self.win
        places = self.places()
        w, h, s, m = self.item_size()
        sw, sh = self.sheet_w.value(), self.sheet_h.value()
        if ext == ".svg":
            svg = win.current_svg()
            inner = svg[svg.index(">", svg.index("<svg")) + 1:svg.rindex("</svg>")]
            inner = inner.replace('id="motiv"', 'class="motiv"').replace('id="schnittkontur"', 'class="schnittkontur"')
            out = ['<?xml version="1.0" encoding="UTF-8"?>\n',
                   f'<svg version="1.1" xmlns="http://www.w3.org/2000/svg" width="{sw:g}mm" height="{sh:g}mm" '
                   f'viewBox="0 0 {sw:g} {sh:g}">\n']
            for n, (x, y, rot) in enumerate(places, 1):
                t = laser.place_transform(x, y, rot, w, h)
                out.append(f'<g id="motiv-{n}" transform="{t} scale({s:.6g}) translate({m:.3f},{m:.3f})">\n')
                out.append(inner)
                out.append("</g>\n")
            out.append("</svg>\n")
            return "".join(out)
        layers = win.laser_lines()
        merged = []
        for name, color, kind, lines in layers:
            placed = []
            for x, y, rot in places:
                for pts, closed in lines:
                    placed.append(([laser.place_point(x, y, rot, w, h, px, py) for px, py in pts], closed))
            merged.append((name, color, kind, placed))
        if ext == ".lbrn2":
            return laser.lightburn(merged, win.laser_settings())
        out = []
        for name, color, kind, lines in merged:
            out.append((name, 1 if kind == "cut" else vector.aci_for(color),
                        [([(px, sh - py) for px, py in pts], closed) for pts, closed in lines]))
        return vector.dxf(out)


# ------------------------------------------------------------------ Zuletzt geöffnet

class RecentDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Zuletzt geöffnet")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setIconSize(QSize(150, 150))
        self.list.setGridSize(QSize(176, 200))
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setMovement(QListView.Movement.Static)
        self.list.setWordWrap(True)
        for path in win.recent():
            item = QListWidgetItem(os.path.basename(path))
            item.setToolTip(path)
            item.setData(Qt.ItemDataRole.UserRole, path)
            thumb = win.thumb_path(path)
            if thumb and os.path.isfile(thumb):
                item.setIcon(QIcon(thumb))
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(lambda _: self.open())
        lay.addWidget(self.list, 1)
        box = QDialogButtonBox()
        box.addButton("Öffnen", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Schließen", QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.open)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def open(self):
        item = self.list.currentItem()
        if item is None:
            return
        self.accept()
        self.win.open_path(item.data(Qt.ItemDataRole.UserRole))


# ------------------------------------------------------------------ Tastenkürzel

class ShortcutsDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Tastenkürzel")
        self.resize(620, 640)
        lay = QVBoxLayout(self)
        hint = QLabel("In ein Feld klicken und die gewünschte Tastenkombination drücken. Das ✕ im Feld "
                      "entfernt ein Kürzel.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Befehl", "Tastenkürzel"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.edits: dict[str, QKeySequenceEdit] = {}
        for name, action in sorted(win.actions_by_name.items(), key=lambda t: t[0].lower()):
            row = self.table.rowCount()
            self.table.insertRow(row)
            item = QTableWidgetItem(name.replace(" …", ""))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(row, 0, item)
            edit = QKeySequenceEdit(action.shortcut())
            edit.setClearButtonEnabled(True)
            edit.setMaximumSequenceLength(1)
            edit.keySequenceChanged.connect(self.check)
            self.table.setCellWidget(row, 1, edit)
            self.edits[name] = edit
        self.table.setColumnWidth(1, 220)
        lay.addWidget(self.table, 1)
        self.warn = QLabel("")
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color: #d9534f;")
        lay.addWidget(self.warn)
        box = QDialogButtonBox()
        box.addButton("Sichern", QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("Abbrechen", QDialogButtonBox.ButtonRole.RejectRole)
        box.addButton("Standard wiederherstellen", QDialogButtonBox.ButtonRole.ResetRole).clicked.connect(self.defaults)
        box.accepted.connect(self.save)
        box.rejected.connect(self.reject)
        lay.addWidget(box)

    def duplicates(self) -> list[str]:
        seen: dict[str, list[str]] = {}
        for name, edit in self.edits.items():
            seq = edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            if seq:
                seen.setdefault(seq, []).append(name.replace(" …", ""))
        return [f"{QKeySequence(seq).toString(QKeySequence.SequenceFormat.NativeText)}: " + " und ".join(names)
                for seq, names in seen.items() if len(names) > 1]

    def check(self, *_):
        dups = self.duplicates()
        self.warn.setText(("Doppelt belegt – " + "; ".join(dups[:3])) if dups else "")

    def defaults(self):
        for name, edit in self.edits.items():
            edit.setKeySequence(self.win.actions_by_name[name].property("default_shortcut"))
        self.check()

    def save(self):
        if self.duplicates():
            QMessageBox.warning(self, "Tastenkürzel", "Einige Kürzel sind doppelt belegt:\n\n"
                                + "\n".join(self.duplicates()[:8]))
            return
        custom = {}
        for name, edit in self.edits.items():
            seq = edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            default = self.win.actions_by_name[name].property("default_shortcut")
            default = default.toString(QKeySequence.SequenceFormat.PortableText) if default else ""
            if seq != default:
                custom[name] = seq
        self.win.settings.setValue("shortcuts", json.dumps(custom))
        self.win.apply_shortcuts()
        self.accept()
