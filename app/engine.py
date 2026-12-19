"""Bildvorbereitung, Tracing und SVG-Aufbau – ohne GUI, damit es einzeln testbar ist."""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field

import vtracer
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

import vector

Image.MAX_IMAGE_PIXELS = 200_000_000
MAX_TRACE_PIXELS = 36_000_000  # Obergrenze nach dem Hochskalieren

DEFAULTS: dict = {
    # Bildvorbereitung
    "scale": 100,
    "median": 0,
    "blur": 0.0,
    "sharpen": 0,
    "brightness": 0,
    "contrast": 0,
    "saturation": 0,
    "invert": False,
    # Hintergrund
    "bg_remove": False,
    "bg_tolerance": 14,
    "bg_connected": True,
    "bg_color": "",  # leer = Randfarbe automatisch erkennen, sonst "#RRGGBB"
    # Farben
    "clustering": "color",  # color | bw | watershed | centerline
    "color_precision": 6,
    "layer_difference": 16,
    "limit_colors": False,
    "max_colors": 12,
    "hierarchical": "stacked",  # stacked | cutout
    "bw_threshold": 128,
    "bw_adaptive": False,
    "bw_adaptive_t": 15.0,
    "watershed_detail": 128,
    "center_spur": 10,
    # Kurven
    "mode": "spline",  # spline | polygon | pixel
    "filter_speckle": 4,
    "corner_threshold": 60,
    "length_threshold": 4.0,
    "splice_threshold": 45,
    "simplify": 0.0,
    "path_precision": 2,
    "optimize": 1,
    # Laser
    "width_mm": 100,
    "laser_enable": False,
    "laser_tones": 3,
    "laser_detail": 0.4,
    "laser_smooth": 40,
    # Schnittkontur
    "cut_enable": False,
    "cut_offset": 3.0,
    "cut_close": 0.0,
    "cut_smooth": 1.0,
    "cut_tolerance": 14,
    "cut_min_area": 100,
    "cut_largest": False,
    "cut_color": "#FF0000",
    "cut_kerf": 0.0,
    "cut_kerf_inside": False,
}

PRESETS: dict[str, dict] = {
    "Standard": {},
    "Zeichnung / Comic": {
        "scale": 200, "filter_speckle": 10, "color_precision": 5,
        "layer_difference": 28, "path_precision": 1,
    },
    "Aquarell (detailreich)": {
        "scale": 200, "filter_speckle": 6, "color_precision": 7, "layer_difference": 12,
    },
    "Poster (wenige Farben)": {
        "scale": 200, "median": 1, "limit_colors": True, "max_colors": 8,
        "filter_speckle": 12, "path_precision": 1,
    },
    "Logo / Grafik": {
        "scale": 200, "limit_colors": True, "max_colors": 6, "filter_speckle": 8,
        "simplify": 0.5, "path_precision": 1,
    },
    "Strichzeichnung (S/W)": {
        "scale": 200, "clustering": "bw", "filter_speckle": 6, "path_precision": 1,
    },
    "3D-Druck / Ebenen": {
        "scale": 200, "median": 2, "limit_colors": True, "max_colors": 8,
        "hierarchical": "cutout", "filter_speckle": 24, "simplify": 1.0,
        "path_precision": 1, "bg_remove": True,
    },
    "Foto": {
        "filter_speckle": 10, "color_precision": 8, "layer_difference": 48,
        "corner_threshold": 180,
    },
    "Pixel-Art": {"mode": "pixel", "filter_speckle": 0, "path_precision": 0},
    "Mittellinie (Laser-Linien)": {
        "scale": 200, "clustering": "centerline", "simplify": 0.5, "path_precision": 2,
    },
}

# Materialvorschau: Grundfarbe des Werkstücks und Farbe der gravierten Stellen
MATERIALS: dict[str, dict] = {
    "wood": {"name": "Holz", "base": (216, 180, 130), "burn": "#3A1E0A"},
    "slate": {"name": "Schiefer", "base": (50, 54, 60), "burn": "#D4D6D9"},
    "leather": {"name": "Leder", "base": (152, 100, 60), "burn": "#2C170B"},
    "acrylic": {"name": "Acryl", "base": (206, 228, 238), "burn": "#FFFFFF"},
}

