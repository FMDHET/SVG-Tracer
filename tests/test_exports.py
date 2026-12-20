"""Regressionstests für alle Exportformate (ohne Oberfläche): Jede geschriebene Datei wird wieder
eingelesen und mit dem Soll verglichen. Start:  .venv/bin/python -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

import common
import engine
import laser
import svgimport
import vector
import verify

WIDTH = 100.0  # Motivbreite in mm; die Testbilder sind 500 px breit -> 5 px je mm

CASES = {
    "schwarzweiss": (common.shapes, {"clustering": "bw"}),
    "schwarzweiss_cad": (common.shapes, {"clustering": "bw", "mode": "cad"}),
    "schwarzweiss_polygon": (common.shapes, {"clustering": "bw", "mode": "polygon"}),
    "formen_erkannt": (common.shapes, {"clustering": "bw", "shapes": True}),
    "farbe_gestapelt": (common.colours, {}),
    "farbe_ausgeschnitten": (common.colours, {"hierarchical": "cutout"}),
    "farbe_hintergrund_weg": (common.colours, {"bg_remove": True}),
    "mittellinie": (common.strokes, {"clustering": "centerline"}),
    "schnittkontur": (common.shapes, {"clustering": "bw", "bg_remove": True, "cut_enable": True}),
    "schnittkontur_kerf": (common.shapes, {"clustering": "bw", "bg_remove": True, "cut_enable": True,
                                            "cut_kerf": 0.2}),
    "hochskaliert": (common.shapes, {"clustering": "bw", "scale": 200}),
}


class ExportFormats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.results = {name: common.trace(make(), width_mm=WIDTH, **params)
                       for name, (make, params) in CASES.items()}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def layers(self, res):
        return engine.laser_layers(res, WIDTH)

    def check(self, path: str, res, layers=None):
        want = verify.expected(self.layers(res) if layers is None else layers)
        got = verify.check(path, want, unit_mm=WIDTH / res.trace_size[0])
        self.assertTrue(got["ok"], f"{os.path.basename(path)}: {got['problems']}")
        return got

    def test_every_case_has_content(self):
        for name, res in self.results.items():
            with self.subTest(name):
                self.assertTrue(res.paths, "kein Pfad getract")
                self.assertEqual("schnittkontur" in name, bool(res.cut))

    def test_svg(self):
        for name, res in self.results.items():
            with self.subTest(name):
                path = self.path(name + ".svg")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(engine.build_svg(res))
                ET.parse(path)  # gültiges XML
                self.check(path, res)

    def test_svg_outline(self):
        for name, res in self.results.items():
            with self.subTest(name):
                text = engine.build_svg(res, outline=True)
                ET.fromstring(text)
                data = svgimport.load(text)
                subs = sum(len(vector.element_subs(el)) for _, el in data["paths"])
                want = verify.expected(self.layers(res))["subpaths"]
                self.assertEqual(subs, want)

    def test_dxf(self):
        for name, res in self.results.items():
            for optimize in (False, True):
                with self.subTest(name, optimize=optimize):
                    path = self.path(f"{name}_{int(optimize)}.dxf")
                    data = engine.build_dxf(res, WIDTH, optimize=optimize)
                    data.encode("ascii")  # DXF R12 verträgt nur ASCII
                    with open(path, "w", encoding="ascii") as fh:
                        fh.write(data)
                    self.check(path, res)

    def test_lightburn(self):
        for name, res in self.results.items():
            with self.subTest(name):
                path = self.path(name + ".lbrn2")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(laser.lightburn(self.layers(res)))
                got = self.check(path, res)
                self.assertEqual(got["found"]["undefined_layers"], [])

    def test_colour_layers(self):
        """„Farben einzeln exportieren“: jede Datei für sich richtig, zusammen vollständig."""
        for name, res in self.results.items():
            with self.subTest(name):
                layers = self.layers(res)
                total = 0
                for n, (color, _, _) in enumerate(engine.final_palette(res)):
                    path = self.path(f"{name}_ebene_{n}.svg")
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(engine.build_svg(res, only=color))
                    mine = [l for l in layers if l[1] == color and l[2] != "cut"]
                    total += self.check(path, res, mine)["found"]["subpaths"]
                if res.cut:
                    path = self.path(f"{name}_schnitt.svg")
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(engine.build_svg(res, only=engine.CUT_ONLY))
                    total += self.check(path, res, [l for l in layers if l[2] == "cut"])["found"]["subpaths"]
                self.assertEqual(total, verify.expected(layers)["subpaths"])

    def test_known_dimensions(self):
        """Das Rechteck ist 200 × 100 px = 40 × 20 mm – in jedem Format."""
        res = self.results["schwarzweiss"]
        rect = None
        for _, _, _, lines in self.layers(res):
            for pts, closed in lines:
                xs, ys = [x for x, _ in pts], [y for _, y in pts]
                if abs(min(xs) - 10) < 0.5 and abs(min(ys) - 10) < 0.5:
                    rect = (max(xs) - min(xs), max(ys) - min(ys))
        self.assertIsNotNone(rect, "Rechteck nicht gefunden")
        self.assertAlmostEqual(rect[0], 40.0, delta=0.4)
        self.assertAlmostEqual(rect[1], 20.0, delta=0.4)
        for ext, text in ((".svg", engine.build_svg(res)), (".dxf", engine.build_dxf(res, WIDTH)),
                          (".lbrn2", laser.lightburn(self.layers(res)))):
            path = self.path("masse" + ext)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            found = self.check(path, res)["found"]
            # Motiv reicht von x = 10 mm (Rechteck) bis 88 mm (Kreis), y = 8 mm bis 54 mm
            self.assertAlmostEqual(found["width_mm"], 78.0, delta=0.8, msg=ext)
            self.assertAlmostEqual(found["height_mm"], 46.0, delta=0.8, msg=ext)

    def test_hidden_recolor_and_edits(self):
        res = self.results["farbe_gestapelt"]
        palette = [c for c, _, _ in engine.final_palette(res)]
        self.assertGreaterEqual(len(palette), 3)
        hidden = {palette[0]}
        recolor = {palette[1]: "#123456"}
        edits = engine.new_edits()
        edits["deleted"].add(next(i for i, (c, _) in enumerate(res.paths) if c == palette[2]))
        edits["added"].append(("#00FF00", "M10,10L60,10L60,40L10,40Z"))
        edits["added"].append(("#00FF00", "M10,60L90,60", "line"))
        layers = engine.laser_layers(res, WIDTH, hidden, recolor, edits)
        names = {l[1] for l in layers}
        self.assertNotIn(palette[0], names)
        self.assertIn("#123456", names)
        self.assertIn("#00FF00", names)
        for ext, text in ((".svg", engine.build_svg(res, hidden, recolor, edits=edits)),
                          (".dxf", engine.build_dxf(res, WIDTH, hidden, recolor, edits)),
                          (".lbrn2", laser.lightburn(layers))):
            path = self.path("bearbeitet" + ext)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            got = self.check(path, res, layers)
            self.assertEqual(got["found"]["open"], 1, ext)

    def test_lightburn_keeps_cut_layer_beyond_30_layers(self):
        res = self.results["schnittkontur"]
        layers = self.layers(res)
        cut = [l for l in layers if l[2] == "cut"]
        self.assertTrue(cut)
        square = [([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)], True)]
        many = [(f"FARBE_{n:06X}", f"#{n:06X}", "fill", square) for n in range(1, 41)] + cut
        plan, merged = laser.lightburn_plan(many)
        self.assertLessEqual(len(plan), laser.LIGHTBURN_LAYERS)
        self.assertTrue(any(l[2] == "cut" for l in plan))
        self.assertGreater(merged, 0)
        path = self.path("viele.lbrn2")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(laser.lightburn(many))
        want = verify.expected(many)
        want["layers"] = len(plan)
        got = verify.check(path, want)
        self.assertTrue(got["ok"], got["problems"])

    def test_config_file(self):
        params = {**engine.DEFAULTS, "clustering": "bw", "filter_speckle": 9}
        path = engine.write_config(self.path("x.svg"), params, "/irgendwo/bild.png", {"#FFFFFF"}, {"#000000": "#111111"})
        self.assertTrue(path.endswith("x.config.json"))
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["version"], engine.VERSION)
        self.assertEqual(data["source"], "bild.png")  # nur der Dateiname, kein Pfad
        self.assertEqual(data["params"]["filter_speckle"], 9)
        self.assertEqual(set(data["params"]), set(engine.DEFAULTS))
        self.assertEqual(data["hidden"], ["#FFFFFF"])
        self.assertEqual(data["recolor"], {"#000000": "#111111"})

    def test_verify_catches_damage(self):
        res = self.results["schwarzweiss"]
        want = verify.expected(self.layers(res))
        dxf = engine.build_dxf(res, WIDTH)
        cases = {"abgeschnitten.dxf": dxf[: len(dxf) // 2], "leer.svg": "",
                 "falsche_breite.dxf": engine.build_dxf(res, WIDTH * 1.1)}
        svg = engine.build_svg(res)
        first = svg.index("<path")
        cases["pfad_fehlt.svg"] = svg[:first] + svg[svg.index(">", first) + 1:]
        for name, text in cases.items():
            with self.subTest(name):
                path = self.path(name)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                self.assertFalse(verify.check(path, want, unit_mm=WIDTH / res.trace_size[0])["ok"])


if __name__ == "__main__":
    unittest.main()
