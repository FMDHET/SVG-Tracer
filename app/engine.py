"""Bildvorbereitung, Tracing und SVG-Aufbau – ohne GUI, damit es einzeln testbar ist."""
from __future__ import annotations

import contextlib

import math
import os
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
    "bg_chroma": False,  # nur Farbton vergleichen (Foto mit Schatten / ungleichem Licht)
    "bg_smooth": 0,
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
    "mode": "spline",  # spline | polygon | pixel | cad
    "cad_tolerance": 6.0,
    "filter_speckle": 4,
    "corner_threshold": 60,
    "length_threshold": 4.0,
    "splice_threshold": 45,
    "simplify": 0.0,
    "path_precision": 2,
    "optimize": 1,
    "shapes": False,           # Kreise, Rechtecke und Vielecke exakt rekonstruieren
    "shape_tolerance": 1.5,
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
    "Foto: Silhouette eines Objekts": {
        # Gegenstand auf einfarbigem Untergrund, auch bei Schatten und ungleichem Licht
        "clustering": "bw", "invert": True, "bw_threshold": 110, "median": 3, "blur": 2.0,
        "bg_remove": True, "bg_chroma": True, "bg_connected": False, "bg_tolerance": 80,
        "bg_smooth": 3, "filter_speckle": 120, "scale": 100,
        "mode": "cad", "cad_tolerance": 8.0, "corner_threshold": 55,
    },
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


VERSION = "1.5.1"


def export_config(params: dict, source: str | None = None, hidden=(), recolor=None) -> dict:
    """Die Einstellungen, mit denen eine Datei exportiert wurde – als Begleitdatei neben
    dem Export. „Einstellungen laden“ liest sie wieder ein."""
    import datetime
    import os
    return {
        "app": "SVG Tracer", "version": VERSION,
        "exported": datetime.datetime.now().isoformat(timespec="seconds"),
        "source": os.path.basename(source) if source else None,
        "params": {k: params[k] for k in DEFAULTS if k in params},
        "hidden": sorted(hidden), "recolor": dict(recolor or {}),
    }


@contextlib.contextmanager
def atomic(path: str, encoding: str = "utf-8", errors: str = "strict"):
    """Schreibt eine Textdatei erst vollständig neben das Ziel und ersetzt es dann in einem Schritt.
    Bricht das Schreiben ab (Platte voll, Absturz), bleibt eine vorhandene Datei unversehrt."""
    import os
    import tempfile
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding=encoding, errors=errors) as fh:
            yield fh
            fh.flush()
            os.fsync(fh.fileno())
        if os.path.exists(path):
            try:
                os.chmod(tmp, os.stat(path).st_mode & 0o777)
            except OSError:
                pass
        else:
            mask = os.umask(0)
            os.umask(mask)
            os.chmod(tmp, 0o666 & ~mask)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


SCRATCH_PREFIX = "svgtracer-"


def is_scratch(path: str) -> bool:
    """Ob ein Pfad in einem Zwischenordner der App liegt (der mit dem Dokument gelöscht wird)."""
    import os
    import tempfile
    full = os.path.realpath(os.path.abspath(path))
    root = os.path.realpath(tempfile.gettempdir())
    if not full.startswith(root + os.sep):
        return False
    return any(part.startswith(SCRATCH_PREFIX) for part in full[len(root):].split(os.sep))


def config_path(export_path: str) -> str:
    import os
    return os.path.splitext(export_path)[0] + ".config.json"


def write_config(export_path: str, params: dict, source: str | None = None, hidden=(), recolor=None) -> str:
    import json
    path = config_path(export_path)
    with atomic(path) as fh:
        json.dump(export_config(params, source, hidden, recolor), fh, indent=2, ensure_ascii=False)
    return path


def preset_params(name: str) -> dict:
    return {**DEFAULTS, **PRESETS.get(name, {})}


def load_image(path: str) -> Image.Image:
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    return im.convert("RGBA")


