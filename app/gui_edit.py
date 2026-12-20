"""Hauptfenster, Teil „Vektor bearbeiten“: einzelne Flächen, Knoten-Editor, boolesche Operationen,
Pfadreparatur, Stege und lokale Bereiche."""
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


class EditMixin:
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
            self.edits["added"][j] = (self.edits["added"][j][0], d) + tuple(self.edits["added"][j][2:])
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
            self.edits["added"][j] = (self.edits["added"][j][0], d) + tuple(self.edits["added"][j][2:])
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
        self.b_region_clear.setEnabled(bool(self.regions))
        self.region_info.setText(self._region_diff(self.canvas.region_active) if has else "")

    def _region_diff(self, n: int) -> str:
        """Worin sich ein Bereich von den aktuellen Reglern unterscheidet."""
        now, own = self.params(), self.regions[n][1]
        names = []
        for key, value in own.items():
            if key in now and now[key] != value:
                names.append(f"{self._control_label(key)}: {self._value_text(value)}")
        if not names:
            return "Gleiche Einstellungen wie das übrige Bild."
        return "Abweichend vom übrigen Bild: " + ", ".join(names[:8]) + (" …" if len(names) > 8 else "")

    def _control_label(self, key: str) -> str:
        w = self.controls.get(key)
        if w is None:
            return key
        if isinstance(getattr(w, "_label", None), QLabel):
            return w._label.text().rstrip(":")
        for child in [w] + w.findChildren(QWidget):
            text = child.text() if isinstance(child, (QLabel, QCheckBox)) else ""
            if text.strip():
                return text.strip().rstrip(":")
        return key

    @staticmethod
    def _value_text(value) -> str:
        if isinstance(value, bool):
            return "an" if value else "aus"
        if isinstance(value, float):
            return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")
        return str(value)

    def region_resized(self, n: int, x0: float, y0: float, x1: float, y1: float):
        if 0 <= n < len(self.regions):
            self.regions[n][0] = (round(x0), round(y0), round(x1), round(y1))
            self._regions_changed()

    def region_clear(self):
        if self.regions:
            self.regions = []
            self._regions_changed()
            self.statusBar().showMessage("Alle Bereiche entfernt. ⌘Z holt sie zurück.", 6000)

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
