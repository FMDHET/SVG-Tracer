"""Regressionstests für die Dokumentverwaltung: Bildwechsel und Zwischenspeicher des Trace-Prozesses,
Tabs, verschwundene Quelldateien, Speicherorte, automatische Sicherung und Projektdateien."""
from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import common  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QFileDialog, QMessageBox  # noqa: E402

import engine  # noqa: E402
import gui  # noqa: E402
import gui_more  # noqa: E402
import worker  # noqa: E402

RED, BLUE, GREEN = "#C81E1E", "#1E3CC8", "#1EA03C"


def square(path: str, color: str, size=(240, 180)):
    im = Image.new("RGB", size, "white")
    ImageDraw.Draw(im).rectangle((60, 40, 180, 140), fill=color)
    im.save(path)


def close_to(found: str, want: str) -> bool:
    a, b = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (found, want))
    return max(abs(x - y) for x, y in zip(a, b)) <= 28


def main_colour(result) -> str:
    """Die kräftigste Farbe des Ergebnisses (also nicht Weiß)."""
    colours = [c for c, _, _ in engine.final_palette(result)]
    return max(colours, key=lambda c: max(int(c[i:i + 2], 16) for i in (1, 3, 5))
               - min(int(c[i:i + 2], 16) for i in (1, 3, 5)))


class FakeConn:
    """Steht für die Leitung zum Trace-Prozess: Aufträge hinein, Antworten heraus."""

    def __init__(self, jobs):
        self.jobs = list(jobs) + [None]
        self.replies = []

    def recv(self):
        return self.jobs.pop(0)

    def send(self, reply):
        self.replies.append(reply)


class WorkerCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.red = os.path.join(self.tmp.name, "rot.png")
        self.blue = os.path.join(self.tmp.name, "blau.png")
        square(self.red, RED)
        square(self.blue, BLUE)

    def tearDown(self):
        self.tmp.cleanup()

    def run_jobs(self, jobs):
        conn = FakeConn(jobs)
        worker.worker_main(conn)
        for reply in conn.replies:
            self.assertEqual(reply[1], "ok", reply[2])
        return [main_colour(reply[2]) for reply in conn.replies]

    def test_second_image_is_not_the_first(self):
        """Der gemeldete Fehler: gleiche Einstellungen, anderes Bild – das Ergebnis blieb rot."""
        p = dict(engine.DEFAULTS)
        got = self.run_jobs([(1, self.red, p, False, (), False, 1), (2, self.blue, p, False, (), False, 2)])
        self.assertTrue(close_to(got[0], RED), got)
        self.assertTrue(close_to(got[1], BLUE), got)

    def test_every_setting_combination(self):
        for name, changes in {"hintergrund": {"bg_remove": True}, "schwarzweiss": {"clustering": "bw"},
                              "schnittkontur": {"bg_remove": True, "cut_enable": True},
                              "entrauscht": {"median": 1, "scale": 200}}.items():
            with self.subTest(name):
                p = {**engine.DEFAULTS, **changes}
                conn = FakeConn([(1, self.red, p, True, (), False, 1), (2, self.blue, p, True, (), False, 2)])
                worker.worker_main(conn)
                first, second = conn.replies
                self.assertEqual((first[1], second[1]), ("ok", "ok"))
                # das vorbereitete Bild, das an die Oberfläche zurückgeht, muss zum jeweiligen Bild gehören
                self.assertNotEqual(first[3]["prepared"][2], second[3]["prepared"][2])
                self.assertNotEqual(engine.build_svg(first[2]), "")
                if name != "schwarzweiss":
                    self.assertTrue(close_to(main_colour(second[2]), BLUE), main_colour(second[2]))

    def test_draft_preview(self):
        """Auch die Schnellvorschau darf kein Bild des vorigen Dokuments zeigen."""
        p = dict(engine.DEFAULTS)
        got = self.run_jobs([(1, self.red, p, False, (), True, 1), (2, self.blue, p, False, (), True, 2),
                             (3, self.red, p, False, (), True, 3)])
        self.assertTrue(close_to(got[0], RED) and close_to(got[1], BLUE) and close_to(got[2], RED), got)

    def test_same_path_new_content(self):
        """Dieselbe Datei wurde überschrieben und neu geöffnet (neuer Ladezähler)."""
        p = dict(engine.DEFAULTS)
        path = os.path.join(self.tmp.name, "bild.png")
        square(path, RED)
        conn = FakeConn([(1, path, p, False, (), False, 1)])
        jobs = conn.jobs
        original_recv = conn.recv

        def recv():
            job = original_recv()
            if job is not None and job[0] == 2:
                square(path, GREEN)  # zwischen den Aufträgen überschrieben
            return job

        jobs.insert(1, (2, path, p, False, (), False, 2))
        conn.recv = recv
        worker.worker_main(conn)
        self.assertTrue(close_to(main_colour(conn.replies[0][2]), RED))
        self.assertTrue(close_to(main_colour(conn.replies[1][2]), GREEN), main_colour(conn.replies[1][2]))

    def test_cache_still_used_within_one_document(self):
        p = dict(engine.DEFAULTS)
        conn = FakeConn([(1, self.red, p, False, (), False, 5), (2, self.red, {**p, "cut_enable": True,
                                                                                "bg_remove": False}, False, (), False, 5)])
        worker.worker_main(conn)
        self.assertEqual(conn.replies[0][2].sig, conn.replies[1][2].sig)  # derselbe Trace, nur die Kontur neu


