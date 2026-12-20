"""Mehrere Dokumente in Tabs. Das Hauptfenster hält immer genau ein Dokument „aktiv“; die übrigen
liegen als Projektstand (wie in einer Projektdatei) samt Verlauf im Speicher und werden beim
Wechsel wieder geladen und neu getract."""
from __future__ import annotations

import copy
import json
import os
import time
import uuid
import zipfile

import engine
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QMainWindow, QMessageBox, QTabBar


class TabsMixin:
    def _tabs_init(self):
        self._pending_tmp: list = []
        self.docs: list[dict] = [self._new_doc()]
        self.doc_index = 0
        self.tabbar = QTabBar()
        self.tabbar.setTabsClosable(True)
        self.tabbar.setExpanding(False)
        self.tabbar.setDocumentMode(True)
        self.tabbar.setDrawBase(False)
        self.tabbar.setElideMode(self.tabbar.elideMode().ElideMiddle)
        self.tabbar.setVisible(False)
        self.tabbar.currentChanged.connect(self.switch_doc)
        self.tabbar.tabCloseRequested.connect(self.close_doc)

    def _new_doc(self) -> dict:
        return {"path": None, "dirty": False, "autosave": f"autosave-{uuid.uuid4().hex[:10]}{self.project_ext}"}

    def _doc(self) -> dict:
        return self.docs[self.doc_index]

    def _doc_label(self, n: int) -> str:
        doc = self.docs[n]
        current = n == self.doc_index and not doc.get("unloaded")
        path = self.path if current else doc.get("path")
        if not path:
            return "Leer"
        project = self.project_path if current else doc.get("project_path")
        untitled = self.untitled if current else doc.get("untitled")
        imported = self.imported if current else doc.get("imported")
        source = self.source_name if current else (doc.get("project") or {}).get("source_name")
        name = os.path.basename(project or (untitled if untitled else "") or (imported["name"] if imported else "")
                                or source or path)
        return ("• " if (self.dirty if current else doc.get("dirty")) else "") + name

    def _sync_tabs(self):
        """Bringt die Tab-Leiste auf den Stand der Dokumente."""
        bar = getattr(self, "tabbar", None)
        if bar is None:
            return
        bar.blockSignals(True)
        while bar.count() > len(self.docs):
            bar.removeTab(bar.count() - 1)
        while bar.count() < len(self.docs):
            bar.addTab("")
        for n in range(len(self.docs)):
            text = self._doc_label(n)
            if bar.tabText(n) != text:
                bar.setTabText(n, text)
            bar.setTabToolTip(n, (self.path if n == self.doc_index else self.docs[n].get("path")) or "")
        if bar.currentIndex() != self.doc_index:
            bar.setCurrentIndex(self.doc_index)
        bar.setVisible(len(self.docs) > 1)
        bar.blockSignals(False)

    # --- Zustand ablegen und zurückholen
    def _store_doc(self, autosave: bool = True):
        """Legt den Stand des aktiven Dokuments in seinem Eintrag ab."""
        doc = self._doc()
        if not self.path:
            if doc.get("unloaded"):
                return  # das Bild ließ sich nicht laden: der abgelegte Stand bleibt, wie er ist
            doc.update(path=None, dirty=False)
            return
        if autosave and self.dirty:
            self.autosave()  # ein Dokument im Hintergrund soll einen Absturz genauso überstehen
        doc["work_path"] = self.work_path
        doc.update(path=self.path, project_path=self.project_path, imported=self.imported,
                   tmpdirs=self._tmpdirs, project=copy.deepcopy(self._project_dict()), history=self.history,
                   hist_pos=self.hist_pos, dirty=self.dirty, title=self.windowTitle(),
                   untitled=self.untitled, import_notes=dict(self.import_notes),
                   view=(self.canvas.zoom, QPointF(self.canvas.off), self.canvas._user_moved))

    def _begin_doc(self):
        """Vor dem Öffnen: Ist schon ein Dokument offen, bekommt das neue einen eigenen Tab."""
        if self.path is None and not self._doc().get("unloaded"):
            return  # leerer Tab: das neue Dokument zieht hier ein
        # Auch ein Tab, dessen Bild sich gerade nicht laden lässt, behält seinen Platz und seinen Stand.
        self._store_doc()
        self.docs.append(self._new_doc())
        self.doc_index = len(self.docs) - 1
        self._tmpdirs = []  # die Liste des vorigen Dokuments gehört weiter zu ihm

    def _activate(self, index: int):
        """Macht ein abgelegtes Dokument zum aktiven (ohne das bisherige abzulegen)."""
        self.doc_index = index
        doc = self.docs[index]
        if not doc.get("path"):
            self._tmpdirs = []
            self._reset_empty()
            self._sync_tabs()
            return
        work = doc.get("work_path")
        rescued = not os.path.isfile(doc["path"]) and bool(work) and os.path.isfile(work) \
            and not engine.is_scratch(doc["path"])
        if not isinstance(doc.get("tmpdirs"), list):
            doc["tmpdirs"] = []
        self._tmpdirs = doc["tmpdirs"]
        self.path = None
        self._open_image(doc["path"], doc["project"], doc.get("project_path"), imported=doc.get("imported"),
                         _switch=True, work=work)
        if self.path != doc["path"]:
            # Das Bild ließ sich nicht laden. Der abgelegte Stand (Einstellungen, Bearbeitungen, Verlauf,
            # „ungespeichert“) bleibt erhalten; beim nächsten Wechsel auf den Tab wird es erneut versucht.
            doc["unloaded"] = True
            self._tmpdirs = []
            self._reset_empty()
            self._sync_tabs()
            self.statusBar().showMessage(
                f"„{os.path.basename(doc['path'])}“ lässt sich nicht laden. Der Stand dieses Tabs bleibt "
                "erhalten – Datei wieder an ihren Platz legen und den Tab erneut wählen.", 0)
            return
        doc.pop("unloaded", None)
        self.history, self.hist_pos, self._hist_key = doc["history"], doc["hist_pos"], None
        self.dirty = doc["dirty"] or rescued  # ohne Quelldatei existiert der Stand nur noch hier
        self.untitled = doc.get("untitled")
        self.import_notes = dict(doc.get("import_notes") or {})
        self.setWindowTitle(doc["title"])
        zoom, off, moved = doc["view"]
        if moved:  # eigene Ansicht wiederherstellen, sonst bleibt „Einpassen“
            self.canvas.zoom, self.canvas.off, self.canvas._user_moved = zoom, QPointF(off), True
            self.canvas._view_changed()
        self._update_buttons()
        self._sync_tabs()
        if rescued:
            self.statusBar().showMessage(
                f"Die Quelldatei „{os.path.basename(doc['path'])}“ liegt nicht mehr an ihrem Platz. Die App "
                "arbeitet mit ihrer eigenen Kopie des Bildes weiter – bitte als Projekt speichern (⇧⌘S).", 0)

    def _open_doc_index(self, path: str) -> int | None:
        """Für gespeicherte Dokumente zählt der Projektpfad, auch bei älteren „Unbenannt“-Projekten."""
        want = os.path.realpath(path)
        for n, doc in enumerate(self.docs):
            current = n == self.doc_index and not doc.get("unloaded")
            have = self.project_path if current else doc.get("project_path")
            if not have:
                imported = self.imported if current else doc.get("imported")
                have = self.path if current else doc.get("path")
                if imported and os.path.isabs(imported["name"]):
                    have = imported["name"]
            if not have:
                continue
            if os.path.realpath(have) == want:
                return n
            try:  # z. B. unterschiedliche Großschreibung auf demselben macOS-Volume
                if os.path.samefile(have, want):
                    return n
            except OSError:
                pass  # neuer Speicherort oder inzwischen verschobene Quelle
        return None

    def show_open_doc(self, path: str) -> bool:
        """Wechselt zum Tab, in dem diese Datei schon offen ist. Liefert, ob es einen gab."""
        index = self._open_doc_index(path)
        if index is None:
            return False
        self.switch_doc(index)
        self.statusBar().showMessage("Diese Datei ist bereits geöffnet.", 4000)
        return True

    def switch_doc(self, index: int):
        if index == self.doc_index or not (0 <= index < len(self.docs)):
            return
        self._store_doc()
        self._activate(index)

    def next_doc(self, step: int = 1):
        if len(self.docs) > 1:
            self.switch_doc((self.doc_index + step) % len(self.docs))

    def close_doc(self, index: int):
        """Schließen-Knopf eines Tabs."""
        if not (0 <= index < len(self.docs)):
            return
        if index != self.doc_index:
            self.switch_doc(index)
        self.close_image()

    def close_image(self) -> bool:
        """Schließt das aktive Dokument. Gibt es weitere Tabs, rückt der Nachbar nach; sonst bleibt
        das Fenster leer offen."""
        doc = self._doc()
        if not self.path and len(self.docs) <= 1 and not doc.get("unloaded"):
            return True
        if doc.get("unloaded") and doc.get("dirty") and not self.headless and not self._confirm_unloaded(doc):
            self._sync_tabs()
            return False
        doc.pop("unloaded", None)
        if not self.confirm_discard():
            self._sync_tabs()
            return False
        self._drop_autosave()
        if len(self.docs) > 1:
            self.debounce.stop()
            self.job += 1
            index = self.doc_index
            self.docs.pop(index)
            engine.release(self._tmpdirs)   # temporäre Dateien dieses Dokuments freigeben
            self.path = None
            self._activate(min(index, len(self.docs) - 1))
            self.statusBar().showMessage("Tab geschlossen.", 4000)
            return True
        self._reset_empty()
        self._sync_tabs()
        self.statusBar().showMessage("Bild geschlossen.", 4000)
        return True

    # --- automatische Sicherung: eine Datei je Dokument
    def _autosave_path(self) -> str | None:
        return os.path.join(self.data_dir, self._doc()["autosave"]) if self.data_dir else None

    def _leftover(self, kept: bool = False) -> list[str]:
        """Sicherungen, die nicht zu dieser Sitzung gehören (also von einem Absturz stammen)."""
        if not self.data_dir or not os.path.isdir(self.data_dir):
            return []
        own = {d["autosave"] for d in self.docs}
        out = []
        for name in sorted(os.listdir(self.data_dir)):
            if not name.endswith(self.project_ext) or name in own:
                continue
            is_kept = name.startswith("aufgehoben-") or name.startswith("autosave-aufgehoben")
            if (is_kept if kept else name.startswith("autosave") and not is_kept):
                out.append(name)
        return out

    def offer_recovery(self) -> bool:
        """Bietet beim Start an, automatisch gesicherte Dokumente wiederherzustellen."""
        names = self._leftover()
        if not names:  # nichts Neues: früher aufgehobene Sicherungen wieder anbieten
            for name in self._leftover(kept=True):
                fresh = f"autosave-{uuid.uuid4().hex[:10]}{self.project_ext}"
                try:
                    os.replace(os.path.join(self.data_dir, name), os.path.join(self.data_dir, fresh))
                    names.append(fresh)
                except OSError:
                    pass
        found = []
        for name in names:
            target = os.path.join(self.data_dir, name)
            try:
                with zipfile.ZipFile(target) as z:
                    origin = engine.check_project(json.loads(z.read("project.json"))).get("origin") or ""
                found.append((name, origin, os.path.getmtime(target)))
            except Exception:  # unlesbar oder falsch aufgebaut – aufbewahren, die übrigen weiter prüfen
                self._set_aside(target)
        if not found:
            self._report_set_aside()
            return False
        label = ", ".join(os.path.basename(origin) or "unbenannt" for _, origin, _ in found)
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(max(t for _, _, t in found)))
        answer = self._ask_recovery(label, when)
        restored = False
        for name, origin, _ in found:
            target = os.path.join(self.data_dir, name)
            if answer == "later":  # beiseitelegen und beim nächsten Start wieder fragen
                try:
                    os.replace(target, os.path.join(self.data_dir, "aufgehoben-" + name.split("-", 1)[-1]
                                                    if "-" in name else "aufgehoben-" + name))
                except OSError:
                    pass
            elif answer != "restore":
                self._remove(target)
            else:
                try:
                    opened = self.load_project(target, recovered=origin)
                except Exception:  # eine einzelne Sicherung darf die übrigen nicht aufhalten
                    opened = False
                if opened:
                    self._doc()["autosave"] = name  # dieselbe Datei weiterführen
                    restored = True
                else:
                    self._set_aside(target)  # ließ sich nicht öffnen: aufbewahren statt löschen
        self._sync_tabs()
        self._report_set_aside()
        return restored

    def _set_aside(self, target: str):
        """Eine Sicherung, die sich nicht wiederherstellen ließ, bleibt erhalten: Sie wird umbenannt,
        damit sie nicht bei jedem Start erneut angeboten wird – gelöscht wird sie nie von selbst."""
        name = os.path.basename(target)
        kept = os.path.join(os.path.dirname(target),
                            "beschaedigt-" + time.strftime("%Y%m%d-%H%M%S-") + name.split("-", 1)[-1])
        try:
            os.replace(target, kept)
        except OSError:
            kept = target  # nicht umbenennbar: liegen lassen
        self.set_aside = getattr(self, "set_aside", []) + [kept]

    def _report_set_aside(self):
        kept = [p for p in getattr(self, "set_aside", []) if p not in getattr(self, "_set_aside_told", [])]
        if not kept:
            return
        self._set_aside_told = getattr(self, "_set_aside_told", []) + kept
        text = (("Eine automatische Sicherung ließ" if len(kept) == 1 else f"{len(kept)} automatische Sicherungen ließen")
                + " sich nicht wiederherstellen. Sie wurde nicht gelöscht, sondern aufbewahrt:\n\n"
                + "\n".join(kept)
                + "\n\nDie Datei ist ein ZIP-Archiv; ein noch lesbares Bild oder die Einstellungen "
                  "(project.json) lassen sich daraus oft von Hand retten.")
        self.statusBar().showMessage("Eine Sicherung ließ sich nicht wiederherstellen und wurde aufbewahrt.", 0)
        if not self.headless:
            QMessageBox.warning(self, self.app_name, text)

    def _confirm_unloaded(self, doc: dict) -> bool:
        """Ein Tab mit ungespeicherten Änderungen, dessen Bild sich nicht laden lässt."""
        answer = QMessageBox.question(
            self, self.app_name,
            f"„{os.path.basename(doc['path'])}“ lässt sich nicht laden, der Tab enthält aber ungespeicherte "
            "Änderungen.\n\nOhne das Bild können sie nicht gespeichert werden. Trotzdem schließen und die "
            "Änderungen verwerfen?")
        return answer == QMessageBox.StandardButton.Yes

    @staticmethod
    def _remove(path: str):
        try:
            os.remove(path)
        except OSError:
            pass

    def closeEvent(self, e):
        self._store_doc(autosave=False)
        if not self.headless and self.pref("warn_unsaved"):
            for n, doc in enumerate(self.docs):
                if not (doc.get("dirty") and doc.get("path")):
                    continue
                if n != self.doc_index:
                    self._activate(n)  # zeigen, wonach gefragt wird
                if doc.get("unloaded"):
                    if not self._confirm_unloaded(doc):
                        e.ignore()
                        return
                    continue
                if not self.confirm_discard():
                    e.ignore()
                    return
                self._store_doc(autosave=False)
        self.autosave_timer.stop()
        if self.data_dir:
            for doc in self.docs:
                self._remove(os.path.join(self.data_dir, doc["autosave"]))
        self.client.shutdown()
        for doc in self.docs:
            if isinstance(doc.get("tmpdirs"), list):
                engine.release(doc["tmpdirs"])
        engine.release(self._tmpdirs)
        QMainWindow.closeEvent(self, e)
