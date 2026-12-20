"""Liest eine vorhandene SVG so ein, dass sie wie ein Trace-Ergebnis weiterbearbeitet werden
kann: Pfade und Grundformen mit Füllung oder Kontur, Gruppen-Transformationen inklusive."""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

import vector

_NUM = re.compile(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")
_LEN = re.compile(r"^\s*([-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?)\s*([a-z%]*)\s*$")
_TRANSFORM = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")
_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6}
_NAMES = {"black": "#000000", "white": "#FFFFFF", "red": "#FF0000", "green": "#008000", "lime": "#00FF00",
          "blue": "#0000FF", "yellow": "#FFFF00", "gray": "#808080", "grey": "#808080", "silver": "#C0C0C0",
          "orange": "#FFA500", "purple": "#800080", "cyan": "#00FFFF", "aqua": "#00FFFF",
          "magenta": "#FF00FF", "fuchsia": "#FF00FF", "brown": "#A52A2A", "navy": "#000080",
          "maroon": "#800000", "olive": "#808000", "teal": "#008080", "pink": "#FFC0CB"}
_SKIP = {"defs", "clipPath", "mask", "symbol", "pattern", "marker", "metadata", "style", "title", "desc",
         "linearGradient", "radialGradient", "filter"}
_STYLE_KEYS = ("fill", "stroke", "display", "visibility", "font-family", "font-size", "font-weight",
               "font-style", "text-anchor")
_HREF = ("href", "{http://www.w3.org/1999/xlink}href")
# Was beim Import nicht oder nur vereinfacht übernommen wird – Schlüssel für „notes“
NOTE_TEXT = {
    "text": "Texte wurden nicht übernommen",
    "text_converted": "Texte wurden in Pfade umgewandelt (Schriftart kann abweichen)",
    "image": "eingebettete Bilder wurden ausgelassen",
    "gradient": "Verläufe wurden durch ihre erste Farbe ersetzt",
    "pattern": "Musterfüllungen wurden durch Schwarz ersetzt",
    "clip": "Beschneidungspfade wurden nicht angewendet",
    "mask": "Masken wurden nicht angewendet",
    "filter": "Filtereffekte wurden nicht angewendet",
    "stroke": "Konturen an gefüllten Formen wurden weggelassen",
    "opacity": "Transparenz wurde nicht übernommen",
    "use": "Verweise auf nicht vorhandene Elemente wurden ausgelassen",
    "broken": "fehlerhafte Formen wurden ausgelassen",
}
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mul(m, n):
    """m · n – erst n, dann m anwenden."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2,
            a * e2 + c * f2 + e, b * e2 + d * f2 + f)


def _transform(text: str | None):
    m = IDENTITY
    for name, args in _TRANSFORM.findall(text or ""):
        v = [float(x) for x in _NUM.findall(args)]
        if name == "matrix" and len(v) == 6:
            t = tuple(v)
        elif name == "translate" and v:
            t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale" and v:
            t = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate" and v:
            c, s = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            t = (c, s, -s, c, 0, 0)
            if len(v) == 3:
                t = _mul(_mul((1, 0, 0, 1, v[1], v[2]), t), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "skewX" and v:
            t = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == "skewY" and v:
            t = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        else:
            continue
        m = _mul(m, t)
    return m


def _color(value: str | None) -> str | None:
    """„#RRGGBB“, None für „none“/unbekannt."""
    if value is None:
        return None
    v = value.strip().lower()
    if v in ("none", "transparent", ""):
        return None
    if v == "currentcolor":
        return "#000000"
    if v.startswith("#"):
        h = v[1:]
        if len(h) in (3, 4):
            h = "".join(ch * 2 for ch in h[:3])
        if len(h) >= 6 and all(ch in "0123456789abcdef" for ch in h[:6]):
            return "#" + h[:6].upper()
        return None
    if v.startswith("rgb"):
        parts = re.findall(r"[-+]?\d*\.?\d+%?", v)
        if len(parts) >= 3:
            rgb = [round(float(p[:-1]) * 2.55) if p.endswith("%") else round(float(p)) for p in parts[:3]]
            return "#" + "".join(f"{max(0, min(255, c)):02X}" for c in rgb)
        return None
    return _NAMES.get(v, "#000000" if v.startswith("url(") else None)