_PATH_RE = re.compile(r"<path\b[^>]*?/>")
_FILL_RE = re.compile(r'fill="(#[0-9A-Fa-f]{6})"')
_PAINT_RE = re.compile(r'(fill|stroke)="(#[0-9A-Fa-f]{6})"')
_NODE_RE = re.compile(r"[MLCQSTAHVmlcqstahv]")
_RUN_RE = re.compile(b"\xff+")


def preset_params(name: str) -> dict:
    return {**DEFAULTS, **PRESETS.get(name, {})}


def load_image(path: str) -> Image.Image:
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    return im.convert("RGBA")


# ------------------------------------------------------------ Bildbearbeitung
#
# Bearbeitungsschritte (`ops`) werden der Reihe nach auf das Originalbild angewandt:
#   ("erase", Radius, Punkte)  ("restore", Radius, Punkte)   Pinsel in Bildpixeln
#   ("wand", x, y, Toleranz, zusammenhängend, wiederherstellen)
#   ("rot", 90|180|270)  ("flip", "h"|"v")  ("crop", x0, y0, x1, y1)
# Koordinaten beziehen sich immer auf das Bild, wie es vor dem jeweiligen Schritt aussah.

GEOM_OPS = ("rot", "flip", "crop")
_ROT = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


def normalize_ops(ops) -> tuple:
    """Bringt Schritte (z. B. aus JSON) in die feste Tupel-Form."""
    out = []
    for op in ops or ():
        kind = op[0]
        if kind in ("erase", "restore"):
            out.append((kind, float(op[1]), tuple((float(x), float(y)) for x, y in op[2])))
        elif kind == "wand":
            out.append((kind, int(op[1]), int(op[2]), int(op[3]), bool(op[4]), bool(op[5])))
        elif kind == "rot":
            out.append((kind, int(op[1]) % 360))
        elif kind == "flip":
            out.append((kind, str(op[1])))
        elif kind == "crop":
            out.append((kind,) + tuple(int(v) for v in op[1:5]))
    return tuple(out)


def _geom(im: Image.Image, op) -> Image.Image:
    kind = op[0]
    if kind == "rot":
        return im.transpose(_ROT[op[1]]) if op[1] in _ROT else im
    if kind == "flip":
        return im.transpose(Image.Transpose.FLIP_LEFT_RIGHT if op[1] == "h"
                            else Image.Transpose.FLIP_TOP_BOTTOM)
    x0, y0, x1, y1 = op[1:5]
    x0, x1 = max(0, min(x0, x1)), min(im.width, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(im.height, max(y0, y1))
    if x1 - x0 < 1 or y1 - y0 < 1:
        return im
    return im.crop((x0, y0, x1, y1))


def apply_geometry(im: Image.Image, ops) -> Image.Image:
    """Nur Zuschneiden, Drehen und Spiegeln – das Bild, auf dem gemalt wird."""
    for op in ops:
        if op[0] in GEOM_OPS:
            im = _geom(im, op)
    return im


def _color_mask(rgb: Image.Image, color, tolerance: int) -> Image.Image:
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, tuple(color)))
    r, g, b = diff.split()
    dist = ImageChops.lighter(ImageChops.lighter(r, g), b)
    return dist.point([255 if v <= tolerance else 0 for v in range(256)])


def wand_region(im: Image.Image, x: int, y: int, tolerance: int, contiguous: bool) -> Image.Image | None:
    """Zauberstab: Maske aller Pixel, die der angeklickten Farbe ähneln."""
    if not (0 <= x < im.width and 0 <= y < im.height):
        return None
    rgb = im.convert("RGB")
    mask = _color_mask(rgb, rgb.getpixel((x, y)), tolerance)
    if not contiguous:
        return mask
    rows, find, _, _ = _components(mask)
    root = next((find(i) for a, b, i in rows[y] if a <= x < b), None)
    if root is None:
        return None
    return _keep_components(mask, rows, find, lambda r: r == root)


