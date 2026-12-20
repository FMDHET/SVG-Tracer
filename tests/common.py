"""Gemeinsames für die Tests: Testbilder werden gezeichnet (im Repository liegen keine Bilder),
und `trace` läuft denselben Weg wie der Trace-Prozess der App."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

from PIL import Image, ImageChops, ImageDraw  # noqa: E402

import engine  # noqa: E402


def trace(image: Image.Image, **changes) -> "engine.TraceResult":
    params = {**engine.DEFAULTS, **changes}
    base, erase = engine.apply_ops(image.convert("RGBA"), ())
    color = engine.background_color(base, params)
    img = engine.erased_image(base, erase, color)

    def mask(tolerance, connected):
        m = engine.background_mask(img, tolerance, connected, color, bool(params["bg_chroma"]),
                                   int(params["bg_smooth"]))
        return ImageChops.lighter(m, erase) if erase is not None else m

    bg = mask(params["bg_tolerance"], params["bg_connected"]) if params["bg_remove"] else None
    eff = engine.effective_params(params, img.size)
    res = engine.run_trace(img, eff, bg)
    cut_bg = mask(params["cut_tolerance"], True) if params["cut_enable"] else None
    return engine.with_cut(res, img, cut_bg, params)


def shapes(size=(500, 300)) -> Image.Image:
    """Schwarzes Rechteck (200 × 100 px), Kreis mit Loch und ein Dreieck auf Weiß."""
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    d.rectangle((50, 50, 249, 149), fill="black")
    d.ellipse((300, 40, 440, 180), fill="black")
    d.ellipse((345, 85, 395, 135), fill="white")
    d.polygon([(60, 270), (160, 180), (260, 270)], fill="black")
    return im


def colours(size=(500, 300)) -> Image.Image:
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    d.rectangle((40, 40, 200, 260), fill=(200, 30, 30))
    d.ellipse((180, 60, 380, 240), fill=(30, 60, 200))
    d.rectangle((330, 150, 470, 270), fill=(240, 200, 20))
    return im


def strokes(size=(500, 300)) -> Image.Image:
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    d.line([(40, 60), (250, 60), (250, 240)], fill="black", width=7)
    d.arc((280, 60, 460, 240), 0, 300, fill="black", width=7)
    return im