class Documents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = gui.QApplication.instance() or gui.App([])
        cls.warnings = []
        cls._warning, cls._info, cls._question = QMessageBox.warning, QMessageBox.information, QMessageBox.question
        QMessageBox.warning = staticmethod(lambda *a, **k: cls.warnings.append(a[2] if len(a) > 2 else ""))
        QMessageBox.information = staticmethod(lambda *a, **k: None)
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)

    @classmethod
    def tearDownClass(cls):
        QMessageBox.warning, QMessageBox.information, QMessageBox.question = cls._warning, cls._info, cls._question

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.warnings.clear()
        self.win = self.window()

    def window(self):
        win = gui.MainWindow()
        if not hasattr(self, "keep"):
            self.keep = {k: win.settings.value(k) for k in ("last_dir", "recent")}
        win.show()
        win.apply_params(dict(engine.DEFAULTS), trace=False)
        win.a_config.setChecked(True)
        return win

    def shut(self, win):
        for doc in win.docs:
            doc["dirty"] = False
        win.dirty = False
        win.close()
        self.app.processEvents()

    def tearDown(self):
        self.shut(self.win)
        for key, value in self.keep.items():
            self.win.settings.setValue(key, value) if value is not None else self.win.settings.remove(key)
        self.tmp.cleanup()

    def idle(self, win=None, seconds=120):
        win = win or self.win
        end = time.time() + seconds
        while time.time() < end:
            self.app.processEvents()
            if win.path is None or (win.result is not None and not win.client.busy and not win.debounce.isActive()):
                break
            time.sleep(0.01)
        self.app.processEvents()

    def image(self, name: str, color: str) -> str:
        path = os.path.join(self.dir, name)
        square(path, color)
        return path

    def open(self, path: str, win=None):
        (win or self.win).open_path(path)
        self.idle(win)

    def colour(self, win=None) -> str:
        return main_colour((win or self.win).result)

    # --- Tabs und Bildwechsel
    def test_switching_tabs_shows_the_right_image(self):
        red, blue = self.image("rot.png", RED), self.image("blau.png", BLUE)
        self.open(red)
        self.assertTrue(close_to(self.colour(), RED))
        self.open(blue)
        self.assertEqual(len(self.win.docs), 2)
        self.assertTrue(close_to(self.colour(), BLUE), self.colour())
        for index, want in ((0, RED), (1, BLUE), (0, RED)):
            self.win.switch_doc(index)
            self.idle()
            self.assertTrue(close_to(self.colour(), want), (index, self.colour()))
            self.assertIn(self.colour().lower(), self.win.current_svg(False).lower())  # der Export auch

    def test_reopening_an_overwritten_file(self):
        path = self.image("bild.png", RED)
        self.open(path)
        self.assertTrue(close_to(self.colour(), RED))
        self.win.close_image()
        square(path, GREEN)
        self.open(path)
        self.assertTrue(close_to(self.colour(), GREEN), self.colour())

    def test_saved_blank_project_has_only_one_tab(self):
        win = self.win
        win.create_blank(40, 40)
        self.idle()
        target = os.path.join(self.dir, "zeichnung.svgtrace")
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.assertTrue(win.save_project())
        win.save_version("Noch nicht gespeichert")
        self.open(target)
        self.assertEqual(len(win.docs), 1)
        self.assertTrue(win.dirty)
        self.open(self.image("rot.png", RED))
        self.open(target)
        self.assertEqual((len(win.docs), win.doc_index), (2, 0))
        self.assertTrue(win.dirty)
        self.assertEqual(win.versions[0]["name"], "Noch nicht gespeichert")

    def test_legacy_untitled_project_cannot_be_overwritten_from_another_tab(self):
        name = "alt.svgtrace"
        self.backup(self.dir, name, {"image": "image.png", "untitled": "Unbenannt"}, self.png())
        target = os.path.join(self.dir, name)
        self.open(target)
        self.open(target)
        self.assertEqual(len(self.win.docs), 1)
        self.open(self.image("blau.png", BLUE))
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.assertFalse(self.win.save_project())
        self.assertIsNone(self.win.project_path)
        self.assertEqual(self.win.doc_index, 1)
        with zipfile.ZipFile(target) as z:
            self.assertEqual(z.read("image.png"), self.png())

    def test_tab_keeps_its_own_settings_and_history(self):
        self.open(self.image("rot.png", RED))
        self.win.controls["filter_speckle"].set_value(11)
        self.win.on_param_changed()
        self.idle()
        steps = len(self.win.history)
        self.open(self.image("blau.png", BLUE))
        self.assertEqual(self.win.params()["filter_speckle"], 11)  # Regler gelten für das nächste Bild weiter
        self.win.controls["filter_speckle"].set_value(3)
        self.win.on_param_changed()
        self.idle()
        self.win.switch_doc(0)
        self.idle()
        self.assertEqual(self.win.params()["filter_speckle"], 11)
        self.assertEqual(len(self.win.history), steps)
        self.assertTrue(self.win.dirty)
        self.win.switch_doc(1)
        self.idle()
        self.assertEqual(self.win.params()["filter_speckle"], 3)

    # --- Quelldatei verschwunden
    def test_source_file_removed_while_tab_in_background(self):
        red = self.image("rot.png", RED)
        self.open(red)
        self.win.controls["filter_speckle"].set_value(9)
        self.win.on_param_changed()
        self.idle()
        self.win.canvas.guides.append(["v", 50.0])
        self.win.save_version("vorher")
        steps = len(self.win.history)
        self.open(self.image("blau.png", BLUE))
        os.remove(red)
        self.win.switch_doc(0)
        self.idle()
        self.assertEqual(self.win.path, red, "der Tab wurde geleert")
        self.assertTrue(os.path.isfile(self.win.work_path))
        self.assertTrue(self.win.dirty)
        self.assertEqual(self.win.params()["filter_speckle"], 9)
        self.assertEqual(len(self.win.history), steps)
        self.assertEqual(len(self.win.versions), 1)
        self.assertEqual(self.win.canvas.guides, [["v", 50.0]])
        self.assertTrue(close_to(self.colour(), RED), self.colour())
        self.assertIn("rot.png", self.win.tabbar.tabText(0))
        self.assertIn("nicht mehr an ihrem Platz", self.win.statusBar().currentMessage())
        # gespeichert wird nicht in den Zwischenordner
        self.assertFalse(engine.is_scratch(self.win._stem()), self.win._stem())
        self.assertTrue(self.win._stem().endswith("rot"))
        # … und das Projekt lässt sich trotz fehlender Quelldatei speichern
        target = os.path.join(self.dir, "gerettet.svgtrace")
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.assertTrue(self.win.save_project())
        with zipfile.ZipFile(target) as z:
            self.assertEqual(Image.open(io.BytesIO(z.read("image.png"))).size, (240, 180))

    def test_renamed_source_and_unsaved_changes_survive_twice(self):
        red = self.image("rot.png", RED)
        self.open(red)
        self.win.controls["filter_speckle"].set_value(7)
        self.win.on_param_changed()
        self.idle()
        self.open(self.image("blau.png", BLUE))
        os.rename(red, os.path.join(self.dir, "umbenannt.png"))
        for _ in range(2):  # hin, weg und wieder hin
            self.win.switch_doc(0)
            self.idle()
            self.assertEqual(self.win.params()["filter_speckle"], 7)
            self.assertTrue(self.win.dirty)
            self.assertTrue(close_to(self.colour(), RED))
            self.win.switch_doc(1)
            self.idle()

    def test_unloadable_tab_keeps_its_state(self):
        """Lässt sich das Bild gar nicht laden, bleibt der abgelegte Stand samt „ungespeichert“ erhalten."""
        red = self.image("rot.png", RED)
        self.open(red)
        self.win.controls["filter_speckle"].set_value(8)
        self.win.on_param_changed()
        self.idle()
        self.open(self.image("blau.png", BLUE))
        with open(red, "rb") as fh:
            original = fh.read()
        os.remove(red)
        os.remove(self.win.docs[0]["work_path"])  # als wäre auch die Arbeitskopie verloren
        self.win.switch_doc(0)
        self.idle()
        doc = self.win.docs[0]
        self.assertIsNone(self.win.path)
        self.assertTrue(doc["dirty"] and doc["unloaded"] and doc["path"] == red)
        self.assertEqual(doc["project"]["params"]["filter_speckle"], 8)
        self.assertIn("rot.png", self.win.tabbar.tabText(0))
        # Der gemeldete Ablauf: Jetzt ein drittes Bild öffnen – es darf den Tab nicht übernehmen.
        self.open(self.image("gruen.png", GREEN))
        self.assertEqual(len(self.win.docs), 3)
        self.assertEqual(self.win.doc_index, 2)
        self.assertTrue(close_to(self.colour(), GREEN))
        doc = self.win.docs[0]
        self.assertTrue(doc["dirty"] and doc["unloaded"] and doc["path"] == red)
        self.assertEqual(doc["project"]["params"]["filter_speckle"], 8)
        self.win.switch_doc(1)  # weitere Wechsel: der Stand darf dabei nicht überschrieben werden
        self.idle()
        self.assertTrue(close_to(self.colour(), BLUE))
        self.assertTrue(self.win.docs[0]["dirty"] and self.win.docs[0]["path"] == red)
        self.assertEqual(self.win.docs[0]["project"]["params"]["filter_speckle"], 8)
        with open(red, "wb") as fh:  # Datei liegt wieder da
            fh.write(original)
        self.win.switch_doc(0)
        self.idle()
        self.assertEqual(self.win.path, red)
        self.assertTrue(self.win.dirty)
        self.assertEqual(self.win.params()["filter_speckle"], 8)
        self.assertNotIn("unloaded", self.win.docs[0])

    def test_corrupted_source_does_not_matter_for_an_open_tab(self):
        """Quelldatei wird beschädigt, während der Tab im Hintergrund liegt: Er arbeitet mit seiner Kopie."""
        red = self.image("rot.png", RED)
        self.open(red)
        self.win.controls["filter_speckle"].set_value(8)
        self.win.on_param_changed()
        self.idle()
        self.open(self.image("blau.png", BLUE))
        with open(red, "wb") as fh:
            fh.write(b"kein Bild mehr")
        self.win.switch_doc(0)
        self.idle()
        self.assertEqual(self.win.path, red)
        self.assertTrue(close_to(self.colour(), RED))
        self.assertEqual(self.win.params()["filter_speckle"], 8)
        self.open(self.image("gruen.png", GREEN))
        self.assertEqual(len(self.win.docs), 3)
        self.win.switch_doc(0)
        self.idle()
        self.assertTrue(close_to(self.colour(), RED))
        self.assertEqual(self.win.params()["filter_speckle"], 8)
        self.assertEqual(self.warnings, [])

    # --- Quelldatei von außen verändert
    def test_project_contains_the_image_that_was_opened(self):
        """Der gemeldete Ablauf: 500 × 300 geöffnet, Datei durch 42 × 42 ersetzt, Projekt gespeichert."""
        path = os.path.join(self.dir, "bild.png")
        common.shapes().save(path)
        self.open(path)
        self.assertEqual(self.win.source.size, (500, 300))
        Image.new("RGB", (42, 42), "blue").save(path)
        target = os.path.join(self.dir, "p.svgtrace")
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.assertTrue(self.win.save_project())
        with zipfile.ZipFile(target) as z:
            self.assertEqual(Image.open(io.BytesIO(z.read("image.png"))).size, (500, 300))
        os.remove(path)  # … und ganz ohne Quelldatei
        self.win.dirty = True
        self.assertTrue(self.win.save_project())
        self.assertEqual(self.warnings, [])
        with zipfile.ZipFile(target) as z:
            self.assertEqual(Image.open(io.BytesIO(z.read("image.png"))).size, (500, 300))
        self.win.close_image()
        self.open(target)
        self.assertEqual(self.win.source.size, (500, 300))

    def test_trace_keeps_using_the_opened_image(self):
        """Auch ein neu gestarteter Trace-Prozess darf nicht die veränderte Datei von der Platte lesen."""
        path = self.image("bild.png", RED)
        self.open(path)
        square(path, GREEN)
        self.win.client._kill()
        self.win.client._spawn()
        self.win.controls["filter_speckle"].set_value(7)
        self.win.on_param_changed()
        self.idle()
        self.assertTrue(close_to(self.colour(), RED), self.colour())
        target = os.path.join(self.dir, "aus.svg")
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.win.save_svg(False)
        with open(target, encoding="utf-8") as fh:
            self.assertIn(self.colour().lower(), fh.read().lower())

    # --- Export nur mit aktuellem Ergebnis
    def exported(self, name: str) -> str:
        target = os.path.join(self.dir, name)
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.win.save_svg(False)
        with open(target, encoding="utf-8") as fh:
            return fh.read().lower()

    def test_export_waits_for_the_current_result(self):
        self.open(self.image("rot.png", RED))
        red = self.colour().lower()
        self.assertIn(red, self.exported("farbe.svg"))
        # Regler ändern und sofort exportieren – der neue Trace ist noch nicht einmal gestartet
        self.win.controls["clustering"].set_value("bw")
        self.win.on_param_changed()
        self.assertFalse(self.win.is_fresh())
        text = self.exported("sw.svg")
        self.assertTrue(self.win.is_fresh())
        self.assertNotIn(red, text)
        self.assertIn("#000000", text)
        with open(os.path.join(self.dir, "sw.config.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["params"]["clustering"], "bw")

    def test_export_with_live_trace_off(self):
        self.open(self.image("rot.png", RED))
        red = self.colour().lower()
        self.win.live_check.setChecked(False)
        try:
            self.win.controls["clustering"].set_value("bw")
            self.win.on_param_changed()
            self.app.processEvents()
            self.assertTrue(self.win.stale)
            self.assertTrue(close_to(self.colour(), RED))  # angezeigt wird noch das alte Ergebnis
            for save, name in ((self.win.save_dxf, "a.dxf"), (self.win.save_lightburn, "a.lbrn2")):
                self.win.controls["clustering"].set_value("color" if name.endswith("lbrn2") else "bw")
                self.win.on_param_changed()
                target = os.path.join(self.dir, name)
                QFileDialog.getSaveFileName = staticmethod(lambda *a, t=target, **k: (t, ""))
                save()
                self.assertTrue(self.win.is_fresh(), name)
                self.assertTrue(self.win.last_verify["ok"], self.win.last_verify)
            self.win.controls["clustering"].set_value("bw")
            self.win.on_param_changed()
            self.assertNotIn(red, self.exported("b.svg"))
        finally:
            self.win.live_check.setChecked(True)

    def test_export_after_image_edit_and_undo(self):
        self.open(self.image("rot.png", RED))
        self.win.add_op(("flip", "h"))
        self.assertFalse(self.win.is_fresh())
        self.exported("gespiegelt.svg")
        self.assertTrue(self.win.is_fresh())
        self.win.undo()
        self.assertFalse(self.win.is_fresh())
        self.exported("zurueck.svg")
        self.assertTrue(self.win.is_fresh())

    def test_plain_export_counts_as_saved_only_when_complete(self):
        self.open(self.image("rot.png", RED))
        self.win.controls["filter_speckle"].set_value(9)
        self.win.on_param_changed()
        self.exported("a.svg")
        self.assertFalse(self.win.dirty)  # Regler stehen in der Konfigurationsdatei
        self.win.save_version("V1")
        self.exported("a.svg")
        self.assertTrue(self.win.dirty)   # Versionen stehen nur in der Projektdatei

    def test_export_does_not_count_as_saved_after_source_was_replaced(self):
        """Der gemeldete Ablauf: Original ersetzt, Regler geändert, SVG exportiert."""
        path = os.path.join(self.dir, "bild.png")
        common.shapes().save(path)
        self.open(path)
        Image.new("RGB", (42, 42), "blue").save(path)
        self.assertFalse(self.win.source_unchanged())
        self.win.controls["filter_speckle"].set_value(9)
        self.win.on_param_changed()
        self.exported("a.svg")
        self.assertTrue(self.win.dirty, "nach dem Export als gespeichert markiert")
        common.shapes().save(path)  # wieder derselbe Inhalt: jetzt genügt die Konfigurationsdatei
        self.assertTrue(self.win.source_unchanged())
        self.exported("a.svg")
        self.assertFalse(self.win.dirty)
        self.win.controls["filter_speckle"].set_value(5)
        self.win.on_param_changed()
        os.remove(path)
        self.exported("a.svg")
        self.assertTrue(self.win.dirty)

    def test_replaced_source_with_same_size_and_time_is_noticed(self):
        """Gleiche Dateigröße, wiederhergestellte Änderungszeit: nur der Inhalt verrät den Tausch."""
        path = os.path.join(self.dir, "rot.png")
        Image.new("RGB", (64, 64), (255, 0, 0)).save(path, compress_level=0)
        self.open(path)
        before = os.stat(path)
        self.exported("a.svg")
        self.assertFalse(self.win.dirty)
        self.assertTrue(self.win.source_unchanged())  # der Vergleich davor darf nichts „merken“
        Image.new("RGB", (64, 64), (0, 0, 255)).save(path, compress_level=0)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = os.stat(path)
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertFalse(self.win.source_unchanged())
        self.win.controls["filter_speckle"].set_value(9)
        self.win.on_param_changed()
        self.exported("a.svg")
        self.assertTrue(self.win.dirty, "nach dem Export als gespeichert markiert")

    # --- Speicherorte
    def svg_file(self) -> str:
        path = os.path.join(self.dir, "zeichnung.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="50mm" viewBox="0 0 80 50">'
                     '<rect x="10" y="10" width="40" height="20" fill="#cc0000"/></svg>')
        return path

    def test_imported_svg_suggests_its_own_folder(self):
        path = self.svg_file()
        self.open(path)
        self.assertTrue(engine.is_scratch(self.win.path))  # intern liegt ein Bild im Zwischenordner
        self.assertEqual(self.win._stem(), os.path.splitext(path)[0])
        scratch = os.path.dirname(self.win.path)
        self.win.close_image()
        self.assertFalse(os.path.exists(scratch))  # … der mit dem Dokument verschwindet

    def test_saving_into_the_scratch_folder_is_refused(self):
        self.open(self.svg_file())
        scratch = os.path.dirname(self.win.path)
        before = sorted(os.listdir(scratch))
        for save, name in ((lambda: self.win.save_svg(False), "x.svg"), (self.win.save_dxf, "x.dxf"),
                           (self.win.save_lightburn, "x.lbrn2"), (self.win.save_project, "x.svgtrace")):
            with self.subTest(name):
                self.warnings.clear()
                QFileDialog.getSaveFileName = staticmethod(lambda *a, n=name, **k: (os.path.join(scratch, n), ""))
                save()
                self.assertEqual(len(self.warnings), 1)
                self.assertIn("Zwischenordner", self.warnings[0])
                self.assertEqual(sorted(os.listdir(scratch)), before)
        self.assertIsNone(self.win.project_path)

    def test_project_of_imported_svg_survives_closing(self):
        self.open(self.svg_file())
        target = self.win._stem() + ".svgtrace"
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.assertTrue(self.win.save_project())
        self.win.close_image()
        self.assertTrue(os.path.isfile(target))
        self.open(target)
        self.assertIsNotNone(self.win.imported)
        self.assertEqual(self.win.project_path, target)
        self.assertEqual(self.warnings, [])

    # --- Projektdatei
    def test_project_round_trip(self):
        self.open(self.image("rot.png", RED))
        win = self.win
        win.controls["filter_speckle"].set_value(6)
        win.on_param_changed()
        self.idle()
        k, mm = win._units()
        win.add_element("#00FF00", "M10,10L60,10L60,40L10,40Z")
        win.add_element("#0000FF", "M5,5L90,5", True)
        win.rotate_selection(30)
        win.canvas.guides.append(["h", 20.0])
        win.add_region(20, 20, 80, 70)
        win.save_version("Stand A")
        state = (json.dumps(win._project_dict(), sort_keys=True))
        target = os.path.join(self.dir, "projekt.svgtrace")
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        self.assertTrue(win.save_project())
        self.assertFalse(win.dirty)
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".tmp")], [])
        with zipfile.ZipFile(target) as z:
            self.assertIn("project.json", z.namelist())
        win.close_image()
        self.open(target)
        self.assertFalse(win.dirty)
        self.assertEqual(win.project_path, target)
        again = win._project_dict()
        before = json.loads(state)
        for key in ("params", "ops", "hidden", "recolor", "regions", "guides", "versions", "layer_order"):
            self.assertEqual(json.loads(json.dumps(again[key])), before[key], key)
        self.assertEqual(again["edits"]["added"], before["edits"]["added"])
        self.assertEqual(self.win._stem(), os.path.splitext(target)[0])

    # --- automatische Sicherung
    def test_autosave_and_recovery(self):
        data = os.path.join(self.dir, "daten")
        win = self.win
        win.data_dir = data
        red = self.image("rot.png", RED)
        self.open(red)
        win.autosave()
        backups = lambda: [n for n in os.listdir(data) if n.endswith(".svgtrace")] if os.path.isdir(data) else []
        self.assertEqual(backups(), [], "ohne Änderungen wird nichts gesichert")
        win.controls["filter_speckle"].set_value(13)
        win.on_param_changed()
        self.idle()
        win.add_element("#00FF00", "M10,10L60,10L60,40L10,40Z")
        win.autosave()
        saved = backups()
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0].startswith("autosave-"))
        # „Absturz“: ein zweites Fenster findet die Sicherung und stellt sie her
        other = gui.MainWindow()
        try:
            other.show()
            other.data_dir = data
            other._ask_recovery = lambda name, when: "restore"
            self.assertTrue(other.offer_recovery())
            self.idle(other)
            self.assertEqual(other.params()["filter_speckle"], 13)
            self.assertEqual(len(other.edits["added"]), 1)
            self.assertTrue(other.dirty)
            self.assertIn("wiederhergestellt", other.windowTitle())
            self.assertTrue(close_to(main_colour(other.result), RED))
            self.assertFalse(engine.is_scratch(other._stem()), other._stem())
        finally:
            self.shut(other)

    def test_autosave_survives_start_with_a_file(self):
        """Start über eine Datei: Die Sicherung wird angeboten, „später“ hebt sie auf."""
        data = os.path.join(self.dir, "daten")
        win = self.win
        win.data_dir = data
        self.open(self.image("rot.png", RED))
        win.controls["filter_speckle"].set_value(5)
        win.on_param_changed()
        self.idle()
        win.autosave()
        other = gui.MainWindow()
        try:
            other.show()
            other.data_dir = data
            other._ask_recovery = lambda name, when: "later"
            self.assertFalse(other.offer_recovery())
            self.open(self.image("blau.png", BLUE), other)
            kept = [n for n in os.listdir(data) if n.startswith("aufgehoben-")]
            self.assertEqual([n for n in os.listdir(data) if n.startswith("autosave-")], [])
            self.assertEqual(len(kept), 1)
        finally:
            self.shut(other)
        self.assertTrue(any(n.startswith("aufgehoben-") for n in os.listdir(data)))

    def backup(self, data_dir: str, name: str, project, image: bytes | None = b"kein Bild", inner="image.png"):
        os.makedirs(data_dir, exist_ok=True)
        with zipfile.ZipFile(os.path.join(data_dir, name), "w") as z:
            z.writestr("project.json", json.dumps(project))
            if image is not None:
                z.writestr(inner, image)

    def png(self, color=RED) -> bytes:
        buf = io.BytesIO()
        im = Image.new("RGB", (240, 180), "white")
        ImageDraw.Draw(im).rectangle((60, 40, 180, 140), fill=color)
        im.save(buf, "PNG")
        return buf.getvalue()

    def test_failed_recovery_leaves_the_active_document_alone(self):
        """Der gemeldete Fehler: Titel und „ungespeichert“ änderten sich trotz Fehlschlag."""
        data = os.path.join(self.dir, "daten")
        self.backup(data, "autosave-aaaaaaaaaa.svgtrace",
                    {"version": 2, "image": "image.png", "params": dict(engine.DEFAULTS), "origin": "/x/broken.png"})
        win = self.win
        self.open(self.image("farben.png", RED))
        title, stamp, steps = win.windowTitle(), win.load_stamp, len(win.history)
        self.assertFalse(win.dirty)
        win.data_dir = data
        win._ask_recovery = lambda name, when: "restore"
        self.assertFalse(win.offer_recovery())
        self.app.processEvents()
        self.assertEqual(win.windowTitle(), title)
        self.assertFalse(win.dirty)
        self.assertEqual((win.load_stamp, len(win.history), len(win.docs)), (stamp, steps, 1))
        self.assertTrue(win.path.endswith("farben.png"))
        self.assertTrue(close_to(self.colour(), RED))
        self.assertEqual(len([n for n in os.listdir(data) if n.startswith("beschaedigt-")]), 1)
        win.data_dir = None

    def test_invalid_project_metadata_does_not_stop_recovery(self):
        """Gültiges JSON mit falschem Aufbau – die übrigen Sicherungen werden trotzdem wiederhergestellt."""
        data = os.path.join(self.dir, "daten")
        good = {"version": 2, "image": "image.png", "params": {**engine.DEFAULTS, "filter_speckle": 11},
                "origin": os.path.join(self.dir, "gut.png")}
        bad = {"a-liste": ["image.png"], "b-zahl": 7, "c-text": "x", "d-null": None,
               "e-bild": {"image": 5}, "f-params": {"image": "image.png", "params": [1, 2]},
               "g-edits": {"image": "image.png", "edits": {"deleted": ["x"]}},
               "h-moved": {"image": "image.png", "edits": {"moved": {"1": "weit"}}},
               "i-regions": {"image": "image.png", "regions": [[1, 2]]},
               "j-typ": {"image": "image.png", "params": {"filter_speckle": "viel"}},
               "k-ops": {"image": "image.png", "ops": [["crop", "x"]]},
               "l-guides": {"image": "image.png", "guides": [["q", 1]]}}
        for key, project in bad.items():
            self.backup(data, f"autosave-{key}.svgtrace", project, self.png())
        self.backup(data, "autosave-m-gut.svgtrace", good, self.png(BLUE))
        self.backup(data, "autosave-z-gut.svgtrace", {**good, "params": {**engine.DEFAULTS, "filter_speckle": 12}},
                    self.png(GREEN))
        other = gui.MainWindow()
        try:
            other.show()
            other.data_dir = data
            other._ask_recovery = lambda name, when: "restore"
            self.assertTrue(other.offer_recovery())  # kein unbehandelter Fehler
            self.idle(other)
            self.assertEqual(len(other.docs), 2)
            self.assertEqual(other.params()["filter_speckle"], 12)
            self.assertTrue(close_to(main_colour(other.result), GREEN))
            other.switch_doc(0)
            self.idle(other)
            self.assertEqual(other.params()["filter_speckle"], 11)
            self.assertTrue(close_to(main_colour(other.result), BLUE))
            names = os.listdir(data)
            self.assertEqual(len([n for n in names if n.startswith("beschaedigt-")]), len(bad), names)
            self.assertEqual(len(other.set_aside), len(bad))
        finally:
            self.shut(other)

    def test_incomplete_step_in_backup_changes_nothing(self):
        """Der gemeldete Fall: {"image": "bad.png", "ops": [["crop", 2]]} in einer Sicherung."""
        win = self.win
        self.open(self.image("farben.png", RED))
        title, result, stamp = win.windowTitle(), win.result, win.load_stamp
        data = os.path.join(self.dir, "daten")
        cases = {"a": [["crop", 2]], "b": [["crop", 5000, 5000, 6000, 6000]], "c": [["wand", 9000, 3, 30, True, False]]}
        for key, ops in cases.items():
            self.backup(data, f"autosave-{key}.svgtrace", {"image": "bad.png", "ops": ops}, self.png(BLUE),
                        inner="bad.png")
        win.data_dir = data
        win._ask_recovery = lambda name, when: "restore"
        win.offer_recovery()
        self.idle(win)
        self.assertEqual(len(win.docs), 1)
        self.assertEqual(win.windowTitle(), title)
        self.assertFalse(win.dirty)
        self.assertIs(win.result, result)
        self.assertEqual(win.load_stamp, stamp)
        names = os.listdir(data)
        self.assertEqual(len([n for n in names if n.startswith("beschaedigt-")]), len(cases), names)

    def test_versions_without_name_or_time_can_be_shown_and_restored(self):
        win = self.win
        state = win._snap_json(win.snapshot())
        versions = [{"name": "Erste", "state": state}, {"time": "12:34", "state": state},
                    {"state": state}]
        self.backup(self.dir, "alt.svgtrace", {"image": "image.png", "versions": versions}, self.png())
        self.open(os.path.join(self.dir, "alt.svgtrace"))
        dialog = gui_more.VersionsDialog(win)
        try:
            labels = [dialog.list.item(i).text() for i in range(3)]
            self.assertIn("Unbenannte Version", labels[0])
            self.assertIn("Zeit unbekannt", labels[0])
            self.assertIn("12:34", labels[1])
            self.assertIn("Erste", labels[2])
            self.assertTrue(win.restore_version(2))
            self.assertEqual(self.warnings, [])
        finally:
            dialog.close()

    def test_broken_saved_version_never_reaches_the_document(self):
        """Der gemeldete Ablauf: beschädigte Version öffnen, wiederherstellen, speichern, wieder öffnen."""
        win = self.win
        self.open(self.image("farben.png", RED))
        good_state = win._snap_json(win.snapshot())
        broken = [{"ops": [["crop", 2]]}, {"ops": [["crop", 5000, 5000, 6000, 6000]]}, {"params": {"scale": "x"}},
                  {"moved": {"1": [1]}}, {"deleted": "alle"}, {"regions": [[1, 2]]}, None, []]
        # 1. Ein Projekt mit einer solchen Version wird gar nicht erst geöffnet.
        for n, part in enumerate(broken):
            state = {**good_state, **part} if isinstance(part, dict) else part
            with self.subTest(open=n):
                self.warnings.clear()
                name = f"version{n}.svgtrace"
                self.backup(self.dir, name, {"image": "image.png",
                                             "versions": [{"name": "V", "time": "", "state": state}]}, self.png())
                win.open_path(os.path.join(self.dir, name))
                self.app.processEvents()
                self.assertEqual(len(self.warnings), 1)
                self.assertEqual((len(win.docs), win.dirty), (1, False))
        # 2. Gerät sie trotzdem ins Dokument, ändert das Wiederherstellen nichts.
        target = os.path.join(self.dir, "stand.svgtrace")
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, ""))
        win.save_version("gut")
        self.assertTrue(win.save_project())
        with open(target, "rb") as fh:
            saved = fh.read()
        for n, part in enumerate(broken):
            state = {**good_state, **part} if isinstance(part, dict) else part
            with self.subTest(restore=n):
                self.warnings.clear()
                before = (win.snapshot(), list(win.ops), len(win.history), win.dirty)
                win.versions.append({"name": "kaputt", "time": "", "state": state})
                self.assertFalse(win.restore_version(len(win.versions) - 1))
                self.assertEqual(len(self.warnings), 1)
                self.assertIn("nicht wiederhergestellt", self.warnings[0])
                self.assertEqual((win.snapshot(), list(win.ops), len(win.history), win.dirty), before)
                # 3. Speichern wird abgelehnt; die vorhandene Projektdatei bleibt, wie sie war.
                self.warnings.clear()
                self.assertFalse(win.save_project())
                self.assertEqual(len(self.warnings), 1)
                with open(target, "rb") as fh:
                    self.assertEqual(fh.read(), saved)
                win.versions.pop()
        self.assertTrue(win.restore_version(0))
        # 4. Auch ein ungültiger Schritt im aktiven Dokument wird nie geschrieben.
        win.ops = [["crop", 2]]
        self.warnings.clear()
        self.assertFalse(win.save_project())
        self.assertEqual(len(self.warnings), 1)
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), saved)
        win.ops = []
        self.assertTrue(win.save_project())
        self.warnings.clear()
        stamp = win.load_stamp
        self.assertTrue(win.close_image())
        self.open(target)
        self.assertGreater(win.load_stamp, stamp)
        self.assertEqual(win.project_path, target)
        self.assertEqual(self.warnings, [])
        self.assertEqual(len(win.versions), 1)

    def test_opening_a_broken_project_changes_nothing(self):
        win = self.win
        self.open(self.image("farben.png", RED))
        title = win.windowTitle()
        cases = {"liste.svgtrace": (["x"], self.png()), "bild.svgtrace": ({"image": "image.png"}, b"kaputt"),
                 "ohne.svgtrace": ({"image": "image.png"}, None)}
        for name, (project, image) in cases.items():
            with self.subTest(name):
                self.warnings.clear()
                self.backup(self.dir, name, project, image)
                win.open_path(os.path.join(self.dir, name))
                self.app.processEvents()
                self.assertEqual(len(self.warnings), 1)
                self.assertIn("konnte nicht geladen werden", self.warnings[0])
                self.assertEqual((win.windowTitle(), win.dirty, len(win.docs)), (title, False, 1))
        with open(os.path.join(self.dir, "muell.svgtrace"), "wb") as fh:
            fh.write(b"kein zip")
        self.warnings.clear()
        win.open_path(os.path.join(self.dir, "muell.svgtrace"))
        self.assertEqual(len(self.warnings), 1)
        self.assertEqual((win.windowTitle(), win.dirty, len(win.docs)), (title, False, 1))

    def test_failed_recovery_keeps_the_backup(self):
        """Der gemeldete Fehler: Eine beschädigte Sicherung wurde nach dem Fehlversuch gelöscht."""
        data = os.path.join(self.dir, "daten")
        os.makedirs(data)
        # 1: gar kein ZIP mehr   2: ZIP in Ordnung, aber das Bild darin fehlt   3: Bild darin unlesbar
        with open(os.path.join(data, "autosave-aaaaaaaaaa.svgtrace"), "wb") as fh:
            fh.write(b"PK\x03\x04 abgeschnitten")
        project = {"version": 2, "image": "image.png", "params": dict(engine.DEFAULTS), "origin": "/x/bild.png"}
        with zipfile.ZipFile(os.path.join(data, "autosave-bbbbbbbbbb.svgtrace"), "w") as z:
            z.writestr("project.json", json.dumps(project))
        with zipfile.ZipFile(os.path.join(data, "autosave-cccccccccc.svgtrace"), "w") as z:
            z.writestr("project.json", json.dumps(project))
            z.writestr("image.png", b"kein Bild")
        sizes = sorted(os.path.getsize(os.path.join(data, n)) for n in os.listdir(data))
        other = gui.MainWindow()
        try:
            other.show()
            other.data_dir = data
            other._ask_recovery = lambda name, when: "restore"
            self.assertFalse(other.offer_recovery())
            names = sorted(os.listdir(data))
            self.assertEqual(len(names), 3, names)
            self.assertTrue(all(n.startswith("beschaedigt-") for n in names), names)
            self.assertEqual(sorted(os.path.getsize(os.path.join(data, n)) for n in names), sizes)
            self.assertEqual(len(other.set_aside), 3)
            self.assertIn("aufbewahrt", other.statusBar().currentMessage())
            # beim nächsten Start: nicht erneut anbieten, aber auch dann nicht löschen
            self.assertFalse(other.offer_recovery())
            self.assertEqual(sorted(os.listdir(data)), names)
        finally:
            self.shut(other)
        self.assertEqual(len(os.listdir(data)), 3)