def _length_mm(text: str | None):
    """(Zahl, Millimeter oder None bei Pixeln/ohne Einheit)."""
    m = _LEN.match(text or "")
    if not m:
        return None, None
    value, unit = float(m.group(1)), m.group(2)
    if unit in _MM:
        return value, value * _MM[unit]
    return (None, None) if unit == "%" else (value, None)


class _Scanner:
    def __init__(self, d: str):
        self.d, self.i, self.n = d, 0, len(d)

    def _skip(self):
        while self.i < self.n and self.d[self.i] in " \t\r\n,":
            self.i += 1

    def command(self):
        self._skip()
        if self.i < self.n and self.d[self.i].isalpha():
            self.i += 1
            return self.d[self.i - 1]
        return None

    def more(self) -> bool:
        self._skip()
        return self.i < self.n and not self.d[self.i].isalpha()

    def number(self) -> float:
        self._skip()
        m = _NUM.match(self.d, self.i)
        if not m:
            raise ValueError("Zahl erwartet")
        self.i = m.end()
        return float(m.group(0))

    def flag(self) -> float:
        self._skip()
        if self.i < self.n and self.d[self.i] in "01":
            self.i += 1
            return float(self.d[self.i - 1])
        raise ValueError("Flag erwartet")


def _arc(x0, y0, rx, ry, phi, large, sweep, x, y) -> list:
    """Ellipsenbogen als kubische Béziersegmente (x1, y1, x2, y2, x, y)."""
    if rx == 0 or ry == 0 or (x0 == x and y0 == y):
        return [(x, y)]
    rx, ry = abs(rx), abs(ry)
    cp, sp = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (x0 - x) / 2, (y0 - y) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = x1p * x1p / (rx * rx) + y1p * y1p / (ry * ry)
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx, cy = cp * cxp - sp * cyp + (x0 + x) / 2, sp * cxp + cp * cyp + (y0 + y) / 2
    t1 = math.atan2((y1p - cyp) / ry, (x1p - cxp) / rx)
    t2 = math.atan2((-y1p - cyp) / ry, (-x1p - cxp) / rx)
    dt = t2 - t1
    if sweep and dt < 0:
        dt += 2 * math.pi
    elif not sweep and dt > 0:
        dt -= 2 * math.pi
    n = max(1, int(math.ceil(abs(dt) / (math.pi / 2) - 1e-9)))
    step = dt / n
    k = 4 / 3 * math.tan(step / 4)
    out = []
    for i in range(n):
        a, b = t1 + i * step, t1 + (i + 1) * step

        def pt(t, ddx=0.0, ddy=0.0):
            ex, ey = rx * math.cos(t) + ddx, ry * math.sin(t) + ddy
            return cp * ex - sp * ey + cx, sp * ex + cp * ey + cy
        p1 = pt(a, -k * rx * math.sin(a), k * ry * math.cos(a))
        p2 = pt(b, k * rx * math.sin(b), -k * ry * math.cos(b))
        p3 = pt(b) if i < n - 1 else (x, y)
        out.append((p1[0], p1[1], p2[0], p2[1], p3[0], p3[1]))
    return out