def apply_ops(source: Image.Image, ops, start=None):
    """Wendet die Schritte an. Liefert (Bild nach Zuschnitt/Drehung, Radiermaske oder None).
    `start` ist ein früheres Ergebnis, auf dem weitergearbeitet wird."""
    base, mask = start if start is not None else (source, None)
    owned = False
    for op in ops:
        kind = op[0]
        if kind in GEOM_OPS:
            base = _geom(base, op)
            if mask is not None:
                mask, owned = _geom(mask, op), True
            continue
        if mask is None:
            mask, owned = Image.new("L", base.size, 0), True
        elif not owned:
            mask, owned = mask.copy(), True
        if kind in ("erase", "restore"):
            value = 255 if kind == "erase" else 0
            r = max(0.5, float(op[1]))
            points = [tuple(p) for p in op[2]]
            draw = ImageDraw.Draw(mask)
            if len(points) > 1:
                draw.line(points, fill=value, width=max(1, round(2 * r)), joint="curve")
            for x, y in (points[0], points[-1]) if len(points) > 1 else points:
                draw.ellipse((x - r, y - r, x + r, y + r), fill=value)
        elif kind == "wand":
            region = wand_region(base, op[1], op[2], op[3], op[4])
            if region is not None:
                mask = (ImageChops.subtract if op[5] else ImageChops.lighter)(mask, region)
    if mask is not None and mask.getbbox() is None:
        mask = None
    return base, mask


def erased_image(base: Image.Image, mask: Image.Image | None, color) -> Image.Image:
    """Übermalt die radierten Bereiche mit der Hintergrundfarbe."""
    if mask is None:
        return base
    out = base.copy()
    out.paste(tuple(color) + (255,), mask=mask)
    return out


# ---------------------------------------------------------------- Hintergrund

def detect_background(im: Image.Image) -> tuple[int, int, int]:
    """Häufigste Farbe entlang des Bildrands."""
    rgb = im.convert("RGB")
    w, h = rgb.size
    raw = b"".join(
        rgb.crop(box).tobytes()
        for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h))
    )
    pixels = [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]
    bucket = Counter((r >> 3, g >> 3, b >> 3) for r, g, b in pixels).most_common(1)[0][0]
    members = [p for p in pixels if (p[0] >> 3, p[1] >> 3, p[2] >> 3) == bucket]
    n = len(members)
    return tuple(round(sum(p[i] for p in members) / n) for i in range(3))  # type: ignore[return-value]


def _components(mask: Image.Image):
    """Zusammenhängende Flächen einer L-Maske über Lauflängen + Union-Find.
    Liefert (Zeilen mit Läufen, find-Funktion, Fläche je Wurzel, Wurzeln am Bildrand)."""
    w, h = mask.size
    data = mask.tobytes()
    parent: list[int] = []
    size: list[int] = []

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    rows: list[list[tuple[int, int, int]]] = []
    border: list[int] = []
    prev: list[tuple[int, int, int]] = []
    for y in range(h):
        cur = []
        for m in _RUN_RE.finditer(data, y * w, (y + 1) * w):
            a, b = m.start() - y * w, m.end() - y * w
            idx = len(parent)
            parent.append(idx)
            size.append(b - a)
            cur.append((a, b, idx))
            if y == 0 or y == h - 1 or a == 0 or b == w:
                border.append(idx)
        i = j = 0
        while i < len(prev) and j < len(cur):
            pa, pb, pi = prev[i]
            ca, cb, ci = cur[j]
            if pa < cb and ca < pb:
                ra, rb = find(pi), find(ci)
                if ra != rb:
                    parent[rb] = ra
                    size[ra] += size[rb]
            if pb < cb:
                i += 1
            else:
                j += 1
        rows.append(cur)
        prev = cur
    return rows, find, size, {find(i) for i in border}


def _keep_components(mask: Image.Image, rows, find, keep) -> Image.Image:
    w, h = mask.size
    out = bytearray(w * h)
    for y, cur in enumerate(rows):
        base = y * w
        for a, b, idx in cur:
            if keep(find(idx)):
                out[base + a:base + b] = b"\xff" * (b - a)
    return Image.frombytes("L", (w, h), bytes(out))


def _border_connected(mask: Image.Image) -> Image.Image:
    """Behält nur Maskenflächen, die mit dem Bildrand verbunden sind."""
    rows, find, _, border = _components(mask)
    return _keep_components(mask, rows, find, lambda r: r in border)


def _drop_small(mask: Image.Image, min_area: int) -> Image.Image:
    if min_area <= 0:
        return mask
    rows, find, size, _ = _components(mask)
    return _keep_components(mask, rows, find, lambda r: size[r] >= min_area)


def background_color(im: Image.Image, p: dict) -> tuple[int, int, int]:
    """Mit der Pipette gewählte Hintergrundfarbe, sonst die Randfarbe."""
    c = p.get("bg_color") or ""
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", c):
        return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    return detect_background(im)