def check_project(data) -> dict:
    """Prüft den Aufbau einer `project.json`, bevor irgendetwas davon übernommen wird. Löst
    ValueError mit einer verständlichen Meldung aus; liefert sonst die Daten unverändert zurück."""
    def fail(what: str):
        raise ValueError(f"Die Projektdaten sind ungültig ({what}).")

    def num(v) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    def index(v) -> bool:
        try:
            return int(v) >= 0 and str(int(v)) == str(v).strip()
        except (TypeError, ValueError):
            return False

    if not isinstance(data, dict):
        fail("kein Objekt, sondern " + type(data).__name__)
    if not isinstance(data.get("image"), str) or not data["image"].strip():
        fail("der Name des Bildes fehlt")
    for key in ("source_name", "origin", "untitled", "import_name", "material"):
        if data.get(key) is not None and not isinstance(data[key], str):
            fail(f"„{key}“ ist kein Text")
    for key in ("params", "recolor", "groups", "edits"):
        if not isinstance(data.get(key, {}), dict):
            fail(f"„{key}“ ist kein Objekt")
    for key in ("ops", "hidden", "regions", "layer_order", "locked", "guides", "versions"):
        if not isinstance(data.get(key, []), list):
            fail(f"„{key}“ ist keine Liste")
    for key, value in data.get("params", {}).items():
        if key in DEFAULTS:
            want = DEFAULTS[key]
            ok = (isinstance(value, bool) if isinstance(want, bool) else num(value) if isinstance(want, (int, float))
                  else isinstance(value, str))
            if not ok:
                fail(f"Einstellung „{key}“ hat den falschen Typ")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in data.get("recolor", {}).items()):
        fail("„recolor“ enthält etwas anderes als Farben")
    for key in ("hidden", "layer_order", "locked"):
        if not all(isinstance(v, str) for v in data.get(key, [])):
            fail(f"„{key}“ enthält etwas anderes als Farben")
    for n, op in enumerate(data.get("ops", []), 1):
        problem = op_problem(op)
        if problem:
            fail(f"Schritt {n} der Bildbearbeitung: {problem}")
    try:
        if len(normalize_ops(data.get("ops", []))) != len(data.get("ops", [])):
            raise ValueError
    except Exception:
        fail("die Bildbearbeitung („ops“) ist nicht lesbar")
    e = data.get("edits", {})
    if not isinstance(e.get("deleted", []), list) or not all(index(i) for i in e.get("deleted", [])):
        fail("„edits.deleted“")
    for key in ("moved", "colored", "paths", "ref"):
        part = e.get(key, {})
        if not isinstance(part, dict) or not all(index(i) for i in part):
            fail(f"„edits.{key}“")
    if not all(isinstance(v, (list, tuple)) and len(v) == 2 and num(v[0]) and num(v[1])
               for v in e.get("moved", {}).values()):
        fail("„edits.moved“ enthält keine Verschiebungen")
    if not all(isinstance(v, str) for v in list(e.get("colored", {}).values()) + list(e.get("paths", {}).values())):
        fail("„edits.colored“ oder „edits.paths“")
    if not all(isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[1], (list, tuple))
               and all(num(x) for x in v[1]) for v in e.get("ref", {}).values()):
        fail("„edits.ref“")
    added = e.get("added", [])
    if not isinstance(added, list) or not all(isinstance(t, (list, tuple)) and len(t) in (2, 3)
                                              and all(isinstance(v, str) for v in t) for t in added):
        fail("„edits.added“")
    for region in data.get("regions", []):
        if not (isinstance(region, (list, tuple)) and len(region) == 2 and isinstance(region[0], (list, tuple))
                and len(region[0]) == 4 and all(num(v) for v in region[0]) and isinstance(region[1], dict)
                and all(isinstance(k, str) for k in region[1])):
            fail("ein lokaler Bereich")
    if not all(isinstance(k, str) for k in data.get("groups", {})):
        fail("„groups“")
    for guide in data.get("guides", []):
        if not (isinstance(guide, (list, tuple)) and len(guide) == 2 and guide[0] in ("h", "v") and num(guide[1])):
            fail("eine Hilfslinie")
    for n, version in enumerate(data.get("versions", []), 1):
        if not isinstance(version, dict) or not isinstance(version.get("name", ""), str) \
                or not isinstance(version.get("time", ""), str):
            fail(f"die gespeicherte Version {n} ist nicht lesbar")
        try:
            check_version_state(version.get("state"))
        except ValueError as exc:
            label = version.get("name") or str(n)
            raise ValueError(f"Die gespeicherte Version „{label}“ ist beschädigt. {exc}") from None
    return data


def check_version_state(state) -> dict:
    """Prüft den Stand einer gespeicherten Version (oder eines Rückgängig-Schritts in JSON-Form)
    genauso streng wie das Projekt selbst. Löst ValueError aus; liefert sonst den Stand zurück."""
    if not isinstance(state, dict):
        raise ValueError("Die Projektdaten sind ungültig (der Stand einer Version fehlt).")
    for key in ("deleted", "added", "order"):
        if not isinstance(state.get(key, []), list):
            raise ValueError(f"Die Projektdaten sind ungültig („{key}“ ist keine Liste).")
    for key in ("moved", "colored", "paths"):
        if not isinstance(state.get(key, {}), dict):
            raise ValueError(f"Die Projektdaten sind ungültig („{key}“ ist kein Objekt).")
    if not isinstance(state.get("sig", ""), str):
        raise ValueError("Die Projektdaten sind ungültig („sig“ ist kein Text).")
    check_project({
        "image": "image", "params": state.get("params", {}), "ops": state.get("ops", []),
        "hidden": state.get("hidden", []), "recolor": state.get("recolor", {}),
        "regions": state.get("regions", []), "layer_order": state.get("order", []),
        "locked": state.get("locked", []), "groups": state.get("groups", {}),
        "edits": {"deleted": state.get("deleted", []), "moved": state.get("moved", {}),
                  "colored": state.get("colored", {}), "paths": state.get("paths", {}),
                  "added": state.get("added", [])}})
    return state


def check_project_image(data: dict, image: Image.Image) -> None:
    """Passen die Bearbeitungsschritte des Projekts und aller gespeicherten Versionen zum Bild?"""
    check_ops_apply(image, data.get("ops", []))
    for version in data.get("versions", []):
        try:
            check_ops_apply(image, version["state"].get("ops", []))
        except ValueError as exc:
            raise ValueError(f"Die gespeicherte Version „{version.get('name', '')}“ ist beschädigt. {exc}") from None


