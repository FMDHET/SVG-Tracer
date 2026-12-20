"""Vektorobjekte bearbeiten: skalieren, drehen, spiegeln, Zahleneingabe, kopieren und einfügen,
mit dem Messer trennen, doppelte Objekte entfernen."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QGuiApplication, QPainterPath, QPolygonF
from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel

import engine
import vector

APPEARANCES = [("system", "Wie im System"), ("light", "Hell"), ("dark", "Dunkel")]


class ObjMixin:
    _clip: dict | None = None  # Zwischenablage für Objekte; gilt für alle Tabs

    def _obj_init(self):
        self._geo_busy = False
        self._paste_n = 0

    # --- Seitenleiste: Position, Größe, Drehung
    def build_obj_panel(self, layout):
        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(3)
        self.geo = {}
        for n, (key, text) in enumerate((("x", "X"), ("y", "Y"), ("w", "Breite"), ("h", "Höhe"))):
            box = QDoubleSpinBox()
            box.setRange(-9999 if key in "xy" else 0.01, 9999)
            box.setDecimals(2)
            box.setSuffix(" mm")
            box.setKeyboardTracking(False)
            box.valueChanged.connect(lambda _, k=key: self._geo_apply(k))
            self.geo[key] = box
            grid.addWidget(QLabel(text), n // 2, (n % 2) * 2)
            grid.addWidget(box, n // 2, (n % 2) * 2 + 1)
        layout.addLayout(grid)
        self.geo_lock = QCheckBox("Seitenverhältnis halten")
        self.geo_lock.setChecked(True)
        layout.addWidget(self.geo_lock)
        row = QHBoxLayout()
        self.geo_angle = QDoubleSpinBox()
        self.geo_angle.setRange(-360, 360)
        self.geo_angle.setDecimals(1)
        self.geo_angle.setSuffix(" °")
        self.geo_angle.setValue(90)
        self.geo_angle.setToolTip("Winkel im Uhrzeigersinn; negativ dreht gegen den Uhrzeigersinn.")
        self.b_rotate = self._button("Drehen", lambda: self.rotate_selection(self.geo_angle.value()))
        row.addWidget(self.geo_angle, 1)
        row.addWidget(self.b_rotate)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.b_flip_h = self._button("Spiegeln ↔", lambda: self.flip_selection("h"),
                                     "Auswahl an ihrer senkrechten Mittelachse spiegeln.")
        self.b_flip_v = self._button("Spiegeln ↕", lambda: self.flip_selection("v"),
                                     "Auswahl an ihrer waagerechten Mittelachse spiegeln.")
        self.b_duplicate = self._button("Duplizieren", self.duplicate_selection)
        for b in (self.b_flip_h, self.b_flip_v, self.b_duplicate):
            row.addWidget(b)
        layout.addLayout(row)

    def selection_box(self):
        boxes = list(self._sel_boxes().values()) if self.result else []
        if not boxes:
            return None
        return (min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes))

    def _obj_sync(self):
        if not hasattr(self, "geo"):
            return
        box = self.selection_box()
        self._geo_busy = True
        for w in (*self.geo.values(), self.geo_lock, self.geo_angle, self.b_rotate, self.b_flip_h,
                  self.b_flip_v, self.b_duplicate, *getattr(self, "obj_actions", ())):
            w.setEnabled(box is not None)
        if box is not None:
            _, mm = self._units()
            for key, value in (("x", box[0]), ("y", box[1]), ("w", box[2] - box[0]), ("h", box[3] - box[1])):
                self.geo[key].setValue(value / mm)
        self._geo_busy = False
        if hasattr(self, "a_paste"):
            self.a_paste.setEnabled(self.result is not None and bool(ObjMixin._clip))

    def _geo_apply(self, key: str):
        box = self.selection_box()
        if self._geo_busy or box is None:
            return
        _, mm = self._units()
        w0, h0 = box[2] - box[0], box[3] - box[1]
        sx = sy = 1.0
        if key == "w" and w0 > 1e-9:
            sx = self.geo["w"].value() * mm / w0
            sy = sx if self.geo_lock.isChecked() and h0 > 1e-9 else 1.0
        elif key == "h" and h0 > 1e-9:
            sy = self.geo["h"].value() * mm / h0
            sx = sy if self.geo_lock.isChecked() and w0 > 1e-9 else 1.0
        x = self.geo["x"].value() * mm if key == "x" else box[0]
        y = self.geo["y"].value() * mm if key == "y" else box[1]
        m = (sx, 0.0, 0.0, sy, x - box[0] * sx, y - box[1] * sy)
        if max(abs(m[0] - 1), abs(m[3] - 1), abs(m[4]), abs(m[5])) > 1e-6:
            self.transform_selection(m)

    # --- Umformen
    def transform_selection(self, m, items=None) -> int:
        """Affine Abbildung (a, b, c, d, e, f) in Trace-Einheiten auf die Auswahl anwenden."""
        if not self.result:
            return 0
        moved = self.edits["moved"]
        done = 0
        for i in sorted(self.selection if items is None else items):
            item = self._element(i)
            if item is None:
                continue
            dx, dy = moved.get(i, (0.0, 0.0))
            subs = vector.affine_subs(vector.element_subs(item[1], dx, dy), m)
            self._store_path(i, vector.subs_d(subs, 2))
            done += 1
        if done:
            self._load_nodes(None)
            self._edits_changed()
        return done

    def canvas_transformed(self, m11, m12, m21, m22, dx, dy):
        k, _ = self._units()
        self.transform_selection((m11, m12, m21, m22, dx * k, dy * k))

    def rotate_selection(self, deg: float):
        box = self.selection_box()
        if box is None or abs(deg) < 1e-9:
            return
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        self.transform_selection((c, s, -s, c, cx - c * cx + s * cy, cy - s * cx - c * cy))

    def flip_selection(self, axis: str):
        box = self.selection_box()
        if box is None:
            self.statusBar().showMessage("Dafür zuerst mit dem Flächen-Werkzeug Flächen auswählen.", 6000)
            return
        if axis == "h":
            self.transform_selection((-1.0, 0.0, 0.0, 1.0, box[0] + box[2], 0.0))
        else:
            self.transform_selection((1.0, 0.0, 0.0, -1.0, 0.0, box[1] + box[3]))

    # --- Kopieren, Einfügen, Duplizieren
    def _final_color(self, i: int) -> str:
        base = self._element(i)[0]
        return self.edits["colored"].get(i) or self.recolor.get(base, base)

    def _selection_items(self) -> list:
        moved = self.edits["moved"]
        out = []
        for i in sorted(self.selection):
            item = self._element(i)
            if item is None:
                continue
            dx, dy = moved.get(i, (0.0, 0.0))
            d = vector.subs_d(vector.element_subs(item[1], dx, dy), 2)
            out.append((self._final_color(i), d, "stroke=" in item[1]))
        return out

    def copy_selection(self) -> bool:
        if not self.result or not self.selection:
            self.statusBar().showMessage("Nichts ausgewählt – mit dem Flächen-Werkzeug Flächen anklicken.", 5000)
            return False
        _, mm = self._units()
        ObjMixin._clip = {"mm": mm, "items": self._selection_items()}
        self._paste_n = 0
        self._obj_sync()
        n = len(ObjMixin._clip["items"])
        self.statusBar().showMessage(("1 Objekt" if n == 1 else f"{n} Objekte") + " kopiert.", 4000)
        return True

    def cut_selection(self):
        if self.copy_selection():
            self._paste_n = -1  # an derselben Stelle wieder einfügen
            self.delete_selection()

    def _insert_items(self, items: list, scale: float, shift_mm: float) -> int:
        _, mm = self._units()
        fresh = set()
        for color, d, line in items:
            subs = vector.transform_subs(vector.parse_d(d), scale, shift_mm * mm, shift_mm * mm)
            self.edits["added"].append((color, vector.subs_d(subs, 2), "line") if line
                                       else (color, vector.subs_d(subs, 2)))
            fresh.add(len(self.result.paths) + len(self.edits["added"]) - 1)
        if fresh:
            self.selection = fresh
            if self.canvas.tool != "select":
                self.set_tool("select")
            self._edits_changed()
        return len(fresh)

    def paste_objects(self):
        clip = ObjMixin._clip
        if not self.result or not clip:
            return
        _, mm = self._units()
        self._paste_n += 1
        n = self._insert_items(clip["items"], mm / clip["mm"], 3.0 * self._paste_n)
        self.statusBar().showMessage(("1 Objekt" if n == 1 else f"{n} Objekte") + " eingefügt.", 4000)

    def duplicate_selection(self):
        if not self.result or not self.selection:
            self.statusBar().showMessage("Nichts ausgewählt – mit dem Flächen-Werkzeug Flächen anklicken.", 5000)
            return
        self._insert_items(self._selection_items(), 1.0, 3.0)

    # --- Messer
    def knife_cut(self, ax: float, ay: float, bx: float, by: float):
        """Trennt Flächen und Linien entlang der gezogenen Strecke (Bildpixel)."""
        r = self.result
        if not r:
            return
        k, _ = self._units()
        a, b = (ax * k, ay * k), (bx * k, by * k)
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < 1e-6:
            return
        nx, ny = -(b[1] - a[1]) / length, (b[0] - a[0]) / length
        w = 0.01  # halbe Breite des Schnitts in Trace-Einheiten – unsichtbar schmal
        blade = QPainterPath()
        blade.addPolygon(QPolygonF([QPointF(a[0] + nx * w, a[1] + ny * w), QPointF(b[0] + nx * w, b[1] + ny * w),
                                    QPointF(b[0] - nx * w, b[1] - ny * w), QPointF(a[0] - nx * w, a[1] - ny * w)]))
        blade.closeSubpath()
        moved = self.edits["moved"]
        if self.selection:
            targets = sorted(self.selection)
        else:
            targets = [i for i, final, _, _ in engine.visible_elements(r, self.hidden, self.recolor, self.edits)
                       if final not in self.locked]
        lo = (min(a[0], b[0]), min(a[1], b[1]))
        hi = (max(a[0], b[0]), max(a[1], b[1]))
        fresh, cut, partial = set(), 0, 0
        for i in targets:
            bb, line = self._bbox(i)
            if bb is None:
                continue
            dx, dy = moved.get(i, (0.0, 0.0))
            if bb[2] + dx < lo[0] or bb[0] + dx > hi[0] or bb[3] + dy < lo[1] or bb[1] + dy > hi[1]:
                continue
            item = self._element(i)
            color = self._final_color(i)
            if line:
                pieces, hit = [], False
                for sub in vector.element_subs(item[1], dx, dy):
                    parts = vector.split_sub(sub, a, b)
                    hit = hit or parts is not None
                    pieces.extend(parts if parts is not None else [sub])
                if not hit or len(pieces) < 2:
                    continue
                self._store_path(i, vector.subs_d(pieces[:1], 2))
                fresh.add(i)
                for sub in pieces[1:]:
                    self.edits["added"].append((color, vector.subs_d([sub], 2), "line"))
                    fresh.add(len(r.paths) + len(self.edits["added"]) - 1)
                cut += 1
                continue
            path = self._qpath(i).translated(dx, dy)
            if not path.intersects(blade):
                continue
            before = self._outer_rings(self._path_to_subs(path.simplified()))
            after_path = path.subtracted(blade).simplified()
            rings = self._outer_rings(self._path_to_subs(after_path))
            if len(rings) <= len(before):
                partial += 1  # nur eingeschnitten, nicht durchtrennt
                continue
            parts = []
            for ring in rings:
                rp = QPainterPath()
                rp.addPolygon(QPolygonF([QPointF(x, y) for x, y in vector.flatten(ring, 0.5, 48)]))
                rp.closeSubpath()
                d = vector.subs_d(self._path_to_subs(after_path.intersected(rp).simplified()), 2)
                if d:
                    parts.append(d)
            if len(parts) < 2:
                continue
            self._store_path(i, parts[0])
            fresh.add(i)
            for d in parts[1:]:
                self.edits["added"].append((color, d))
                fresh.add(len(r.paths) + len(self.edits["added"]) - 1)
            cut += 1
        if not cut:
            self.statusBar().showMessage(
                "Nichts getrennt – die Linie muss eine Fläche ganz durchqueren." if partial
                else "Unter der Schnittlinie liegt nichts, das sich trennen lässt.", 7000)
            return
        self.selection = fresh
        self._load_nodes(None)
        self._edits_changed()
        text = ("1 Objekt" if cut == 1 else f"{cut} Objekte") + f" getrennt, jetzt {len(fresh)} Teile."
        if partial:
            text += f" {partial} nur angeschnitten und unverändert."
        self.statusBar().showMessage(text, 8000)

    @staticmethod
    def _outer_rings(subs: list) -> list:
        depths = vector.sub_depths(subs)
        return [s for s, depth in zip(subs, depths) if s[2] and depth == 0]

    # --- Doppelte Objekte
    def find_duplicates(self) -> list[int]:
        r = self.result
        if not r:
            return []
        _, mm = self._units()
        eps = max(0.02, 0.05 * mm)  # 0,05 mm
        recs = []
        for i, final, el, (dx, dy) in engine.visible_elements(r, self.hidden, self.recolor, self.edits):
            bb, line = self._bbox(i)
            if bb is not None:
                recs.append((bb[0] + dx, bb[1] + dy, bb[2] + dx, bb[3] + dy, final, line, i, el, dx, dy))
        recs.sort(key=lambda t: (t[0], t[6]))
        subs_of, gone = {}, set()

        def subs(rec):
            if rec[6] not in subs_of:
                subs_of[rec[6]] = vector.element_subs(rec[7], rec[8], rec[9])
            return subs_of[rec[6]]

        for n, a in enumerate(recs):
            if a[6] in gone:
                continue
            for b in recs[n + 1:]:
                if b[0] - a[0] > eps:
                    break
                if b[6] in gone or a[4] != b[4] or a[5] != b[5]:
                    continue
                if max(abs(a[1] - b[1]), abs(a[2] - b[2]), abs(a[3] - b[3])) > eps:
                    continue
                if vector.same_shape(subs(a), subs(b), eps):
                    gone.add(b[6])
        return sorted(gone)

    def remove_duplicates(self):
        gone = self.find_duplicates()
        if not gone:
            self.statusBar().showMessage("Keine doppelten Objekte gefunden.", 6000)
            return
        self.edits["deleted"] |= set(gone)
        self.selection -= set(gone)
        self._edits_changed()
        n = len(gone)
        self.statusBar().showMessage(
            ("1 doppeltes Objekt" if n == 1 else f"{n} doppelte Objekte") + " entfernt (⌘Z holt sie zurück).", 8000)

    # --- Erscheinungsbild
    def apply_appearance(self):
        mode = self.settings.value("appearance", "system")
        scheme = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(str(mode), Qt.ColorScheme.Unknown)
        QGuiApplication.styleHints().setColorScheme(scheme)