def background_mask(im: Image.Image, tolerance: int, connected: bool, color=None) -> Image.Image:
    """L-Maske, 255 = Hintergrund."""
    mask = _color_mask(im.convert("RGB"), color or detect_background(im), tolerance)
    return _border_connected(mask) if connected else mask


# -------------------------------------------------------- Laser-Optimierung

LASER_KEYS = ("width_mm", "laser_enable", "laser_tones", "laser_detail", "laser_smooth")


def effective_params(p: dict, src_size: tuple[int, int]) -> dict:
    """Übersetzt die Laser-Optimierung in konkrete Trace-Einstellungen:
    wenige Graustufen ohne Überlappung, keine Kleinteile, ruhige Kurven."""
    if not p["laser_enable"]:
        return p
    e = dict(p)
    src_mm = src_size[0] / max(1.0, float(p["width_mm"]))  # Originalpixel je mm
    trace_mm = src_mm * p["scale"] / 100                    # Trace-Pixel je mm
    s = p["laser_smooth"] / 100
    tones = int(p["laser_tones"])

    e["_gray"] = True
    e["median"] = max(p["median"], 1)
    e["blur"] = max(p["blur"], s * 0.15 * src_mm)
    e["hierarchical"] = "cutout"  # nichts doppelt gravieren
    e["limit_colors"] = False
    e["filter_speckle"] = int(max(p["filter_speckle"], min(400, p["laser_detail"] * trace_mm)))
    e["simplify"] = max(p["simplify"], s * 0.12 * trace_mm)
    e["corner_threshold"] = max(p["corner_threshold"], round(60 + 60 * s))
    e["length_threshold"] = max(p["length_threshold"], 4 + 4 * s)
    if p["clustering"] == "centerline":
        pass  # Linien bleiben Linien; nur Glättung und Graustufen-Vorbereitung greifen
    elif tones <= 1:
        e["clustering"] = "bw"
    else:
        e["clustering"] = "color"
        levels = [round(255 * i / tones) for i in range(tones + 1)]
        e["_palette"] = [f"#{v:02X}{v:02X}{v:02X}" for v in levels]
        e["_drop"] = "#FFFFFF"  # hellste Stufe = unbearbeitetes Material
    return e


# ------------------------------------------------------------ Vorbereitung

def preprocess(src: Image.Image, p: dict, bg_mask: Image.Image | None = None) -> Image.Image:
    rgb = src.convert("RGB")
    alpha = src.getchannel("A")

    if p.get("_gray"):
        rgb = ImageOps.autocontrast(rgb.convert("L"), cutoff=(1, 1)).convert("RGB")
    if p["invert"]:
        rgb = ImageOps.invert(rgb)
    for key, enhancer in (
        ("brightness", ImageEnhance.Brightness),
        ("contrast", ImageEnhance.Contrast),
        ("saturation", ImageEnhance.Color),
    ):
        if p[key]:
            rgb = enhancer(rgb).enhance(1 + p[key] / 100)
    if p["median"] > 0:
        rgb = rgb.filter(ImageFilter.MedianFilter(2 * int(p["median"]) + 1))
    if p["blur"] > 0:
        rgb = rgb.filter(ImageFilter.GaussianBlur(p["blur"]))
    if bg_mask is not None:
        alpha = ImageChops.subtract(alpha, bg_mask)

    w, h = rgb.size
    factor = p["scale"] / 100
    if factor != 1:
        factor = min(factor, (MAX_TRACE_PIXELS / (w * h)) ** 0.5) if factor > 1 else factor
        size = (max(1, round(w * factor)), max(1, round(h * factor)))
        rgb = rgb.resize(size, Image.LANCZOS)
        alpha = alpha.resize(size, Image.LANCZOS)
    if p["sharpen"] > 0:
        rgb = rgb.filter(ImageFilter.UnsharpMask(radius=2, percent=int(p["sharpen"]), threshold=2))

    alpha = alpha.point([255 if v >= 128 else 0 for v in range(256)])
    out = rgb.convert("RGBA")
    out.putalpha(alpha)
    return out


# ------------------------------------------------------------ Schnittkontur

_GT0 = [0] + [255] * 255
_GE128 = [0] * 128 + [255] * 128
_NUM_RE = re.compile(r"-?\d*\.?\d+")
_D_RE = re.compile(r'\bd="([^"]*)"')
_MAX_RADIUS = 60  # Arbeitsradius in Pixeln; darüber wird die Maske verkleinert