def parse_path(d: str) -> list:
    """Vollständige SVG-Pfadsyntax -> Teilpfade ((x, y), Segmente, geschlossen), absolut."""
    sc = _Scanner(d)
    subs: list = []
    segs = None
    x = y = sx = sy = 0.0
    last_c = last_q = None
    cmd = sc.command()
    while cmd:
        rel = cmd.islower()
        c = cmd.upper()
        if c == "Z":
            if segs is not None and subs:
                subs[-1][2] = True
            x, y = sx, sy
            segs = None
            last_c = last_q = None
            cmd = sc.command()
            continue
        first = True
        while first or sc.more():
            first = False
            ox, oy = (x, y) if rel else (0.0, 0.0)
            if c == "M":
                x, y = sc.number() + ox, sc.number() + oy
                sx, sy = x, y
                segs = []
                subs.append([(x, y), segs, False])
                c = "L"  # weitere Koordinatenpaare sind Linien
                last_c = last_q = None
                continue
            if segs is None:  # Zeichnen nach Z ohne neues M beginnt am letzten Startpunkt
                segs = []
                subs.append([(x, y), segs, False])
                sx, sy = x, y
            if c == "L":
                x, y = sc.number() + ox, sc.number() + oy
                segs.append((x, y))
                last_c = last_q = None
            elif c == "H":
                x = sc.number() + ox
                segs.append((x, y))
                last_c = last_q = None
            elif c == "V":
                y = sc.number() + oy
                segs.append((x, y))
                last_c = last_q = None
            elif c in ("C", "S"):
                if c == "C":
                    x1, y1 = sc.number() + ox, sc.number() + oy
                else:
                    x1, y1 = (2 * x - last_c[0], 2 * y - last_c[1]) if last_c else (x, y)
                x2, y2 = sc.number() + ox, sc.number() + oy
                x, y = sc.number() + ox, sc.number() + oy
                segs.append((x1, y1, x2, y2, x, y))
                last_c, last_q = (x2, y2), None
            elif c in ("Q", "T"):
                if c == "Q":
                    qx, qy = sc.number() + ox, sc.number() + oy
                else:
                    qx, qy = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
                nx, ny = sc.number() + ox, sc.number() + oy
                segs.append((x + 2 / 3 * (qx - x), y + 2 / 3 * (qy - y),
                             nx + 2 / 3 * (qx - nx), ny + 2 / 3 * (qy - ny), nx, ny))
                x, y = nx, ny
                last_q, last_c = (qx, qy), None
            elif c == "A":
                rx, ry, phi = sc.number(), sc.number(), sc.number()
                large, sweep = sc.flag(), sc.flag()
                nx, ny = sc.number() + ox, sc.number() + oy
                segs.extend(_arc(x, y, rx, ry, phi, bool(large), bool(sweep), nx, ny))
                x, y = nx, ny
                last_c = last_q = None
            else:
                raise ValueError(f"Unbekannter Pfadbefehl „{cmd}“")
        cmd = sc.command()
    return [(s[0], s[1], s[2]) for s in subs if s[1]]


def _apply(subs: list, m) -> list:
    a, b, c, d, e, f = m
    out = []
    for (x, y), segs, closed in subs:
        new = []
        for s in segs:
            new.append(tuple(v for i in range(0, len(s), 2)
                             for v in (a * s[i] + c * s[i + 1] + e, b * s[i] + d * s[i + 1] + f)))
        out.append(((a * x + c * y + e, b * x + d * y + f), new, closed))
    return out