def op_problem(op) -> str | None:
    """Prüft einen Bearbeitungsschritt auf genaue Anzahl und Typ seiner Angaben. Liefert die
    Beanstandung oder None. Ein unbekannter oder unvollständiger Schritt wird nie stillschweigend
    übergangen – das Bild sähe sonst anders aus als beim Speichern."""
    def num(v) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    if not isinstance(op, (list, tuple)) or not op or not isinstance(op[0], str):
        return "kein Bearbeitungsschritt"
    kind, args = op[0], list(op[1:])
    if kind in ("erase", "restore"):
        if len(args) != 2 or not num(args[0]) or args[0] <= 0:
            return f"„{kind}“ braucht einen Radius und eine Punktliste"
        pts = args[1]
        if not isinstance(pts, (list, tuple)) or not pts or not all(
                isinstance(p, (list, tuple)) and len(p) == 2 and num(p[0]) and num(p[1]) for p in pts):
            return f"„{kind}“ hat keine gültige Punktliste"
    elif kind == "wand":
        if len(args) != 5 or not all(num(v) for v in args[:3]) or not all(isinstance(v, bool) for v in args[3:]):
            return "„wand“ braucht x, y, Toleranz und zwei Ja/Nein-Angaben"
        if args[0] < 0 or args[1] < 0 or not 0 <= args[2] <= 255:
            return "„wand“ hat Werte außerhalb des gültigen Bereichs"
    elif kind == "rot":
        if len(args) != 1 or isinstance(args[0], bool) or args[0] not in (90, 180, 270):
            return "„rot“ braucht genau 90, 180 oder 270"
    elif kind == "flip":
        if len(args) != 1 or args[0] not in ("h", "v"):
            return "„flip“ braucht genau „h“ oder „v“"
    elif kind == "crop":
        if len(args) != 4 or not all(num(v) for v in args):
            return "„crop“ braucht genau vier Koordinaten"
        if min(args) < 0 or abs(args[2] - args[0]) < 1 or abs(args[3] - args[1]) < 1:
            return "„crop“ beschreibt kein Rechteck"
    elif kind == "persp":
        if len(args) != 10 or not all(num(v) for v in args):
            return "„persp“ braucht vier Eckpunkte und die Zielgröße"
        if args[8] < 1 or args[9] < 1 or args[8] > 30000 or args[9] > 30000:
            return "„persp“ hat eine ungültige Zielgröße"
    else:
        return f"unbekannter Schritt „{kind}“"
    return None


def check_ops_apply(image: Image.Image, ops) -> None:
    """Probelauf ohne Rechenaufwand: Passen die Schritte zu genau diesem Bild? Verfolgt nur die
    Bildgröße. Löst ValueError aus, wenn ein Schritt wirkungslos bliebe (z. B. ein Zuschnitt
    außerhalb des Bildes) – bevor ein Dokument damit geöffnet wird."""
    w, h = image.size
    for n, op in enumerate(normalize_ops(ops), 1):
        kind, problem = op[0], None
        if kind == "rot" and op[1] in (90, 270):
            w, h = h, w
        elif kind == "crop":
            x0, x1 = max(0, min(op[1], op[3])), min(w, max(op[1], op[3]))
            y0, y1 = max(0, min(op[2], op[4])), min(h, max(op[2], op[4]))
            if x1 - x0 < 1 or y1 - y0 < 1:
                problem = f"der Zuschnitt liegt außerhalb des Bildes ({w} × {h} px)"
            else:
                w, h = x1 - x0, y1 - y0
        elif kind == "persp":
            corners = [(op[i], op[i + 1]) for i in (1, 3, 5, 7)]
            if op[9] < 2 or op[10] < 2 or _homography(
                    [(0, 0), (op[9], 0), (op[9], op[10]), (0, op[10])], corners) is None:
                problem = "die Entzerrung beschreibt kein Viereck"
            else:
                w, h = op[9], op[10]
        elif kind == "wand" and not (0 <= op[1] < w and 0 <= op[2] < h):
            problem = f"der Zauberstab-Punkt liegt außerhalb des Bildes ({w} × {h} px)"
        if problem:
            raise ValueError(f"Die Projektdaten sind ungültig (Schritt {n} der Bildbearbeitung: {problem}).")


def same_file(a: str, b: str, block: int = 1 << 20) -> bool:
    """Vergleicht zwei Dateien Block für Block – ohne jedes Zwischenspeichern von Ergebnissen
    (anders als filecmp, das sich auf Größe und Änderungszeit verlässt)."""
    import os
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(block), fb.read(block)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def release(folders: list) -> None:
    """Gibt Zwischenordner ausdrücklich frei (statt es der Speicherbereinigung zu überlassen)."""
    for folder in list(folders):
        try:
            folder.cleanup()
        except Exception:
            pass
    folders.clear()


def load_image_bytes(data: bytes) -> Image.Image:
    """Wie `load_image`, aber aus dem Dateiinhalt – damit Anzeige, Trace und Projektdatei garantiert
    dasselbe Bild verwenden, auch wenn die Datei später verändert wird."""
    import io
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    return im.convert("RGBA")


# ------------------------------------------------------------ Bildbearbeitung
#
# Bearbeitungsschritte (`ops`) werden der Reihe nach auf das Originalbild angewandt:
#   ("erase", Radius, Punkte)  ("restore", Radius, Punkte)   Pinsel in Bildpixeln
#   ("wand", x, y, Toleranz, zusammenhängend, wiederherstellen)
#   ("rot", 90|180|270)  ("flip", "h"|"v")  ("crop", x0, y0, x1, y1)
# Koordinaten beziehen sich immer auf das Bild, wie es vor dem jeweiligen Schritt aussah.