def _dilate(mask: Image.Image, r: float) -> Image.Image:
    """Exakte Erweiterung um eine Kreisscheibe: zeilenweise horizontal verbreitern und
    um dy versetzt vereinigen. Die Maske braucht dafür einen leeren Rand ≥ r."""
    if r < 0.5:
        return mask
    acc = None
    for dy in range(int(r) + 1):
        wx = math.sqrt(r * r - dy * dy)
        row = mask.filter(ImageFilter.BoxBlur((wx, 0))).point(_GT0) if wx >= 0.5 else mask
        if acc is None:
            acc = row
        else:
            acc = ImageChops.lighter(acc, ImageChops.offset(row, 0, dy))
            acc = ImageChops.lighter(acc, ImageChops.offset(row, 0, -dy))
    return acc


def cut_contour(src: Image.Image, bg_mask: Image.Image, p: dict) -> tuple[list[str], float]:
    """Außenlinie um das Motiv. Liefert (Pfade in Originalpixel-Koordinaten, Rand in
    Originalpixeln, um den die Zeichenfläche wachsen muss)."""
    sw, sh = src.size
    px_per_mm = sw / max(1.0, float(p["width_mm"]))
    offset = p["cut_offset"] * px_per_mm
    close = p["cut_close"] * px_per_mm
    smooth = p["cut_smooth"] * px_per_mm * 0.5

    fg = ImageChops.subtract(src.getchannel("A").point(_GE128), bg_mask)
    fg = _drop_small(fg, int(p["cut_min_area"]))
    if fg.getbbox() is None:
        return [], 0.0

    f = min(1.0, 1600 / max(sw, sh))
    if (offset + close) * f > _MAX_RADIUS:
        f = _MAX_RADIUS / (offset + close)
    ww, wh = max(1, round(sw * f)), max(1, round(sh * f))
    fx, fy = ww / sw, wh / sh
    if (ww, wh) != (sw, sh):
        fg = fg.resize((ww, wh), Image.BILINEAR).point(_GE128)

    pad = math.ceil((offset + close) * f + 3 * smooth * f) + 4
    m = Image.new("L", (ww + 2 * pad, wh + 2 * pad), 0)
    m.paste(fg, (pad, pad))
    m = _dilate(m, (offset + close) * f)
    if close * f >= 0.5:
        m = ImageChops.invert(_dilate(ImageChops.invert(m), close * f))
    if smooth * f >= 0.3:
        m = m.filter(ImageFilter.GaussianBlur(smooth * f))
    m = m.point(_GE128)

    up = 1
    shape = ImageChops.invert(m).convert("RGBA")
    svg = vtracer.Config(clustering="bw", mode="spline", optimize=0, filter_speckle=8,
                         path_precision=2, corner_threshold=120, length_threshold=8.0,
                         simplify=0.8).convert_pixels(
                             shape.tobytes(), shape.width, shape.height)

    found: list[tuple[float, str]] = []
    for el in _PATH_RE.findall(svg):
        dm = _D_RE.search(el)
        if not dm:
            continue
        best = None
        for sub in dm.group(1).split("M")[1:]:  # Teilpfade: äußerer Umriss + Löcher
            nums = [float(n) for n in _NUM_RE.findall(sub)]
            xs, ys = nums[0::2], nums[1::2]
            if len(xs) < 3:
                continue
            area = (max(xs) - min(xs)) * (max(ys) - min(ys))
            if best is None or area > best[0]:
                best = (area, sub)
        if best is None:
            continue
        idx = [0]

        def conv(match, idx=idx):
            v = float(match.group(0)) / up - pad
            v = v / (fx if idx[0] % 2 == 0 else fy)
            idx[0] += 1
            return f"{v:.2f}"

        found.append((best[0], "M" + _NUM_RE.sub(conv, best[1].strip())))
    found.sort(key=lambda t: -t[0])
    if p["cut_largest"]:
        found = found[:1]
    paths = [d for _, d in found]
    kerf = float(p.get("cut_kerf") or 0) / 2 * px_per_mm  # halbe Schnittbreite
    if kerf > 0 and paths:
        if p.get("cut_kerf_inside"):
            kerf = -kerf
        step = max(0.25, 0.1 * px_per_mm)
        moved = []
        for d in paths:
            for sub in vector.parse_d(d):
                pts = vector.offset_closed(vector.flatten(sub, step, 64), kerf)
                if len(pts) >= 3:
                    moved.append(vector.polyline_d(pts, True, 3))
        paths = moved
    margin = offset + 2 * smooth + 2 + max(0.0, kerf) if paths else 0.0
    return paths, margin


