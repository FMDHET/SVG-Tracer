"""Regressionstest für die Exportwege der Oberfläche (ohne sichtbares Fenster): SVG, Konturen-SVG,
DXF, LightBurn, Farben einzeln und Stapelverarbeitung – jeweils mit der eingebauten Exportprüfung."""
from __future__ import annotations

import glob
import os
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import common  # noqa: E402  (setzt den Suchpfad)

from PySide6.QtWidgets import QFileDialog, QMessageBox  # noqa: E402

import gui  # noqa: E402


class GuiExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = cls.tmp.name
        common.colours().save(os.path.join(cls.dir, "farben.png"))
        common.shapes().save(os.path.join(cls.dir, "formen.png"))
        cls.app = gui.QApplication.instance() or gui.App([])
        cls.win = gui.MainWindow()
        cls.keep = {k: cls.win.settings.value(k) for k in ("last_dir", "recent")}
        cls.warnings = []
        cls._warning, cls._info = QMessageBox.warning, QMessageBox.information
        QMessageBox.warning = staticmethod(lambda *a, **k: cls.warnings.append(a[2] if len(a) > 2 else ""))
        QMessageBox.information = staticmethod(lambda *a, **k: None)
        cls.win.show()
        cls.win.a_config.setChecked(True)
        cls.win.a_verify.setChecked(True)
        cls.win.controls["bg_remove"].set_value(True)
        cls.win.controls["cut_enable"].set_value(True)
        cls.win.open_path(os.path.join(cls.dir, "farben.png"))
        cls.wait(lambda: cls.win.result is not None and not cls.win.client.busy and not cls.win.debounce.isActive())

    @classmethod
    def tearDownClass(cls):
        QMessageBox.warning, QMessageBox.information = cls._warning, cls._info
        for key, value in cls.keep.items():
            cls.win.settings.setValue(key, value) if value is not None else cls.win.settings.remove(key)
        for doc in cls.win.docs:
            doc["dirty"] = False
        cls.win.dirty = False
        cls.win.close()
        cls.app.processEvents()
        cls.tmp.cleanup()

    @classmethod
    def wait(cls, cond, seconds=120):
        end = time.time() + seconds
        while not cond() and time.time() < end:
            cls.app.processEvents()
            time.sleep(0.01)
        assert cond(), "Zeitüberschreitung"

    def target(self, name: str) -> str:
        path = os.path.join(self.dir, name)
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (path, ""))
        return path

    def verified(self, path: str):
        self.assertTrue(os.path.getsize(path) > 0)
        self.assertTrue(self.win.last_verify and self.win.last_verify["ok"], self.win.last_verify)
        self.assertIn("geprüft ✓", self.win.statusBar().currentMessage())
        self.assertEqual(self.warnings, [])

    def test_1_result_has_cut_contour(self):
        self.assertTrue(self.win.result.cut)
        self.assertGreaterEqual(len(self.win.result.paths), 3)

    def test_2_svg(self):
        path = self.target("aus.svg")
        self.win.save_svg(False)
        self.verified(path)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "aus.config.json")))

    def test_3_svg_outline(self):
        path = self.target("aus_konturen.svg")
        self.win.save_svg(True)
        self.verified(path)

    def test_4_dxf(self):
        path = self.target("aus.dxf")
        self.win.save_dxf()
        self.verified(path)

    def test_5_lightburn(self):
        path = self.target("aus.lbrn2")
        self.win.save_lightburn()
        self.verified(path)

    def test_6_colour_layers(self):
        folder = os.path.join(self.dir, "ebenen")
        os.makedirs(folder)
        QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: folder)
        self.win.export_layers()
        files = glob.glob(os.path.join(folder, "*.svg"))
        self.assertGreaterEqual(len(files), 4)  # drei Farben und die Schnittkontur
        self.assertTrue(self.win.last_verify["ok"], self.win.last_verify)
        self.assertEqual(self.win.last_verify["files"], len(files))
        self.assertIn(f"{len(files)} Dateien geprüft ✓", self.win.statusBar().currentMessage())

    def test_7_batch(self):
        out = os.path.join(self.dir, "stapel")
        os.makedirs(out)
        dialog = gui.BatchDialog(self.win)
        dialog._add([os.path.join(self.dir, "farben.png"), os.path.join(self.dir, "formen.png")])
        dialog.out_edit.setText(out)
        dialog.format.setCurrentIndex(dialog.format.findData("both"))
        dialog.start()
        self.wait(lambda: dialog.client is None)
        self.assertEqual(dialog.errors, [])
        self.assertEqual(len(dialog.written), 4)
        self.assertEqual(dialog.verified, 4)
        self.assertIn("geprüft ✓", dialog.summary)
        self.assertEqual(sorted(os.path.basename(p) for p in glob.glob(os.path.join(out, "*.config.json"))),
                         ["farben.config.json", "formen.config.json"])


if __name__ == "__main__":
    unittest.main()