GEOM_OPS = ("rot", "flip", "crop", "persp")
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
        elif kind == "persp":  # vier Ecken (lo, ro, ru, lu) und Zielgröße
            out.append((kind,) + tuple(round(float(v), 2) for v in op[1:9]) + (int(op[9]), int(op[10])))
    return tuple(out)


def _homography(src, dst) -> list | None:
    """Acht Koeffizienten der projektiven Abbildung, die die vier Punkte `src` auf `dst` legt
    (für Image.transform: Zielpixel -> Quellpixel). None, wenn die Ecken kein Viereck bilden."""
    m = []
    for (x, y), (u, v) in zip(src, dst):
        m.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y, u])
        m.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y, v])
    for i in range(8):  # Gauß-Jordan mit Zeilentausch
        piv = max(range(i, 8), key=lambda r: abs(m[r][i]))
        if abs(m[piv][i]) < 1e-12:
            return None
        m[i], m[piv] = m[piv], m[i]
        for r in range(8):
            if r != i:
                f = m[r][i] / m[i][i]
                if f:
                    m[r] = [a - f * b for a, b in zip(m[r], m[i])]
    return [m[i][8] / m[i][i] for i in range(8)]


def perspective_ratio(corners, image_size) -> float | None:
    """Wahres Seitenverhältnis (Breite : Höhe) eines schräg fotografierten Rechtecks. Die
    Brennweite wird aus dem Viereck geschätzt; angenommen wird, dass die Bildmitte die optische
    Mitte ist. None, wenn sich nichts Verlässliches ergibt (dann zählen die Kantenlängen)."""
    u0, v0 = image_size[0] / 2.0, image_size[1] / 2.0
    m1, m2, m4, m3 = [(x - u0, y - v0, 1.0) for x, y in corners]   # lo, ro, ru, lu -> m1, m2, m4, m3
    cross = lambda a, b: (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    dot = lambda a, b: a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    d2, d3 = dot(cross(m2, m4), m3), dot(cross(m3, m4), m2)
    if abs(d2) < 1e-9 or abs(d3) < 1e-9:
        return None
    k2 = dot(cross(m1, m4), m3) / d2
    k3 = dot(cross(m1, m4), m2) / d3
    n2 = tuple(k2 * a - b for a, b in zip(m2, m1))
    n3 = tuple(k3 * a - b for a, b in zip(m3, m1))
    flat2 = n2[0] ** 2 + n2[1] ** 2
    flat3 = n3[0] ** 2 + n3[1] ** 2
    if flat2 < 1e-9 or flat3 < 1e-9:
        return None
    scale = max(image_size)
    weak2 = abs(n2[2]) * scale < 2e-3 * math.sqrt(flat2)   # diese Kante liegt parallel zur Bildebene
    weak3 = abs(n3[2]) * scale < 2e-3 * math.sqrt(flat3)
    if weak2 and weak3:
        return math.sqrt(flat2 / flat3)  # keine Perspektive: gewöhnliches Seitenverhältnis
    if weak2 or weak3:
        # nur um eine Achse gekippt: Die Brennweite lässt sich nicht bestimmen – übliche
        # Handykamera annehmen (Brennweite etwa 0,8 × längere Bildseite)
        f2 = (0.8 * scale) ** 2
    else:
        f2 = -(n2[0] * n3[0] + n2[1] * n3[1]) / (n2[2] * n3[2])
        if not (0.05 * scale) ** 2 < f2 < (50 * scale) ** 2:
            return None
    ratio2 = (flat2 / f2 + n2[2] ** 2) / (flat3 / f2 + n3[2] ** 2)
    return math.sqrt(ratio2) if 0.01 < ratio2 < 10000 else None


def perspective_size(corners, image_size=None) -> tuple[int, int]:
    """Zielgröße für eine Entzerrung. Die Pixelzahl richtet sich nach den Kantenlängen des
    aufgezogenen Vierecks, das Seitenverhältnis – wenn die Bildgröße bekannt ist – nach der
    geschätzten Perspektive."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
    w = (math.hypot(x1 - x0, y1 - y0) + math.hypot(x2 - x3, y2 - y3)) / 2
    h = (math.hypot(x3 - x0, y3 - y0) + math.hypot(x2 - x1, y2 - y1)) / 2
    ratio = perspective_ratio(corners, image_size) if image_size else None
    if ratio and 0.5 < ratio / max(w / max(h, 1e-9), 1e-9) < 2.0:  # nur plausible Korrekturen
        area = w * h
        w, h = math.sqrt(area * ratio), math.sqrt(area / ratio)
    return max(2, round(w)), max(2, round(h))


def _geom(im: Image.Image, op) -> Image.Image:
    kind = op[0]
    if kind == "rot":
        return im.transpose(_ROT[op[1]]) if op[1] in _ROT else im
    if kind == "flip":
        return im.transpose(Image.Transpose.FLIP_LEFT_RIGHT if op[1] == "h"
                            else Image.Transpose.FLIP_TOP_BOTTOM)
    if kind == "persp":
        x0, y0, x1, y1, x2, y2, x3, y3, w, h = op[1:11]
        if w < 2 or h < 2:
            return im
        coef = _homography([(0, 0), (w, 0), (w, h), (0, h)], [(x0, y0), (x1, y1), (x2, y2), (x3, y3)])
        if coef is None:
            return im
        return im.transform((w, h), Image.Transform.PERSPECTIVE, coef,
                            resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255, 0))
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


def _chroma(rgb: Image.Image) -> Image.Image:
    """Farbdifferenzen der Kanäle. Helligkeit fällt dabei heraus – Schatten und Lichtflecken
    auf einem einfarbigen Untergrund behalten annähernd denselben Wert."""
    r, g, b = rgb.split()
    return Image.merge("RGB", tuple(ImageChops.subtract(x, y, 2, 128) for x, y in ((r, b), (r, g), (g, b))))


def _color_mask(rgb: Image.Image, color, tolerance: int, chroma: bool = False) -> Image.Image:
    if chroma:
        rgb = _chroma(rgb)
        color = _chroma(Image.new("RGB", (1, 1), tuple(color))).getpixel((0, 0))
        tolerance = tolerance // 2  # die Differenzen sind halbiert gespeichert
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


def background_mask(im: Image.Image, tolerance: int, connected: bool, color=None,
                    chroma: bool = False, smooth: int = 0) -> Image.Image:
    """L-Maske, 255 = Hintergrund. `chroma` vergleicht nur den Farbton, `smooth` glättet
    die Maske (Mehrheitsfilter) gegen Fasern, Rauschen und ausgefranste Kanten."""
    mask = _color_mask(im.convert("RGB"), color or detect_background(im), tolerance, chroma)
    if smooth > 0:
        mask = _banded(mask, "median", 2 * int(smooth) + 1, int(smooth))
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

_BAND_WORKERS = []  # je Filterprozess eine eigene Leitung, keine gemeinsamen Warteschlangen
POOL_ENABLED = False  # nur der Trace-Prozess darf Hilfsprozesse starten
try:  # Anzahl aus den Einstellungen der App, sonst alle Kerne
    CORES = max(1, min(os.cpu_count() or 1, int(os.environ.get("SVGTRACER_CORES", "0")) or (os.cpu_count() or 1)))
except ValueError:
    CORES = max(1, os.cpu_count() or 1)


def _pool_guard():
    """Hilfsprozesse beenden sich, sobald ihr Trace-Prozess verschwindet (er wird bei jeder
    neuen Regleränderung abgebrochen)."""
    import threading

    parent = os.getppid()

    def watch():
        while os.getppid() == parent:
            time.sleep(1.0)
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def _band_job(job):
    mode, size, data, kind, arg, top, height = job
    im = Image.frombytes(mode, size, data)
    flt = ImageFilter.MedianFilter(arg) if kind == "median" else ImageFilter.GaussianBlur(arg)
    return im.filter(flt).crop((0, top, size[0], top + height)).tobytes()


def _band_worker(conn):
    """Pro Auftrag kommt genau ein Streifen über diese Leitung zurück."""
    _pool_guard()
    with conn:
        try:
            while True:
                job = conn.recv()
                try:
                    result = _band_job(job)
                except Exception as exc:
                    conn.send(f"{type(exc).__name__}: {exc}")
                else:
                    conn.send(result)
                    del result
                del job
        except (EOFError, OSError):
            return  # Trace beendet oder abgebrochen


def _band_connections(count: int):
    """Erst bei einem großen Filter starten und für weitere Filter wiederverwenden.
    Der Trace darf jederzeit hart abgebrochen werden. Pipes brauchen im Gegensatz zu
    multiprocessing.Pool keine benannten Semaphoren, die dabei zurückbleiben könnten."""
    import multiprocessing
    ctx = multiprocessing.get_context("spawn")
    while len(_BAND_WORKERS) < count:
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=_band_worker, args=(child,), daemon=True)
        try:
            proc.start()
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        _BAND_WORKERS.append((proc, parent))
    return [conn for _, conn in _BAND_WORKERS[:count]]


def close_pool():
    for _, conn in _BAND_WORKERS:
        conn.close()
    deadline = time.monotonic() + 0.5
    for proc, _ in _BAND_WORKERS:
        proc.join(max(0, deadline - time.monotonic()))
        if proc.is_alive():
            proc.kill()
            proc.join()
        proc.close()
    _BAND_WORKERS.clear()


def _banded(im: Image.Image, kind: str, arg, margin: int) -> Image.Image:
    """Filtert das Bild in Streifen auf allen Kernen. Pillow rechnet Filter auf einem Kern
    und hält dabei die Python-Sperre, deshalb echte Prozesse statt Threads."""
    flt = ImageFilter.MedianFilter(arg) if kind == "median" else ImageFilter.GaussianBlur(arg)
    w, h = im.size
    cost = w * h * (arg * arg if kind == "median" else 4)
    bands = min(CORES, h // max(64, 4 * margin + 1))
    if not POOL_ENABLED or bands < 2 or cost < 60_000_000:
        return im.filter(flt)
    edges = [round(h * i / bands) for i in range(bands + 1)]
    try:
        conns = _band_connections(bands)
        for i, conn in enumerate(conns):
            y0, y1 = edges[i], edges[i + 1]
            a, b = max(0, y0 - margin), min(h, y1 + margin)
            part = im.crop((0, a, w, b))
            conn.send((part.mode, part.size, part.tobytes(), kind, arg, y0 - a, y1 - y0))
        out = Image.new(im.mode, im.size)
        for i, conn in enumerate(conns):
            data = conn.recv()
            if isinstance(data, str):
                raise RuntimeError(data)
            out.paste(Image.frombytes(im.mode, (w, edges[i + 1] - edges[i]), data), (0, edges[i]))
        return out
    except BaseException:
        close_pool()  # keine verspätete Antwort beim nächsten Auftrag übernehmen
        raise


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
        rgb = _banded(rgb, "median", 2 * int(p["median"]) + 1, int(p["median"]))
    if p["blur"] > 0:
        rgb = _banded(rgb, "blur", float(p["blur"]), int(4 * p["blur"]) + 3)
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
        mode="polygon" if p["mode"] == "cad" else p["mode"],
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
    shapes: dict = field(default_factory=dict)    # erkannte Formen {Art: Anzahl}

    def total_mm(self) -> tuple[float, float] | None:
        if not self.width_mm:
            return None
        ow, oh = self.out_size
        k = self.width_mm / ow
        return (ow + 2 * self.cut_margin) * k, (oh + 2 * self.cut_margin) * k

    @property
    def node_count(self) -> int:
        return sum(len(_NODE_RE.findall(el)) for _, el in self.paths)


PREP_KEYS = ("_gray", "invert", "brightness", "contrast", "saturation", "median", "blur",
             "scale", "sharpen")
DRAFT_SOURCE = 2_000_000   # Schnellvorschau: Bild höchstens so viele Pixel …
DRAFT_TRACE = 1_200_000    # … und getract in höchstens so vielen


def needs_draft(size: tuple[int, int], p: dict) -> bool:
    """Lohnt sich eine Schnellvorschau, bevor in voller Auflösung getract wird?"""
    px = size[0] * size[1]
    trace = min(MAX_TRACE_PIXELS, px * (p["scale"] / 100) ** 2)
    return trace > 2.5 * DRAFT_TRACE or (px > 2 * DRAFT_SOURCE and (p["median"] > 0 or p.get("bg_smooth", 0) > 0))


def draft_setup(size: tuple[int, int], p: dict) -> tuple[float, dict]:
    """Verkleinerungsfaktor fürs Bild und passend umgerechnete Einstellungen."""
    w, h = size
    g = min(1.0, (DRAFT_SOURCE / (w * h)) ** 0.5)
    full = p["scale"] / 100
    s = min(full / g, (DRAFT_TRACE / (w * g * h * g)) ** 0.5)
    q = g * s / full  # Maßstab der Vorschau gegenüber dem endgültigen Trace
    d = dict(p)
    d["scale"] = s * 100
    d["median"] = max(1, round(p["median"] * g)) if p["median"] > 0 else 0
    d["blur"] = p["blur"] * g
    d["bg_smooth"] = max(1, round(p.get("bg_smooth", 0) * g)) if p.get("bg_smooth", 0) > 0 else 0
    d["filter_speckle"] = max(1, round(p["filter_speckle"] * q)) if p["filter_speckle"] > 0 else 0
    d["simplify"] = p["simplify"] * q
    d["cad_tolerance"] = max(1.0, p["cad_tolerance"] * q)
    d["center_spur"] = max(1, round(p["center_spur"] * q))
    return g, d


def run_trace(src: Image.Image, p: dict, bg_mask: Image.Image | None = None,
              pre: Image.Image | None = None) -> TraceResult:
    t0 = time.perf_counter()
    im = pre if pre is not None else preprocess(src, p, bg_mask)
    regions = p.get("_regions") or ()
    if regions:  # lokale Bereiche werden getrennt getract; im Haupt-Trace bleiben sie leer
        im = im.copy()
        f = im.width / src.width
        for (x0, y0, x1, y1), _ in regions:
            box = (round(x0 * f), round(y0 * f), round(x1 * f), round(y1 * f))
            if box[2] > box[0] and box[3] > box[1]:
                im.paste((0, 0, 0, 0), box)
        res = _trace_image(src, p, im)
        res = _add_regions(res, src, p, bg_mask, regions)
    else:
        res = _trace_image(src, p, im)
    res.elapsed = time.perf_counter() - t0
    return res


def _add_regions(res: "TraceResult", src: Image.Image, p: dict, bg_mask, regions) -> "TraceResult":
    paths = list(res.paths)
    shapes = dict(res.shapes)
    k = res.trace_size[0] / src.width
    prec = max(1, int(p["path_precision"]))
    for (x0, y0, x1, y1), items in regions:
        box = (max(0, int(x0)), max(0, int(y0)), min(src.width, int(x1)), min(src.height, int(y1)))
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            continue
        rp = {**DEFAULTS, **{key: v for key, v in dict(items).items() if key in DEFAULTS}}
        rp["width_mm"] = float(p["width_mm"]) * (box[2] - box[0]) / src.width
        rp = effective_params(rp, (box[2] - box[0], box[3] - box[1]))
        crop = src.crop(box)
        bg = bg_mask.crop(box) if (bg_mask is not None and rp["bg_remove"]) else None
        sub = _trace_image(crop, rp, preprocess(crop, rp, bg))
        f = k / (sub.trace_size[0] / crop.width)
        for fill, el in sub.paths:
            subs = vector.transform_subs(vector.element_subs(el), f, box[0] * k, box[1] * k)
            d = vector.subs_d(subs, prec)
            if not d:
                continue
            if "stroke=" in el:
                paths.append((fill, f'<path d="{d}" fill="none" stroke="{fill}"/>'))
            else:
                paths.append((fill, f'<path d="{d}" fill="{fill}"/>'))
        for kind, n in sub.shapes.items():
            shapes[kind] = shapes.get(kind, 0) + n
    count: Counter = Counter()
    weight: Counter = Counter()
    for fill, el in paths:
        count[fill] += 1
        weight[fill] += len(el)
    res.paths = paths
    res.shapes = shapes
    res.palette = sorted(((c, count[c], weight[c]) for c in count), key=lambda t: -t[2])
    return res


def _trace_image(src: Image.Image, p: dict, im: Image.Image) -> "TraceResult":
    t0 = time.perf_counter()
    if p["clustering"] == "centerline":
        ink = im.convert("L").point([255 if v < p["bw_threshold"] else 0 for v in range(256)])
        ink = ImageChops.darker(ink, im.getchannel("A"))
        lines = vector.centerline(ink, "spline" if p["mode"] == "cad" else p["mode"], float(p["simplify"]), int(p["center_spur"]),
                                  float(p["corner_threshold"]), int(p["path_precision"]))
        paths = [("#000000", f'<path d="{d}" fill="none" stroke="#000000"/>') for d in lines]
        weight = sum(len(el) for _, el in paths)
        palette = [("#000000", len(paths), weight)] if paths else []
        return TraceResult(paths, im.size, src.size, time.perf_counter() - t0, palette)
    px = im
    if p["clustering"] == "bw":
        # Der Schwarzweiß-Modus beachtet keine Transparenz: Entfernter Hintergrund muss weiß sein
        alpha = im.getchannel("A")
        px = Image.composite(im.convert("RGB"), Image.new("RGB", im.size, "#FFFFFF"), alpha).convert("RGBA")
    if p["clustering"] != "bw" and im.getchannel("A").getextrema()[1] == 0:
        # vollständig durchsichtig (leere Zeichenfläche): Der Vektorisierer stürzt dabei ab
        return TraceResult([], im.size, src.size, time.perf_counter() - t0, [])
    svg = vtracer_config(p).convert_pixels(px.tobytes(), px.width, px.height)

    paths: list[tuple[str, str]] = []
    count: Counter = Counter()
    weight: Counter = Counter()
    shapes: dict = {}
    for m in _PATH_RE.finditer(svg):
        el = m.group(0)
        fm = _FILL_RE.search(el)
        fill = fm.group(1).upper() if fm else "#000000"
        if fill == p.get("_drop"):
            continue
        if p["mode"] == "cad":  # Kontur neu zeichnen: Geraden und wenige glatte Kurven
            d = vector.redraw_element_d(vector.element_subs(el), float(p["cad_tolerance"]),
                                        float(p["corner_threshold"]), max(1, int(p["path_precision"])))
            if not d:
                continue
            el = f'<path d="{d}" fill="{fill}"/>'
        if p.get("shapes"):  # Kreise, Rechtecke und Vielecke durch die exakte Form ersetzen
            subs, found = vector.recognize_subs(vector.element_subs(el), float(p["shape_tolerance"]))
            if found:
                el = f'<path d="{vector.subs_d(subs, max(2, int(p["path_precision"])))}" fill="{fill}"/>'
                for kind, n in found.items():
                    shapes[kind] = shapes.get(kind, 0) + n
        paths.append((fill, el))
        count[fill] += 1
        weight[fill] += len(el)
    palette = sorted(((c, count[c], weight[c]) for c in count), key=lambda t: -t[2])
    return TraceResult(paths, im.size, src.size, time.perf_counter() - t0, palette, shapes=shapes)


CUT_ONLY = "__cut__"
NO_EDITS: dict = {"deleted": frozenset(), "moved": {}, "colored": {}, "paths": {}, "added": ()}


def new_edits() -> dict:
    """Änderungen an einzelnen Elementen: gelöscht, verschoben, umgefärbt, Pfad ersetzt
    („paths“: Index -> d) und neu hinzugefügt („added“: [(Farbe, d)], Index ab len(paths))."""
    return {"deleted": set(), "moved": {}, "colored": {}, "paths": {}, "added": []}


def remade(el: str, fill: str, d: str) -> str:
    if "stroke=" in el and 'fill="none"' in el:
        return f'<path d="{d}" fill="none" stroke="{fill}"/>'
    return f'<path d="{d}" fill="{fill}"/>'


def element(res: "TraceResult", edits: dict | None, i: int) -> tuple[str, str] | None:
    """(Ursprungsfarbe, Element) für einen Index – mit ersetztem Pfad bzw. aus „added“."""
    edits = edits or NO_EDITS
    n = len(res.paths)
    if i < n:
        fill, el = res.paths[i]
        d = (edits.get("paths") or {}).get(i)
        return (fill, remade(el, fill, d)) if d is not None else (fill, el)
    added = edits.get("added") or ()
    if i - n < len(added):
        return added[i - n][0], added_element(added[i - n])
    return None


def added_element(item) -> str:
    """Element für einen Eintrag aus „added“: (Farbe, Pfad) ist eine Fläche, (Farbe, Pfad, „line“)
    eine Linie ohne Füllung."""
    color, d = item[0], item[1]
    if len(item) > 2 and item[2] == "line":
        return f'<path d="{d}" fill="none" stroke="{color}"/>'
    return f'<path d="{d}" fill="{color}"/>'



def luminance(color: str) -> float:
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def visible_elements(res: TraceResult, hidden=frozenset(), recolor=None, edits=None):
    """Alle sichtbaren Elemente als (Index, endgültige Farbe, Element, (dx, dy)).
    `hidden` und `only` beziehen sich auf die endgültige Farbe nach dem Umfärben."""
    recolor = recolor or {}
    edits = edits or NO_EDITS
    deleted, moved, colored = edits["deleted"], edits["moved"], edits["colored"]
    replaced = edits.get("paths") or {}
    for i, (fill, el) in enumerate(res.paths):
        if i in deleted:
            continue
        final = colored.get(i) or recolor.get(fill, fill)
        if final in hidden:
            continue
        if i in replaced:
            el = remade(el, fill, replaced[i])
        yield i, final, el, moved.get(i, (0.0, 0.0))
    n = len(res.paths)
    for j, item in enumerate(edits.get("added") or ()):
        i = n + j
        if i in deleted:
            continue
        color = item[0]
        final = colored.get(i) or recolor.get(color, color)
        if final in hidden:
            continue
        yield i, final, added_element(item), moved.get(i, (0.0, 0.0))


def ordered_elements(res: TraceResult, hidden=frozenset(), recolor=None, edits=None, layers=None) -> list:
    """Wie visible_elements, aber in der Reihenfolge der Ebenen (unten zuerst), falls eine
    Ebenenreihenfolge festgelegt ist."""
    items = list(visible_elements(res, hidden, recolor, edits))
    order = (layers or {}).get("order") or ()
    if order:
        rank = {c: n for n, c in enumerate(order)}
        items.sort(key=lambda t: rank.get(t[1], -1))  # stabil: innerhalb der Ebene Trace-Reihenfolge
    return items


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
    layers: dict | None = None,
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
        grouped = bool((layers or {}).get("order")) and not preview
        names = (layers or {}).get("groups") or {}
        open_layer = open_group = None
        for _, final, el, (dx, dy) in ordered_elements(res, hidden, recolor, edits, layers):
            if only is not None and final != only:
                continue
            if grouped and final != open_layer:  # je Ebene eine Gruppe, Gruppen darüber
                if open_layer is not None:
                    parts.append("</g>\n")
                group = names.get(final)
                if group != open_group:
                    if open_group is not None:
                        parts.append("</g>\n")
                    if group is not None:
                        parts.append(f'<g id="gruppe-{_slug(group)}">\n')
                    open_group = group
                parts.append(f'<g id="ebene-{final[1:]}">\n')
                open_layer = final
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
        if open_layer is not None:
            parts.append("</g>\n")
        if open_group is not None:
            parts.append("</g>\n")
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


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-") or "gruppe"


def laser_layers(res: TraceResult, width_mm: float, hidden=frozenset(), recolor=None, edits=None,
                 layers=None, step_mm: float = 0.15) -> list:
    """Alles, was der Laser abfährt, in Millimetern (Y nach unten):
    [(Name, Farbe, Art, [(Punkte, geschlossen)])] mit Art „fill“, „line“ oder „cut“."""
    tw, _ = res.trace_size
    ow, _ = res.out_size
    s = width_mm / tw
    m = res.cut_margin * width_mm / ow  # der Schnittrand verschiebt alles nach rechts unten
    found: dict = {}
    for _, final, el, (dx, dy) in ordered_elements(res, hidden, recolor, edits, layers):
        kind = "line" if "stroke=" in el else "fill"
        target = found.setdefault((final, kind), [])
        for sub in vector.element_subs(el, dx, dy):
            pts = vector.flatten(sub, step_mm / s, 24)
            if len(pts) >= 2:
                target.append(([(x * s + m, y * s + m) for x, y in pts], sub[2]))
    out = [(f"FARBE_{c[1:]}" + ("_LINIE" if kind == "line" else ""), c, kind, lines)
           for (c, kind), lines in found.items() if lines]
    if res.cut:
        cut = [([(x + m, y + m) for x, y in pts], closed) for pts, closed in _cut_lines(res, width_mm / ow, 0.1)]
        out.append(("SCHNITT", res.cut_color, "cut", cut))
    return out


def _cut_lines(res: TraceResult, scale: float, step: float) -> list:
    out = []
    for d in res.cut:
        for sub in vector.parse_d(d):
            out.append(([(x * scale, y * scale) for x, y in vector.flatten(sub, step / scale, 48)], sub[2]))
    return out


def build_dxf(res: TraceResult, width_mm: float, hidden=frozenset(), recolor=None, edits=None,
              layers=None, optimize: bool = False) -> str:
    """DXF in Millimetern (Y nach oben). Je Farbe eine Ebene, die Schnittkontur als „SCHNITT“.
    `optimize` sortiert die Linien jeder Ebene: innen vor außen, kurze Leerfahrten."""
    import laser
    found = laser_layers(res, width_mm, hidden, recolor, edits, layers)
    height = max((y for _, _, _, lines in found for pts, _ in lines for _, y in pts), default=0.0)
    total = res.total_mm()
    if total and res.width_mm and abs(res.width_mm - width_mm) < 1e-6:
        height = max(height, total[1])
    out = []
    for name, color, kind, lines in found:
        if optimize:
            lines = laser.sort_lines(lines)[0]
        flipped = [([(x, height - y) for x, y in pts], closed) for pts, closed in lines]
        out.append((name, 1 if kind == "cut" else vector.aci_for(color), flipped))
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
