"""Laser-Helfer ohne GUI: Schnittreihenfolge, Zeitabschätzung, Mehrfachanordnung,
Mindeststärkenprüfung und LightBurn-Export. Linien sind (Punkte, geschlossen) in Millimetern."""
from __future__ import annotations

import math
from xml.sax.saxutils import quoteattr

from PIL import Image, ImageChops, ImageFilter

import vector


# ------------------------------------------------------------ Reihenfolge

def travel(lines: list, start=(0.0, 0.0)) -> float:
    """Leerfahrt in mm: vom Startpunkt zu jeder Linie, geschlossene enden an ihrem Anfang."""
    x, y = start
    total = 0.0
    for pts, closed in lines:
        if not pts:
            continue
        total += math.hypot(pts[0][0] - x, pts[0][1] - y)
        x, y = pts[0] if closed else pts[-1]
    return total


def cut_length(lines: list) -> float:
    return sum(vector.path_length(pts, closed) for pts, closed in lines if pts)


def sort_lines(lines: list, start=(0.0, 0.0)) -> tuple[list, float]:
    """Ordnet Linien so, dass innen liegende Konturen vor ihrer Außenkontur kommen und die
    Leerfahrten kurz bleiben. Liefert (Linien, Leerfahrt in mm)."""
    lines = [(list(pts), closed) for pts, closed in lines if len(pts) >= 2]
    n = len(lines)
    if n <= 1:
        return lines, travel(lines, start)
    boxes = []
    for pts, _ in lines:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    area = [(b[2] - b[0]) * (b[3] - b[1]) for b in boxes]
    parent = [-1] * n
    if n <= 3000:
        closed_idx = sorted((i for i in range(n) if lines[i][1] and len(lines[i][0]) >= 3), key=lambda i: area[i])
        for i in range(n):  # kleinste umschließende Kontur
            px, py = lines[i][0][0]
            b = boxes[i]
            for j in closed_idx:
                if j == i or area[j] <= area[i]:
                    continue
                c = boxes[j]
                if c[0] <= b[0] and c[1] <= b[1] and c[2] >= b[2] and c[3] >= b[3] \
                        and vector.point_in_polygon(px, py, lines[j][0]):
                    parent[i] = j
                    break
    pending = [0] * n  # noch nicht geschnittene Kinder
    for i in range(n):
        if parent[i] >= 0:
            pending[parent[i]] += 1
    todo = set(range(n))
    x, y = start
    out = []
    while todo:
        best = None
        for i in todo:
            if pending[i]:
                continue
            pts, closed = lines[i]
            if closed:
                if len(pts) > 400:  # grob suchen
                    cand = range(0, len(pts), max(1, len(pts) // 200))
                else:
                    cand = range(len(pts))
                k = min(cand, key=lambda q: (pts[q][0] - x) ** 2 + (pts[q][1] - y) ** 2)
                dist = (pts[k][0] - x) ** 2 + (pts[k][1] - y) ** 2
            else:
                d0 = (pts[0][0] - x) ** 2 + (pts[0][1] - y) ** 2
                d1 = (pts[-1][0] - x) ** 2 + (pts[-1][1] - y) ** 2
                k, dist = (0, d0) if d0 <= d1 else (-1, d1)
            if best is None or dist < best[0]:
                best = (dist, i, k)
        if best is None:  # sollte nicht vorkommen; Rest unverändert anhängen
            out.extend(lines[i] for i in sorted(todo))
            break
        _, i, k = best
        pts, closed = lines[i]
        if closed:
            pts = pts[k:] + pts[:k]
            x, y = pts[0]
        else:
            if k == -1:
                pts = pts[::-1]
            x, y = pts[-1]
        out.append((pts, closed))
        todo.discard(i)
        if parent[i] >= 0:
            pending[parent[i]] -= 1
    return out, travel(out, start)


# ------------------------------------------------------------ Zeit

def estimate(cut_mm: float, travel_mm: float, cut_speed: float, travel_speed: float, passes: int,
             engrave_mm2: float = 0.0, interval: float = 0.1, engrave_speed: float = 100.0,
             engrave_width_mm: float = 0.0) -> dict:
    """Grobe Laufzeit in Sekunden. Geschwindigkeiten in mm/s. Die Gravur wird als
    zeilenweises Füllen gerechnet: Fläche / Zeilenabstand = Fahrweg, plus Wenden."""
    passes = max(1, int(passes))
    cut_s = cut_mm * passes / max(0.1, cut_speed)
    travel_s = travel_mm * passes / max(0.1, travel_speed)
    engrave_s = 0.0
    rows = 0
    if engrave_mm2 > 0 and interval > 0:
        path = engrave_mm2 / interval
        rows = int(engrave_mm2 / interval / max(1.0, engrave_width_mm)) if engrave_width_mm else 0
        engrave_s = path / max(0.1, engrave_speed) + rows * 0.15  # ~0,15 s je Zeilenwechsel
    return {"cut": cut_s, "travel": travel_s, "engrave": engrave_s, "rows": rows,
            "total": cut_s + travel_s + engrave_s}


def fmt_time(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min {s:02d} s"
    return f"{s} s"


# ------------------------------------------------------------ Anordnung

def nest(item_w: float, item_h: float, sheet_w: float, sheet_h: float, gap: float, margin: float,
         count: int = 0, rotate: bool = True) -> list:
    """Raster-Anordnung nach der umschließenden Box. Liefert [(x, y, gedreht)] für die linke
    obere Ecke jedes Motivs; `count` = 0 füllt die Platte. Gedreht = 90° im Uhrzeigersinn."""
    def grid(w, h, x0, y0, x1, y1, rot):
        cols = int((x1 - x0 + gap + 1e-9) // (w + gap)) if w > 0 else 0
        rows = int((y1 - y0 + gap + 1e-9) // (h + gap)) if h > 0 else 0
        return [(x0 + c * (w + gap), y0 + r * (h + gap), rot) for r in range(rows) for c in range(cols)], cols, rows

    x0, y0, x1, y1 = margin, margin, sheet_w - margin, sheet_h - margin
    options = []
    for rot in ((False, True) if rotate else (False,)):
        w, h = (item_h, item_w) if rot else (item_w, item_h)
        main, cols, rows = grid(w, h, x0, y0, x1, y1, rot)
        extra = []
        if rotate and main:  # Reststreifen rechts und unten mit der anderen Ausrichtung füllen
            used_w = cols * (w + gap)
            used_h = rows * (h + gap)
            right, _, _ = grid(h, w, x0 + used_w, y0, x1, y1, not rot)
            below, _, _ = grid(h, w, x0, y0 + used_h, min(x1, x0 + used_w - gap), y1, not rot)
            extra = right + below
        options.append(main + extra)
    best = max(options, key=len)
    return best[:count] if count > 0 else best


# ------------------------------------------------------------ Mindeststärke

def _dilate(mask: Image.Image, r: float) -> Image.Image:
    if r < 0.5:
        return mask
    return mask.filter(ImageFilter.GaussianBlur(r / 2)).point(lambda v: 255 if v > 0 else 0) \
        if r > 12 else mask.filter(ImageFilter.MaxFilter(2 * int(round(r)) + 1))


def thin_marks(mask: Image.Image, min_px: float, cell: int = 10, limit: int = 600) -> list:
    """Stellen, an denen die weiße Fläche der Maske schmaler als `min_px` ist. Liefert
    Mittelpunkte der betroffenen Rasterzellen in Maskenpixeln."""
    r = max(1, int(round(min_px / 2)))
    size = 2 * r + 1
    opened = mask.filter(ImageFilter.MinFilter(size)).filter(ImageFilter.MaxFilter(size))
    thin = ImageChops.subtract(mask, opened)
    # Splitter an schrägen Kanten und Ecken ausblenden: nur dichte Stellen zählen
    dense = thin.filter(ImageFilter.BoxBlur(max(1, r))).point(lambda v: 255 if v > 70 else 0)
    thin = ImageChops.darker(thin, dense)
    small = thin.resize((max(1, thin.width // cell), max(1, thin.height // cell)), Image.BOX)
    out = []
    px = small.load()
    for y in range(small.height):
        for x in range(small.width):
            if px[x, y] > 40:
                out.append(((x + 0.5) * cell, (y + 0.5) * cell))
    if len(out) > limit:
        out = out[::len(out) // limit + 1]
    return out


# ------------------------------------------------------------ LightBurn

def lightburn(layers: list, settings: dict | None = None) -> str:
    """LightBurn-Projekt (.lbrn2). layers: [(Name, Farbe, Art, Linien)] in mm, Y nach unten –
    LightBurn rechnet Y nach oben, deshalb wird gespiegelt. `settings` je Art („cut“, „line“,
    „fill“): {speed (mm/s), power (%), passes, interval (mm)}."""
    settings = settings or {}
    height = max((y for _, _, _, lines in layers for pts, _ in lines for _, y in pts), default=0.0)
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n',
           '<LightBurnProject AppVersion="1.4.00" FormatVersion="1" MaterialHeight="0" '
           'MirrorX="False" MirrorY="False">\n']
    for index, (name, _color, kind, _lines) in enumerate(layers[:30]):
        cfg = {"speed": 100.0, "power": 20.0, "passes": 1, "interval": 0.1, **(settings.get(kind) or {})}
        scan = kind == "fill"
        out.append(f'    <CutSetting type="{"Scan" if scan else "Cut"}">\n'
                   f'        <index Value="{index}"/>\n'
                   f'        <name Value={quoteattr(name)}/>\n'
                   f'        <maxPower Value="{cfg["power"]:g}"/>\n'
                   f'        <maxPower2 Value="{cfg["power"]:g}"/>\n'
                   f'        <speed Value="{cfg["speed"]:g}"/>\n'
                   f'        <numPasses Value="{int(cfg["passes"])}"/>\n'
                   + (f'        <interval Value="{cfg["interval"]:g}"/>\n' if scan else "")
                   + f'        <priority Value="{index}"/>\n'
                   '    </CutSetting>\n')
    for index, (_name, _color, _kind, lines) in enumerate(layers[:30]):
        for pts, closed in lines:
            if len(pts) < 2:
                continue
            verts = "".join(f"V{x:.3f} {height - y:.3f}c0x1c1x1" for x, y in pts)
            n = len(pts)
            prims = "".join(f"L{i} {i + 1}" for i in range(n - 1)) + (f"L{n - 1} 0" if closed else "")
            out.append(f'    <Shape Type="Path" CutIndex="{index}">\n'
                       '        <XForm>1 0 0 1 0 0</XForm>\n'
                       f'        <VertList>{verts}</VertList>\n'
                       f'        <PrimList>{prims}</PrimList>\n'
                       '    </Shape>\n')
    out.append('</LightBurnProject>\n')
    return "".join(out)