# ------------------------------------------------------------------ Tracing

def vtracer_config(p: dict) -> vtracer.Config:
    kw = dict(
        hierarchical=p["hierarchical"],
        mode=p["mode"],
        filter_speckle=int(p["filter_speckle"]),
        color_precision=int(p["color_precision"]),
        layer_difference=int(p["layer_difference"]),
        corner_threshold=int(p["corner_threshold"]),
        length_threshold=float(p["length_threshold"]),
        splice_threshold=int(p["splice_threshold"]),
        path_precision=int(p["path_precision"]),
        optimize=int(p["optimize"]),
    )
    if p["simplify"] > 0:
        kw["simplify"] = float(p["simplify"])
    if p["clustering"] == "bw":
        kw.update(clustering="bw", binary_threshold=int(p["bw_threshold"]),
                  adaptive=bool(p["bw_adaptive"]), adaptive_t=float(p["bw_adaptive_t"]))
    elif p["clustering"] == "watershed":
        kw.update(clustering="watershed", watershed_detail=int(p["watershed_detail"]))
    else:
        kw["clustering"] = "color-cluster"
        if p.get("_palette"):
            kw["palette"] = p["_palette"]
        elif p["limit_colors"]:
            kw["max_colors"] = int(p["max_colors"])
    return vtracer.Config(**kw)


@dataclass
class TraceResult:
    paths: list[tuple[str, str]]  # (Füllfarbe "#RRGGBB", komplettes <path/>-Element)
    trace_size: tuple[int, int]   # Pixelmaß, in dem getract wurde (= viewBox)
    out_size: tuple[int, int]     # Originalmaß (= width/height der SVG)
    elapsed: float = 0.0
    palette: list[tuple[str, int, int]] = field(default_factory=list)  # (Farbe, Pfade, Gewicht)
    cut: list[str] = field(default_factory=list)  # Schnittlinien, Originalpixel-Koordinaten
    cut_margin: float = 0.0                       # zusätzlicher Rand in Originalpixeln
    cut_color: str = "#FF0000"
    width_mm: float | None = None                 # Motivbreite, falls in mm ausgegeben wird
    sig: str = ""                                 # Kennung des Traces (für Flächen-Bearbeitungen)

    def total_mm(self) -> tuple[float, float] | None:
        if not self.width_mm:
            return None
        ow, oh = self.out_size
        k = self.width_mm / ow
        return (ow + 2 * self.cut_margin) * k, (oh + 2 * self.cut_margin) * k

    @property
    def node_count(self) -> int:
        return sum(len(_NODE_RE.findall(el)) for _, el in self.paths)


def run_trace(src: Image.Image, p: dict, bg_mask: Image.Image | None = None) -> TraceResult:
    t0 = time.perf_counter()
    im = preprocess(src, p, bg_mask)
    if p["clustering"] == "centerline":
        ink = im.convert("L").point([255 if v < p["bw_threshold"] else 0 for v in range(256)])
        ink = ImageChops.darker(ink, im.getchannel("A"))
        lines = vector.centerline(ink, p["mode"], float(p["simplify"]), int(p["center_spur"]),
                                  float(p["corner_threshold"]), int(p["path_precision"]))
        paths = [("#000000", f'<path d="{d}" fill="none" stroke="#000000"/>') for d in lines]
        weight = sum(len(el) for _, el in paths)
        palette = [("#000000", len(paths), weight)] if paths else []
        return TraceResult(paths, im.size, src.size, time.perf_counter() - t0, palette)
    svg = vtracer_config(p).convert_pixels(im.tobytes(), im.width, im.height)

    paths: list[tuple[str, str]] = []
    count: Counter = Counter()
    weight: Counter = Counter()
    for m in _PATH_RE.finditer(svg):
        el = m.group(0)
        fm = _FILL_RE.search(el)
        fill = fm.group(1).upper() if fm else "#000000"
        if fill == p.get("_drop"):
            continue
        paths.append((fill, el))
        count[fill] += 1
        weight[fill] += len(el)
    palette = sorted(((c, count[c], weight[c]) for c in count), key=lambda t: -t[2])
    return TraceResult(paths, im.size, src.size, time.perf_counter() - t0, palette)


CUT_ONLY = "__cut__"
NO_EDITS: dict = {"deleted": frozenset(), "moved": {}, "colored": {}}


