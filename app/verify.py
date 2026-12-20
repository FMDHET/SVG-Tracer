"""Exportprüfung ohne GUI: liest eine geschriebene SVG-, DXF- oder LightBurn-Datei wieder ein und
vergleicht sie mit dem, was hätte geschrieben werden sollen (Anzahl der Pfade, Maße, Länge)."""
from __future__ import annotations

import math
import os
import xml.etree.ElementTree as ET

import svgimport
import vector


def _summary(lines: list, layers: int) -> dict:
    """lines: [(Punkte in mm, geschlossen)]"""
    xs = [x for pts, _ in lines for x, _ in pts]
    ys = [y for pts, _ in lines for _, y in pts]
    return {
        "subpaths": len(lines),
        "open": sum(1 for _, closed in lines if not closed),
        "layers": layers,
        "width_mm": (max(xs) - min(xs)) if xs else 0.0,
        "height_mm": (max(ys) - min(ys)) if ys else 0.0,
        "length_mm": sum(vector.path_length(pts, closed) for pts, closed in lines),
    }


def expected(layers: list) -> dict:
    """Soll-Werte aus den Laser-Ebenen [(Name, Farbe, Art, Linien in mm)]."""
    lines = [line for _, _, _, ls in layers for line in ls if len(line[0]) >= 2]
    return _summary(lines, sum(1 for l in layers if l[3]))


def read_svg(text: str, unit_mm: float | None = None) -> dict:
    """`unit_mm`: Millimeter je Zeichnungseinheit, falls die SVG ihre Größe in Pixeln angibt."""
    data = svgimport.load(text)
    vw, _ = data["size"]
    if data["width_mm"]:
        s = data["width_mm"] / vw
    elif unit_mm:
        s = unit_mm
    else:
        raise ValueError("Die SVG nennt keine Breite in Millimetern.")
    lines, colors = [], set()
    for color, el in data["paths"]:
        colors.add((color, "stroke=" in el))
        for sub in vector.element_subs(el):
            pts = vector.flatten(sub, 0.15 / s, 24)
            if len(pts) >= 2:
                lines.append(([(x * s, y * s) for x, y in pts], sub[2]))
    out = _summary(lines, len(colors))
    out["skipped"] = svgimport.notes_text({k: v for k, v in data["notes"].items() if k != "stroke"})
    out["in_mm"] = bool(data["width_mm"])
    return out


def read_dxf(text: str) -> dict:
    rows = text.split("\n")
    pairs = [(rows[i].strip(), rows[i + 1].strip()) for i in range(0, len(rows) - 1, 2)]
    if not pairs or pairs[-1] != ("0", "EOF"):
        raise ValueError("Die DXF-Datei endet nicht mit EOF – sie ist unvollständig.")
    lines, layers = [], set()
    cur = None
    x = None
    for code, value in pairs:
        if code == "0":
            if cur is not None and value == "SEQEND":
                lines.append((cur["pts"], cur["closed"]))
                cur = None
            elif value == "POLYLINE":
                cur = {"pts": [], "closed": False, "vertex": False}
            elif value == "VERTEX" and cur is not None:
                cur["vertex"] = True
        elif cur is not None:
            if code == "8":
                layers.add(value)
            elif code == "70" and not cur["vertex"]:
                cur["closed"] = bool(int(value) & 1)
            elif code == "10" and cur["vertex"]:
                x = float(value)
            elif code == "20" and cur["vertex"] and x is not None:
                cur["pts"].append((x, float(value)))
                x = None
    if cur is not None:
        raise ValueError("Ein Linienzug in der DXF-Datei ist nicht abgeschlossen.")
    return _summary(lines, len(layers))


def read_lightburn(text: str) -> dict:
    root = ET.fromstring(text)
    if root.tag != "LightBurnProject":
        raise ValueError("Keine LightBurn-Projektdatei.")
    lines, used = [], set()
    defined = {c.find("index").get("Value") for c in root.findall("CutSetting") if c.find("index") is not None}
    for shape in root.iter("Shape"):
        verts = shape.find("VertList")
        prims = shape.find("PrimList")
        if verts is None or not verts.text:
            continue
        pts = []
        for chunk in verts.text.split("V")[1:]:
            a, b = chunk.split("c")[0].split()[:2]
            pts.append((float(a), float(b)))
        closed = bool(prims is not None and prims.text and prims.text.rstrip().endswith(" 0") and len(pts) > 2)
        lines.append((pts, closed))
        used.add(shape.get("CutIndex"))
    out = _summary(lines, len(used))
    out["undefined_layers"] = sorted(used - defined)
    return out


def check(path: str, want: dict, tol_mm: float = 0.3, unit_mm: float | None = None) -> dict:
    """Liest die Datei und vergleicht. Liefert {„ok“, „problems“: [Text], „found“, „want“}."""
    problems: list[str] = []
    found: dict = {}
    ext = os.path.splitext(path)[1].lower()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if not text.strip():
            raise ValueError("Die Datei ist leer.")
        found = read_svg(text, unit_mm) if ext == ".svg" else read_dxf(text) if ext == ".dxf" else read_lightburn(text)
    except (OSError, ValueError, ET.ParseError, IndexError) as exc:
        return {"ok": False, "problems": [f"Die Datei lässt sich nicht wieder einlesen: {exc}"], "found": {}, "want": want}
    num = lambda v: f"{v:.1f}".replace(".", ",")
    if found["subpaths"] != want["subpaths"]:
        problems.append(f"Anzahl der Pfade: {found['subpaths']} in der Datei, erwartet {want['subpaths']}")
    if found["open"] != want["open"]:
        problems.append(f"Offene Pfade: {found['open']} in der Datei, erwartet {want['open']}")
    for key, label in (("width_mm", "Breite"), ("height_mm", "Höhe")):
        limit = max(tol_mm, 0.003 * want[key])
        if abs(found[key] - want[key]) > limit:
            problems.append(f"{label}: {num(found[key])} mm in der Datei, erwartet {num(want[key])} mm")
    if want["length_mm"] > 0 and abs(found["length_mm"] - want["length_mm"]) > max(1.0, 0.01 * want["length_mm"]):
        problems.append(f"Gesamtlänge der Pfade: {num(found['length_mm'])} mm in der Datei, "
                        f"erwartet {num(want['length_mm'])} mm")
    if ext != ".svg" and found["layers"] != want["layers"]:
        problems.append(f"Ebenen: {found['layers']} in der Datei, erwartet {want['layers']}")
    if found.get("undefined_layers"):
        problems.append("Pfade verweisen auf Ebenen ohne Einstellungen: " + ", ".join(found["undefined_layers"]))
    for note in found.get("skipped", ()):
        problems.append("Beim Wiedereinlesen: " + note)
    return {"ok": not problems, "problems": problems, "found": found, "want": want}


def text(result: dict) -> str:
    f = result["found"]
    if not f:
        return "nicht lesbar"
    num = lambda v: f"{v:.1f}".replace(".", ",")
    return (f"{f['subpaths']} Pfade, {num(f['width_mm'])} × {num(f['height_mm'])} mm"
            + (f", {f['open']} offen" if f["open"] else "")
            + (", Größe in der Datei in Pixeln" if f.get("in_mm") is False else ""))