class ProjectValidation(unittest.TestCase):
    def test_accepts_what_the_app_writes(self):
        full = {"version": 2, "image": "image.png", "source_name": "a.png", "params": dict(engine.DEFAULTS),
                "ops": [["flip", "h"], ["crop", 1, 2, 30, 40], ["rot", 270], ["erase", 4.5, [[1, 2], [3.5, 4]]],
                        ["restore", 2, [[1, 2]]], ["wand", 3, 4, 30, True, False],
                        ["persp", 0, 0, 90.5, 2, 88, 70, 1, 66, 100, 80]], "hidden": ["#FFFFFF"], "recolor": {"#000000": "#111111"},
                "edits": {"deleted": [1, 2], "moved": {"3": [1.5, -2]}, "colored": {"4": "#FF0000"},
                          "paths": {"5": "M0,0L1,1Z"}, "added": [["#00FF00", "M0,0L1,1Z"], ["#0000FF", "M0,0L5,5", "line"]],
                          "sig": "abc", "ref": {"3": ["#000000", [1, 2, 3, 4]]}},
                "regions": [[[1, 2, 3, 4], {"filter_speckle": 3}]], "layer_order": ["#000000"], "locked": [],
                "groups": {}, "guides": [["h", 10.5], ["v", 3]], "material": "", "versions": [], "origin": ""}
        self.assertIs(engine.check_project(full), full)
        self.assertEqual(engine.check_project({"image": "image.jpg"})["image"], "image.jpg")

    def test_rejects_wrong_shapes(self):
        ok = {"image": "image.png"}
        for bad in ([], "text", 3, None, {}, {"image": ""}, {"image": ["a"]}, {**ok, "params": []},
                    {**ok, "params": {"scale": "groß"}}, {**ok, "params": {"bg_remove": 1}},
                    {**ok, "hidden": "#FFF"}, {**ok, "hidden": [1]}, {**ok, "recolor": {"#000": 1}},
                    {**ok, "edits": []}, {**ok, "edits": {"deleted": [-1]}}, {**ok, "edits": {"deleted": [1.5]}},
                    {**ok, "edits": {"moved": {"1": [1]}}}, {**ok, "edits": {"added": [["#000"]]}},
                    {**ok, "edits": {"added": "x"}}, {**ok, "edits": {"ref": {"1": [1, 2, 3]}}},
                    {**ok, "regions": [[[1, 2, 3], {}]]}, {**ok, "guides": [["h", "x"]]},
                    {**ok, "guides": [["h", float("nan")]]}, {**ok, "versions": {}}, {**ok, "origin": 5},
                    {**ok, "ops": [["unbekannt"]]}, {**ok, "ops": [["crop", 2]]}, {**ok, "ops": [["crop"]]},
                    {**ok, "ops": [["crop", 1, 2, 3, 4, 5]]}, {**ok, "ops": [["crop", 1, 2, "3", 4]]},
                    {**ok, "ops": [["crop", 5, 5, 5, 9]]}, {**ok, "ops": [["crop", -1, 0, 5, 9]]},
                    {**ok, "ops": [["crop", 1, 2, True, 4]]}, {**ok, "ops": [["rot"]]}, {**ok, "ops": [["rot", 90, 1]]},
                    {**ok, "ops": [["rot", 45]]}, {**ok, "ops": [["flip", "h", "v"]]}, {**ok, "ops": [["flip", "x"]]},
                    {**ok, "ops": [["erase", 4]]}, {**ok, "ops": [["erase", 4, []]]},
                    {**ok, "ops": [["erase", 0, [[1, 2]]]]}, {**ok, "ops": [["erase", 4, [[1]]]]},
                    {**ok, "ops": [["restore", 4, [[1, "2"]]]]}, {**ok, "ops": [["erase", 4, [[1, 2]], 9]]},
                    {**ok, "ops": [["wand", 1, 2, 30]]}, {**ok, "ops": [["wand", 1, 2, 30, 1, 0]]},
                    {**ok, "ops": [["wand", 1, 2, 300, True, False]]},
                    {**ok, "ops": [["persp", 0, 0, 9, 0, 9, 9, 0, 9, 10]]},
                    {**ok, "ops": [["persp", 0, 0, 9, 0, 9, 9, 0, 9, 0, 10]]},
                    {**ok, "ops": [[]]}, {**ok, "ops": ["crop"]}, {**ok, "ops": [[5, 1]]}):
            with self.subTest(repr(bad)[:60]):
                with self.assertRaises(ValueError):
                    engine.check_project(bad)


    def test_steps_must_fit_the_image(self):
        image = Image.new("RGB", (100, 60))
        engine.check_ops_apply(image, [["rot", 90], ["crop", 10, 10, 60, 100], ["wand", 49, 89, 30, True, False]])
        for bad in ([["crop", 100, 0, 200, 60]], [["crop", 0, 70, 50, 90]], [["rot", 90], ["wand", 80, 5, 30, True, False]],
                    [["crop", 0, 0, 10, 10], ["crop", 20, 20, 30, 30]], [["persp", 0, 0, 0, 0, 0, 0, 0, 0, 50, 50]]):
            with self.subTest(repr(bad)):
                with self.assertRaises(ValueError):
                    engine.check_ops_apply(image, bad)

    def test_same_file_reads_the_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = os.path.join(tmp, "a"), os.path.join(tmp, "b")
            for path, byte in ((a, b"x"), (b, b"x")):
                with open(path, "wb") as fh:
                    fh.write(byte * 3_000_000)
            self.assertTrue(engine.same_file(a, b))
            stat = os.stat(b)
            with open(b, "r+b") as fh:
                fh.seek(2_999_999)
                fh.write(b"y")
            os.utime(b, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertFalse(engine.same_file(a, b))
            self.assertFalse(engine.same_file(a, os.path.join(tmp, "fehlt")))


class AtomicWrites(unittest.TestCase):
    def test_failed_write_keeps_the_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "datei.svg")
            with engine.atomic(path) as fh:
                fh.write("alt")
            with self.assertRaises(RuntimeError):
                with engine.atomic(path) as fh:
                    fh.write("halb geschrie")
                    raise RuntimeError("Platte voll")
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "alt")
            self.assertEqual(os.listdir(tmp), ["datei.svg"])
            with engine.atomic(path) as fh:
                fh.write("neu")
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "neu")
            self.assertEqual(os.listdir(tmp), ["datei.svg"])

    def test_scratch_detection(self):
        with tempfile.TemporaryDirectory(prefix="svgtracer-") as scratch, tempfile.TemporaryDirectory() as other:
            self.assertTrue(engine.is_scratch(os.path.join(scratch, "a.svg")))
            self.assertTrue(engine.is_scratch(os.path.join(scratch, "unter", "a.svg")))
            self.assertFalse(engine.is_scratch(os.path.join(other, "a.svg")))
            self.assertFalse(engine.is_scratch(os.path.expanduser("~/Documents/svgtracer-x/a.svg")))


if __name__ == "__main__":
    unittest.main()