def _shape(tag: str, el) -> list:
    g = lambda key, default=0.0: (_length_mm(el.get(key))[0] or default)
    if tag == "path":
        return parse_path(el.get("d") or "")
    if tag == "rect":
        x, y, w, h = g("x"), g("y"), g("width"), g("height")
        if w <= 0 or h <= 0:
            return []
        rx, ry = el.get("rx"), el.get("ry")
        rx = _length_mm(rx)[0] if rx else None
        ry = _length_mm(ry)[0] if ry else None
        rx = min(w / 2, rx if rx is not None else (ry or 0.0))
        ry = min(h / 2, ry if ry is not None else rx)
        if rx <= 0 or ry <= 0:
            return [((x, y), [(x + w, y), (x + w, y + h), (x, y + h)], True)]
        return parse_path(f"M{x + rx},{y}H{x + w - rx}A{rx},{ry} 0 0 1 {x + w},{y + ry}V{y + h - ry}"
                          f"A{rx},{ry} 0 0 1 {x + w - rx},{y + h}H{x + rx}A{rx},{ry} 0 0 1 {x},{y + h - ry}"
                          f"V{y + ry}A{rx},{ry} 0 0 1 {x + rx},{y}Z")
    if tag in ("circle", "ellipse"):
        cx, cy = g("cx"), g("cy")
        rx, ry = (g("r"), g("r")) if tag == "circle" else (g("rx"), g("ry"))
        return [vector._ellipse_sub(cx, cy, rx, ry, True)] if rx > 0 and ry > 0 else []
    if tag == "line":
        return [((g("x1"), g("y1")), [(g("x2"), g("y2"))], False)]
    if tag in ("polyline", "polygon"):
        v = [float(n) for n in _NUM.findall(el.get("points") or "")]
        pts = list(zip(v[0::2], v[1::2]))
        return [(pts[0], list(pts[1:]), tag == "polygon")] if len(pts) >= 2 else []
    return []


def _style(el, inherited: dict) -> dict:
    out = dict(inherited)
    out.pop("display", None)  # display wird nicht vererbt; der Elternknoten wurde schon geprüft
    for key in _STYLE_KEYS:
        if el.get(key) is not None:
            out[key] = el.get(key)
    rules = inherited.get("_css") or {}
    tag = el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""
    for sel in [tag] + ["." + c for c in (el.get("class") or "").split()] + (["#" + el.get("id")] if el.get("id") else []):
        out.update(rules.get(sel, {}))
    for part in (el.get("style") or "").split(";"):
        if ":" in part:
            key, value = part.split(":", 1)
            if key.strip() in _STYLE_KEYS:
                out[key.strip()] = value.strip()
    return out


def _css_rules(root) -> dict:
    """Einfache Regeln aus <style>: Element-, Klassen- und ID-Selektoren."""
    rules: dict = {}
    for node in root.iter():
        if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == "style" and node.text:
            css = re.sub(r"/\*.*?\*/", "", node.text, flags=re.S)
            for sels, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
                decl = {}
                for part in body.split(";"):
                    if ":" in part:
                        key, value = part.split(":", 1)
                        if key.strip() in _STYLE_KEYS:
                            decl[key.strip()] = value.strip()
                for sel in sels.split(","):
                    sel = sel.strip()
                    if decl and re.fullmatch(r"[.#]?[\w-]+", sel):
                        rules.setdefault(sel, {}).update(decl)
    return rules