def luminance(color: str) -> float:
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def visible_elements(res: TraceResult, hidden=frozenset(), recolor=None, edits=None):
    """Alle sichtbaren Elemente als (Index, endgültige Farbe, Element, (dx, dy)).
    `hidden` und `only` beziehen sich auf die endgültige Farbe nach dem Umfärben."""
    recolor = recolor or {}
    edits = edits or NO_EDITS
    deleted, moved, colored = edits["deleted"], edits["moved"], edits["colored"]
    for i, (fill, el) in enumerate(res.paths):
        if i in deleted:
            continue
        final = colored.get(i) or recolor.get(fill, fill)
        if final in hidden:
            continue
        yield i, final, el, moved.get(i, (0.0, 0.0))


def final_palette(res: TraceResult, recolor=None, edits=None) -> list[tuple[str, int, int]]:
    """(Farbe, Pfade, Gewicht) nach Umfärben und Zusammenführen, größte zuerst."""
    count: Counter = Counter()
    weight: Counter = Counter()
    for _, final, el, _ in visible_elements(res, frozenset(), recolor, edits):
        count[final] += 1
        weight[final] += len(el)
    return sorted(((c, count[c], weight[c]) for c in count), key=lambda t: -t[2])


def merge_similar(colors: list[tuple[str, int, int]], tolerance: int) -> dict[str, str]:
    """Ordnet jede Farbe der gewichtigsten ähnlichen zu. Liefert {Farbe: Zielfarbe}."""
    heads: list[tuple[str, tuple[int, int, int]]] = []
    out: dict[str, str] = {}
    for color, _, _ in sorted(colors, key=lambda t: -t[2]):
        rgb = (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16))
        for head, h in heads:
            if max(abs(rgb[0] - h[0]), abs(rgb[1] - h[1]), abs(rgb[2] - h[2])) <= tolerance:
                out[color] = head
                break
        else:
            heads.append((color, rgb))
    return out


def _moved(el: str, dx: float, dy: float) -> str:
    if not dx and not dy:
        return el
    ox, oy = vector.element_offset(el)
    t = f'transform="translate({ox + dx:.3f},{oy + dy:.3f})"'
    if "transform=" in el:
        return vector._TRANSLATE_RE.sub(t, el, count=1)
    return f"{el[:-2]} {t}/>"


def build_svg(
    res: TraceResult,
    hidden: set[str] | frozenset[str] = frozenset(),
    recolor: dict[str, str] | None = None,
    outline: bool = False,
    only: str | None = None,
    preview: bool = False,
    edits: dict | None = None,
    material: str | None = None,
) -> str:
    """Setzt die SVG zusammen. `only` exportiert genau eine Farbe bzw. mit CUT_ONLY nur die
    Schnittkontur. `preview` zeichnet Linien gut sichtbar, `material` färbt das Motiv so
    ein, wie es graviert auf dem Werkstoff aussähe."""
    tw, th = res.trace_size
    ow, oh = res.out_size
    k = tw / ow  # Trace-Einheiten je Originalpixel
    stroke = max(k, 0.01) * 0.9
    hair = 0.1 * ow / res.width_mm if res.width_mm else 1.0  # 0,1 mm bzw. 1 Originalpixel
    line = max(hair, 1.3) * k if preview else hair * k
    m = res.cut_margin * k
    total = res.total_mm()
    if total:
        size = f'width="{total[0]:.2f}mm" height="{total[1]:.2f}mm"'
    else:
        size = f'width="{ow}" height="{oh}"'
    burn = MATERIALS[material]["burn"] if material in MATERIALS else None
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>\n',
        f'<svg version="1.1" xmlns="http://www.w3.org/2000/svg" {size} '
        f'viewBox="{round(-m, 2) + 0.0:g} {round(-m, 2) + 0.0:g} {round(tw + 2 * m, 2):g} {round(th + 2 * m, 2):g}">\n',
    ]
    if only != CUT_ONLY:
        parts.append(f'<g id="motiv" stroke-width="{line:.3f}" stroke-linecap="round" '
                     'stroke-linejoin="round">\n')
        for _, final, el, (dx, dy) in visible_elements(res, hidden, recolor, edits):
            if only is not None and final != only:
                continue
            if burn and not outline:
                dark = 1 - luminance(final)
                if dark < 0.04:
                    continue
                el = _PAINT_RE.sub(lambda mm: f'{mm.group(1)}="{burn}" {mm.group(1)}-opacity="{dark:.2f}"',
                                   el, count=1)
            elif outline and "stroke=" not in el:
                el = _FILL_RE.sub(
                    f'fill="none" stroke="#111111" stroke-width="{stroke:.2f}"', el, count=1)
            else:
                el = _PAINT_RE.sub(lambda mm: f'{mm.group(1)}="{final}"', el, count=1)
            parts.append(_moved(el, dx, dy))
            parts.append("\n")
        parts.append("</g>\n")
    if res.cut and only in (None, CUT_ONLY):
        if preview:
            width = 'stroke-width="2.5" vector-effect="non-scaling-stroke"'
        else:  # Haarlinie; die Gruppe ist skaliert
            width = f'stroke-width="{hair:.3f}"'
        parts.append(f'<g id="schnittkontur" fill="none" stroke="{res.cut_color}" {width} '
                     f'stroke-linejoin="round" transform="scale({k:.6g})">\n')
        for d in res.cut:
            parts.append(f'<path d="{d}"/>\n')
        parts.append("</g>\n")
    parts.append("</svg>\n")
    return "".join(parts)


