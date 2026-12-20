"""Belastungstest: sehr großes Bild und sehr viele Vektorobjekte. Misst die Zeiten der Rechenwege
und der wichtigsten Bedienschritte.  Start:  .venv/bin/python tests/stress.py [--quick]"""
from __future__ import annotations

import os
import random
import resource
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import common  # noqa: E402

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

import engine  # noqa: E402
import laser  # noqa: E402
import verify  # noqa: E402

ROWS: list = []


def timed(label: str, fn, limit: float | None = None):
    t = time.perf_counter()
    out = fn()
    dt = time.perf_counter() - t
    ROWS.append((label, dt, limit))
    print(f"  {label:<58}{dt:8.2f} s" + ("" if limit is None or dt <= limit else f"   ÜBER DEM RICHTWERT ({limit:g} s)"), flush=True)
    return out


def big_photo(w: int, h: int) -> Image.Image:
    """Fotoähnlich: Verlauf, viele farbige Flächen, leichte Unschärfe."""
    rnd = random.Random(1)
    im = Image.linear_gradient("L").resize((w, h)).convert("RGB")
    d = ImageDraw.Draw(im)
    for _ in range(1500):
        x, y, r = rnd.randrange(w), rnd.randrange(h), rnd.randrange(20, max(40, w // 25))
        d.ellipse((x - r, y - r, x + r, y + r), fill=(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    return im.filter(ImageFilter.GaussianBlur(2))


def dots(cols: int, rows: int, cell: int = 12) -> Image.Image:
    """Raster aus kleinen schwarzen Formen: ergibt cols × rows einzelne Vektorobjekte."""
    im = Image.new("RGB", (cols * cell, rows * cell), "white")
    d = ImageDraw.Draw(im)
    for r in range(rows):
        for c in range(cols):
            x, y = c * cell + 2, r * cell + 2
            (d.ellipse if (r + c) % 2 else d.rectangle)((x, y, x + cell - 5, y + cell - 5), fill="black")
    return im


def engine_part(quick: bool, folder: str):
    w, h = (4000, 3000) if quick else (9000, 6000)
    print(f"\nGroßes Bild: {w} × {h} px ({w * h / 1e6:.0f} Megapixel)")
    photo = timed("Bild erzeugen (zählt nicht)", lambda: big_photo(w, h))
    path = os.path.join(folder, "gross.png")
    photo.save(path, compress_level=1)
    timed("Bild laden", lambda: engine.load_image(path), 6)
    res = timed("Schnellvorschau-Größe: Farbe, 8 Farben", lambda: common.trace(
        photo.resize((w // 4, h // 4)), limit_colors=True, max_colors=8), 6)
    res = timed("volle Größe: Farbe, 8 Farben, Entrauschen 2", lambda: common.trace(
        photo, limit_colors=True, max_colors=8, median=2), 60)
    print(f"    -> {len(res.paths)} Pfade, {res.node_count} Knoten")
    bw = timed("volle Größe: Schwarzweiß mit Schnittkontur", lambda: common.trace(
        photo, clustering="bw", bg_remove=True, cut_enable=True), 60)
    print(f"    -> {len(bw.paths)} Pfade")
    svg = timed("SVG zusammensetzen", lambda: engine.build_svg(res), 5)
    print(f"    -> {len(svg) / 1e6:.1f} MB")

    cols, rows = (100, 60) if quick else (200, 130)
    print(f"\nViele Objekte: {cols * rows} Formen")
    res = timed("tracen (Schwarzweiß)", lambda: common.trace(dots(cols, rows), clustering="bw"), 30)
    print(f"    -> {len(res.paths)} Pfade, {res.node_count} Knoten")
    layers = timed("Laser-Ebenen berechnen", lambda: engine.laser_layers(res, 300.0), 10)
    n = sum(len(l[3]) for l in layers)
    timed(f"Schnittreihenfolge für {n} Linien", lambda: [laser.sort_lines(l[3]) for l in layers], 10)
    out = {".svg": timed("SVG", lambda: engine.build_svg(res), 5),
           ".dxf": timed("DXF mit optimierter Reihenfolge", lambda: engine.build_dxf(res, 300.0, optimize=True), 15),
           ".lbrn2": timed("LightBurn", lambda: laser.lightburn(layers), 10)}
    want = verify.expected(layers)
    for ext, text in out.items():
        target = os.path.join(folder, "viele" + ext)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(text)
        got = timed(f"Exportprüfung {ext} ({len(text) / 1e6:.1f} MB)",
                    lambda: verify.check(target, want, unit_mm=300.0 / res.trace_size[0]), 15)
        assert got["ok"], got["problems"]
    timed("Pfadprüfung (offen, doppelt, Überschneidungen)", lambda: engine.check_paths(res), 30)
    return cols, rows


def gui_part(cols: int, rows: int, folder: str):
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QMessageBox
    import gui
    print("\nOberfläche mit denselben Objekten")
    app = gui.QApplication.instance() or gui.App([])
    win = gui.MainWindow()
    keep = {k: win.settings.value(k) for k in ("last_dir", "recent")}
    QMessageBox.warning = staticmethod(lambda *a, **k: None)
    win.show()

    def idle():
        end = time.time() + 300
        while time.time() < end and (win.result is None or win.client.busy or win.debounce.isActive()):
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()

    try:
        path = os.path.join(folder, "punkte.png")
        dots(cols, rows).save(path)
        win.apply_params({**engine.DEFAULTS, "clustering": "bw", "width_mm": 300}, trace=False)
        timed("Bild öffnen bis zum fertigen Ergebnis", lambda: (win.open_path(path), idle()), 30)
        n = len(win.result.paths)
        win.set_tool("select")
        w, h = win.canvas._img_size()
        timed("erster Klick auf eine Fläche", lambda: win.pick_element(w * 0.5 + 3, h * 0.5 + 3, False), 3)
        timed("zweiter Klick", lambda: win.pick_element(w * 0.25 + 3, h * 0.25 + 3, False), 0.5)
        win.selection = set(range(n))
        timed(f"alle {n} Flächen auswählen und anzeigen", lambda: (win._update_selection(), app.processEvents()), 5)
        timed("alle um 10° drehen", lambda: (win.rotate_selection(10), app.processEvents()), 15)
        timed("Rückgängig", lambda: (win.undo(), app.processEvents()), 10)
        win.selection = set(range(0, n, 7))
        timed(f"{len(win.selection)} Flächen duplizieren", lambda: (win.duplicate_selection(), app.processEvents()), 10)
        dupes = timed("doppelte Objekte suchen", lambda: win.find_duplicates(), 20)
        print(f"    -> {len(dupes)} gefunden")
        # 3 mm Versatz sind hier genau eine Rasterzelle: fast jedes Duplikat liegt deckungsgleich auf einer Form
        assert len(dupes) >= len(win.selection) * 0.9, "deckungsgleiche Duplikate nicht erkannt"
        win.selection = set()
        before = len(win.edits["added"])
        timed("Messer quer durch alles", lambda: (win.knife_cut(0, h * 0.5 + 4, w, h * 0.5 + 4), app.processEvents()), 20)
        print(f"    -> {len(win.edits['added']) - before} neue Teile")
        assert len(win.edits["added"]) - before >= cols // 2, "das Messer hat die Reihe nicht getrennt"
        timed("Vorschau neu aufbauen", lambda: (win.refresh_svg(), app.processEvents()), 5)
        proj = os.path.join(folder, "p.svgtrace")
        timed("Projekt speichern", lambda: win._write_project(proj), 5)
        timed("automatische Sicherung (Stand merken)", lambda: win.snapshot(), 2)
    finally:
        for key, value in keep.items():
            win.settings.setValue(key, value) if value is not None else win.settings.remove(key)
        for doc in win.docs:
            doc["dirty"] = False
        win.dirty = False
        win.close()
        app.processEvents()


if __name__ == "__main__":
    quick = "--quick" in sys.argv
    with tempfile.TemporaryDirectory() as tmp:
        size = engine_part(quick, tmp)
        gui_part(*size, tmp)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
    slow = [r for r in ROWS if r[2] is not None and r[1] > r[2]]
    print(f"\nSpeicher-Höchststand dieses Prozesses: {peak:.0f} MB")
    print("Alle Schritte innerhalb der Richtwerte." if not slow
          else "Über dem Richtwert: " + ", ".join(f"{l} ({t:.1f} s)" for l, t, _ in slow))
    sys.exit(1 if slow else 0)