def load(text: str, prec: int = 3, text_path=None) -> dict:
    """Liefert {„paths“: [(Farbe, Element)], „size“: (Breite, Höhe) der Zeichenfläche,
    „width_mm“: Breite in mm oder None, „notes“: {Schlüssel aus NOTE_TEXT: Anzahl}}.
    `text_path(text, x, y, family, size, bold, italic) -> (Teilpfade, Vorschub)` wandelt Schrift
    in Pfade um; ohne sie werden Texte ausgelassen und in „notes“ gezählt.
    Wirft ValueError bei unlesbaren Dateien."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Keine gültige SVG-Datei ({exc})") from None
    local = lambda t: t.rsplit("}", 1)[-1] if isinstance(t, str) else ""
    if local(root.tag) != "svg":
        raise ValueError("Die Datei enthält kein <svg>-Element.")
    w_val, w_mm = _length_mm(root.get("width"))
    h_val, _ = _length_mm(root.get("height"))
    box = [float(n) for n in _NUM.findall(root.get("viewBox") or "")]
    if len(box) == 4 and box[2] > 0 and box[3] > 0:
        vx, vy, vw, vh = box
    elif w_val and h_val:
        vx, vy, vw, vh = 0.0, 0.0, w_val, h_val
    else:
        vx = vy = 0.0
        vw = vh = 0.0
    paths: list = []
    extent = [float("inf"), float("inf"), float("-inf"), float("-inf")]
    notes: dict = {}
    ids = {n.get("id"): n for n in root.iter() if n.get("id")}

    def note(key, n=1):
        notes[key] = notes.get(key, 0) + n

    def paint(value, default=None):
        """Farbe einer Füllung/Kontur; Verweise auf Verläufe und Muster werden aufgelöst."""
        if value is None:
            return default
        v = value.strip()
        if v.startswith("url("):
            target = ids.get(v[4:].split(")")[0].strip(" '\"#"))
            seen = set()
            while target is not None and id(target) not in seen:
                seen.add(id(target))
                kind = local(target.tag)
                if kind in ("linearGradient", "radialGradient"):
                    for stop in target:
                        if local(stop.tag) == "stop":
                            c = stop.get("stop-color") or dict(
                                p.split(":", 1) for p in (stop.get("style") or "").split(";") if ":" in p
                            ).get("stop-color")
                            note("gradient")
                            return _color(c) or "#000000"
                    ref = next((target.get(k) for k in _HREF if target.get(k)), None)
                    target = ids.get(ref[1:]) if ref and ref.startswith("#") else None
                    continue
                break
            note("pattern")
            return "#000000"
        return _color(v)

    def add(subs, fill, stroke, m):
        subs = _apply(subs, m)
        bb = vector.bbox(subs)
        if bb:
            extent[0], extent[1] = min(extent[0], bb[0]), min(extent[1], bb[1])
            extent[2], extent[3] = max(extent[2], bb[2]), max(extent[3], bb[3])
        paths.append((fill, stroke, subs))

    def text_runs(node, style, out):
        """Sammelt [Text, Stil, x, y, dx, dy]; die Position gilt für das erste Stück eines Knotens."""
        style = _style(node, style)

        def num(key):
            parts = (node.get(key) or "").replace(",", " ").split()
            return _length_mm(parts[0])[0] if parts else None

        place = [num("x"), num("y"), num("dx") or 0.0, num("dy") or 0.0]

        def emit(content):
            if content and content.strip():
                out.append([" ".join(content.split()) + (" " if content[-1:].isspace() else ""), style, *place])
                place[:] = [None, None, 0.0, 0.0]

        emit(node.text)
        for child in node:
            if local(child.tag) in ("tspan", "textPath", "a"):
                if any(v for v in place):  # Position des Elternknotens an das Kind weitergeben
                    for key, v in zip(("x", "y", "dx", "dy"), place):
                        if v and child.get(key) is None:
                            child.set(key, repr(v))
                    place[:] = [None, None, 0.0, 0.0]
                text_runs(child, style, out)
            emit(child.tail)

    def text(node, m, style):
        if text_path is None:
            note("text")
            return
        runs: list = []
        text_runs(node, style, runs)
        if not runs:
            return
        cx = cy = 0.0
        line: list = []  # (Teilpfade, Stil) seit der letzten festen x-Position
        start = 0.0

        def flush():
            if line:
                anchor = line[0][1].get("text-anchor", "start")
                width = cx - start
                shift = -width / 2 if anchor == "middle" else -width if anchor == "end" else 0.0
                for subs, st in line:
                    fill = paint(st.get("fill"), "#000000")
                    if subs and fill is not None:
                        add(vector.transform_subs(subs, 1.0, shift, 0.0), fill, None, m)
                line.clear()

        done = False
        for content, st, x, y, dx, dy in runs:
            if x is not None:
                flush()
                cx = start = x
            if y is not None:
                cy = y
            cx += dx
            cy += dy
            size = _length_mm(st.get("font-size", "16"))[0] or 16.0
            family = (st.get("font-family") or "").split(",")[0].strip(" '\"")
            bold = str(st.get("font-weight", "")).strip() in ("bold", "bolder", "600", "700", "800", "900")
            italic = st.get("font-style", "") in ("italic", "oblique")
            try:
                subs, adv = text_path(content, cx, cy, family, size, bold, italic)
            except Exception:
                note("text")
                continue
            line.append((subs, st))
            cx += adv
            done = True
        flush()
        if done:
            note("text_converted")

    def walk(node, m, style, depth=0):
        tag = local(node.tag)
        if tag in _SKIP or not tag:
            return
        style = _style(node, style)
        if style.get("display") == "none" or style.get("visibility") == "hidden":
            return
        if node.get("clip-path") or "clip-path" in (node.get("style") or ""):
            note("clip")
        if node.get("mask") or re.search(r"(^|;)\s*mask\s*:", node.get("style") or ""):
            note("mask")
        if node.get("filter") or re.search(r"(^|;)\s*filter\s*:", node.get("style") or ""):
            note("filter")
        m = _mul(m, _transform(node.get("transform")))
        if tag in ("svg", "g", "a", "switch"):
            for child in node:
                walk(child, m, style, depth)
            return
        if tag == "use":
            ref = next((node.get(k) for k in _HREF if node.get(k)), "")
            target = ids.get(ref[1:]) if ref.startswith("#") else None
            if target is None or depth > 12:
                note("use")
                return
            dx = _length_mm(node.get("x"))[0] or 0.0
            dy = _length_mm(node.get("y"))[0] or 0.0
            m2 = _mul(m, (1.0, 0.0, 0.0, 1.0, dx, dy))
            if local(target.tag) == "symbol":
                st = _style(target, style)
                for child in target:
                    walk(child, m2, st, depth + 1)
            else:
                walk(target, m2, style, depth + 1)
            return
        if tag == "image":
            note("image")
            return
        if tag == "text":
            text(node, m, style)
            return
        try:
            subs = _shape(tag, node)
        except (ValueError, IndexError):
            note("broken")
            return
        if not subs:
            return
        fill = paint(style.get("fill"), "#000000")
        stroke = paint(style.get("stroke"))
        if tag in ("line", "polyline"):  # Linien haben keine Fläche
            fill, stroke = None, stroke or "#000000"
        if fill is None and stroke is None:
            return
        if fill is not None and stroke is not None and stroke != fill:
            note("stroke")
        opacity = node.get("opacity") or node.get("fill-opacity")
        if opacity not in (None, "1", "1.0"):
            note("opacity")
        add(subs, fill, stroke, m)

    walk(root, IDENTITY, {"_css": _css_rules(root)})
    if not paths:
        if notes.get("text"):
            raise ValueError("Die SVG enthält nur Text, der sich hier nicht in Pfade umwandeln lässt.")
        raise ValueError("Die SVG enthält keine Pfade oder Formen, die sich bearbeiten lassen.")
    if vw <= 0 or vh <= 0:  # keine Größe angegeben: Ausdehnung des Inhalts
        vx, vy, vw, vh = extent[0], extent[1], extent[2] - extent[0], extent[3] - extent[1]
    if vw <= 0 or vh <= 0:
        raise ValueError("Die SVG hat keine Ausdehnung.")
    out = []
    for fill, stroke, subs in paths:
        d = vector.subs_d(vector.transform_subs(subs, 1.0, -vx, -vy), prec)
        if not d:
            continue
        if fill is not None:
            out.append((fill, f'<path d="{d}" fill="{fill}"/>'))
        else:
            out.append((stroke, f'<path d="{d}" fill="none" stroke="{stroke}"/>'))
    return {"paths": out, "size": (vw, vh), "width_mm": w_mm, "notes": notes}


def notes_text(notes: dict) -> list[str]:
    """Lesbare Hinweise zu dem, was beim Import vereinfacht oder ausgelassen wurde."""
    return [f"{NOTE_TEXT[k]} ({n}×)" for k, n in notes.items() if k in NOTE_TEXT and n]