def _cut_lines(res: TraceResult, scale: float, step: float) -> list:
    out = []
    for d in res.cut:
        for sub in vector.parse_d(d):
            out.append(([(x * scale, y * scale) for x, y in vector.flatten(sub, step / scale, 48)], sub[2]))
    return out


def build_dxf(res: TraceResult, width_mm: float, hidden=frozenset(), recolor=None, edits=None) -> str:
    """DXF in Millimetern (Y nach oben). Je Farbe eine Ebene, die Schnittkontur als „SCHNITT“."""
    tw, th = res.trace_size
    ow, _ = res.out_size
    s = width_mm / tw
    height = th * s
    flip = lambda pts: [(x, height - y) for x, y in pts]
    layers: dict[str, list] = {}
    for _, final, el, (dx, dy) in visible_elements(res, hidden, recolor, edits):
        target = layers.setdefault(final, [])
        for sub in vector.element_subs(el, dx, dy):
            pts = vector.flatten(sub, 0.15 / s, 24)
            target.append((flip([(x * s, y * s) for x, y in pts]), sub[2]))
    out = [(f"FARBE_{c[1:]}", vector.aci_for(c), lines) for c, lines in layers.items()]
    if res.cut:
        cut = [(flip(pts), closed) for pts, closed in _cut_lines(res, width_mm / ow, 0.1)]
        out.append(("SCHNITT", 1, cut))
    return vector.dxf(out)


def check_paths(res: TraceResult, hidden=frozenset(), recolor=None, edits=None) -> dict:
    """Prüft die Linien, die der Laser abfährt: Schnittkontur und Mittellinien – gibt es
    keine, alle Umrisse. Marker in Originalpixeln."""
    tw, _ = res.trace_size
    ow, _ = res.out_size
    k = tw / ow
    lines = _cut_lines(res, 1.0, 1.0)
    scope = "cut"
    strokes = [(el, off) for _, _, el, off in visible_elements(res, hidden, recolor, edits)
               if "stroke=" in el]
    if not lines and not strokes:
        scope = "all"
        strokes = [(el, off) for _, _, el, off in visible_elements(res, hidden, recolor, edits)]
    for el, (dx, dy) in strokes:
        for sub in vector.element_subs(el, dx, dy):
            lines.append(([(x / k, y / k) for x, y in vector.flatten(sub, 2.0 * k, 8)], sub[2]))
    px_per_mm = ow / res.width_mm if res.width_mm else 0
    eps = max(0.3, 0.05 * px_per_mm)
    out = vector.check_polylines(lines, eps)
    out["scope"] = scope
    return out


def with_cut(res: TraceResult, src: Image.Image, bg_mask: Image.Image | None, p: dict) -> TraceResult:
    """Ergänzt bzw. entfernt Schnittkontur und Millimeter-Maße an einem Trace-Ergebnis."""
    from dataclasses import replace
    width = float(p["width_mm"]) if (p["cut_enable"] or p["laser_enable"]) else None
    if not p["cut_enable"] or bg_mask is None:
        return replace(res, cut=[], cut_margin=0.0, width_mm=width)
    paths, margin = cut_contour(src, bg_mask, p)
    return replace(res, cut=paths, cut_margin=margin, cut_color=p["cut_color"], width_mm=width)
