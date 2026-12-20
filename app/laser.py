"""Laser-Helfer ohne GUI: Schnittreihenfolge, Zeitabschätzung, Mehrfachanordnung,
Mindeststärkenprüfung und LightBurn-Export. Linien sind (Punkte, geschlossen) in Millimetern."""
from __future__ import annotations

import math
from xml.sax.saxutils import quoteattr

from PIL import Image, ImageChops, ImageDraw, ImageFilter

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
    gx0, gy0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    gx1, gy1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    g = max(4, min(128, int(math.sqrt(n))))
    cw = max((gx1 - gx0) / g, 1e-9)
    ch = max((gy1 - gy0) / g, 1e-9)
    cell = lambda x, y: (min(g - 1, max(0, int((x - gx0) / cw))), min(g - 1, max(0, int((y - gy0) / ch))))
    # Für jede Linie alle geschlossenen Konturen, in denen sie liegt (nicht nur die engste:
    # Konturen können sich auch kreuzen). Das Gitter hält die Zahl der Vergleiche auch bei
    # zehntausenden Linien klein.
    parents: list = [[] for _ in range(n)]
    closed_idx = sorted((i for i in range(n) if lines[i][1] and len(lines[i][0]) >= 3), key=lambda i: area[i])
    cover: dict = {}
    for j in closed_idx:
        (ax, ay), (bx, by) = cell(boxes[j][0], boxes[j][1]), cell(boxes[j][2], boxes[j][3])
        for u in range(ax, bx + 1):
            for v in range(ay, by + 1):
                cover.setdefault((u, v), []).append(j)
    for i in range(n):
        px, py = lines[i][0][0]
        b = boxes[i]
        for j in cover.get(cell(px, py), ()):
            if j == i or area[j] <= area[i]:
                continue
            c = boxes[j]
            if c[0] <= b[0] and c[1] <= b[1] and c[2] >= b[2] and c[3] >= b[3] \
                    and vector.point_in_polygon(px, py, lines[j][0]):
                parents[i].append(j)
    pending = [0] * n  # noch nicht geschnittene Linien im Inneren
    for i in range(n):
        for j in parents[i]:
            pending[j] += 1

    def entry(i, x, y):
        """Bester Einstieg in Linie i von (x, y) aus: (Abstand², Punktindex)."""
        pts, closed = lines[i]
        if closed:
            cand = range(0, len(pts), max(1, len(pts) // 200)) if len(pts) > 400 else range(len(pts))
            k = min(cand, key=lambda q: (pts[q][0] - x) ** 2 + (pts[q][1] - y) ** 2)
            return (pts[k][0] - x) ** 2 + (pts[k][1] - y) ** 2, k
        d0 = (pts[0][0] - x) ** 2 + (pts[0][1] - y) ** 2
        d1 = (pts[-1][0] - x) ** 2 + (pts[-1][1] - y) ** 2
        return (d0, 0) if d0 <= d1 else (d1, -1)

    # Stützpunkte je Linie im Gitter: Die Suche nach der nächsten Linie sieht nur in die Umgebung
    spots: dict = {}
    for i, (pts, closed) in enumerate(lines):
        sample = pts[::max(1, len(pts) // 16)] if closed else (pts[0], pts[-1])
        for c in {cell(x, y) for x, y in sample}:
            spots.setdefault(c, []).append(i)
    todo = set(range(n))
    x, y = start
    out = []
    while todo:
        best = None
        if n <= 600:
            cands = [i for i in todo if not pending[i]]
        else:
            cands, seen = [], set()
            cx, cy = cell(x, y)
            ring, stop = 0, None
            while ring <= g and (stop is None or ring <= stop):
                for u in range(cx - ring, cx + ring + 1):
                    for v in range(cy - ring, cy + ring + 1):
                        if max(abs(u - cx), abs(v - cy)) != ring or not (0 <= u < g and 0 <= v < g):
                            continue
                        bucket = spots.get((u, v))
                        if not bucket:
                            continue
                        alive = [i for i in bucket if i in todo]
                        if len(alive) != len(bucket):
                            spots[(u, v)] = alive
                        for i in alive:
                            if i not in seen and not pending[i]:
                                seen.add(i)
                                cands.append(i)
                if cands and stop is None:
                    stop = ring + 2  # zwei Ringe weiter kann noch etwas Näheres liegen
                ring += 1
            if not cands:
                cands = [i for i in todo if not pending[i]]
        for i in cands:
            dist, k = entry(i, x, y)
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
        for j in parents[i]:
            pending[j] -= 1
    return out, travel(out, start)


def inner_first(lines: list) -> bool:
    """Prüft eine Reihenfolge: Jede geschlossene Kontur kommt erst nach allem, was in ihr liegt."""
    done: list = []
    for pts, closed in lines:
        if closed and len(pts) >= 3:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            done.append((min(xs), min(ys), max(xs), max(ys), pts))
    seen: list = []
    for pts, closed in lines:
        px, py = pts[0]
        for x0, y0, x1, y1, poly in seen:  # liegt diese Linie in einer schon geschnittenen Kontur?
            if poly is not pts and x0 <= px <= x1 and y0 <= py <= y1:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                if x0 <= min(xs) and y0 <= min(ys) and x1 >= max(xs) and y1 >= max(ys) \
                        and (x1 - x0) * (y1 - y0) > (max(xs) - min(xs)) * (max(ys) - min(ys)) \
                        and vector.point_in_polygon(px, py, poly):
                    return False
        if closed and len(pts) >= 3:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            seen.append((min(xs), min(ys), max(xs), max(ys), pts))
    return True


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

def place_point(x: float, y: float, rot: int, w: float, h: float, px: float, py: float) -> tuple[float, float]:
    """Ein Punkt (px, py) des Motivs (Größe w × h) an seinem Platz (x, y) mit Drehung 0/90/180/270."""
    rot = 90 if rot is True else int(rot)
    if rot == 90:
        return x + h - py, y + px
    if rot == 180:
        return x + w - px, y + h - py
    if rot == 270:
        return x + py, y + w - px
    return x + px, y + py


def place_transform(x: float, y: float, rot: int, w: float, h: float) -> str:
    """SVG-Transformation für denselben Platz."""
    rot = 90 if rot is True else int(rot)
    if rot == 90:
        return f"translate({x + h:.3f},{y:.3f}) rotate(90)"
    if rot == 180:
        return f"translate({x + w:.3f},{y + h:.3f}) rotate(180)"
    if rot == 270:
        return f"translate({x:.3f},{y + w:.3f}) rotate(270)"
    return f"translate({x:.3f},{y:.3f})"


def shape_mask(lines: list, w: float, h: float, res: float) -> Image.Image:
    """Maske (Modus „1“) der Fläche, die ein Motiv belegt: alle geschlossenen Konturen gefüllt,
    offene Linien als Strich. Löcher zählen zur Fläche."""
    size = (max(1, math.ceil(w * res)), max(1, math.ceil(h * res)))
    mask = Image.new("1", size, 0)
    draw = ImageDraw.Draw(mask)
    for pts, closed in lines:
        scaled = [(x * res, y * res) for x, y in pts]
        if closed and len(scaled) >= 3:
            draw.polygon(scaled, fill=1, outline=1)
        elif len(scaled) >= 2:
            draw.line(scaled, fill=1, width=max(1, round(res)))
    return mask


def nest_shapes(lines: list, item_w: float, item_h: float, sheet_w: float, sheet_h: float, gap: float,
                margin: float, count: int = 0, rotate: bool = True, max_px: int = 420,
                limit: int = 2000) -> tuple[list, float]:
    """Ordnet Kopien nach ihrer tatsächlichen Form an: Jede Kopie rückt so weit nach oben links,
    wie es die schon gelegten zulassen – in vier Drehungen, sodass sie ineinandergreifen können.
    Liefert ([(x, y, Drehung in Grad)], belegte Fläche eines Motivs in mm²)."""
    inner_w, inner_h = sheet_w - 2 * margin, sheet_h - 2 * margin
    if inner_w <= 0 or inner_h <= 0 or item_w <= 0 or item_h <= 0:
        return [], 0.0
    res = max(0.2, min(4.0, max_px / max(inner_w, inner_h)))
    base = shape_mask(lines, item_w, item_h, res)
    area = sum(base.convert("L").point(lambda v: 1 if v else 0).getdata()) / (res * res)
    pad = max(0, math.ceil(gap * res / 2))
    grown = Image.new("1", (base.width + 2 * pad, base.height + 2 * pad), 0)
    grown.paste(base, (pad, pad))
    if pad:
        grown = grown.convert("L").filter(ImageFilter.MaxFilter(2 * pad + 1)).point(lambda v: 255 if v else 0).convert("1")
    turn = {0: None, 90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    angles = (0, 90, 180, 270) if rotate else (0, 180)
    parts = {a: (grown if turn[a] is None else grown.transpose(turn[a])) for a in angles}
    stamps = {a: (base if turn[a] is None else base.transpose(turn[a])) for a in angles}
    sw, sh = math.floor(inner_w * res), math.floor(inner_h * res)
    occupied = Image.new("1", (sw + 2 * pad, sh + 2 * pad), 0)   # um pad größer: der halbe Abstand darf über den Rand
    pointer = {a: 0 for a in angles}  # Suchposition je Drehung; belegt wird nur mehr, nie weniger
    spans = {}
    for a, part in parts.items():
        nx, ny = occupied.width - part.width + 1, occupied.height - part.height + 1
        spans[a] = (nx, ny) if nx > 0 and ny > 0 else (0, 0)
    places: list = []
    want = count if count > 0 else limit
    while len(places) < want:
        best = None
        for a in angles:
            nx, ny = spans[a]
            part = parts[a]
            pos, total = pointer[a], nx * ny
            while pos < total:
                iy, ix = divmod(pos, nx)
                box = (ix, iy, ix + part.width, iy + part.height)
                if ImageChops.logical_and(occupied.crop(box), part).getbbox() is None:
                    break
                pos += 1
            pointer[a] = pos
            if pos < total:
                iy, ix = divmod(pos, nx)
                key = (iy + part.height, ix)  # zuerst die niedrigste Unterkante, dann links
                if best is None or key < best[0]:
                    best = (key, a, ix, iy)
        if best is None:
            break
        _, a, ix, iy = best
        stamp = stamps[a]
        # belegt wird die um den halben Abstand vergrößerte Form: Zwei Kopien halten so den ganzen Abstand
        occupied.paste(1, (ix, iy), parts[a])
        places.append((margin + ix / res, margin + iy / res, a))
        del stamp
    return places, area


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

LIGHTBURN_LAYERS = 30  # LightBurn kennt die Ebenen 00–29


def lightburn_plan(layers: list, limit: int = LIGHTBURN_LAYERS) -> tuple[list, int]:
    """Verteilt die Ebenen auf höchstens `limit` LightBurn-Ebenen. Schnitt- und Linienebenen
    bleiben immer einzeln erhalten; passen nicht alle Gravurebenen hinein, werden die mit den
    wenigsten Linien zu einer Ebene „Weitere Farben“ zusammengelegt. Liefert (Ebenen, Anzahl der
    zusammengelegten)."""
    layers = [l for l in layers if l[3]]
    if len(layers) <= limit:
        return layers, 0
    keep = [n for n, l in enumerate(layers) if l[2] != "fill"]
    fills = [n for n, l in enumerate(layers) if l[2] == "fill"]
    if len(keep) >= limit:  # sehr viele Linienebenen: gleiche Art zusammenlegen
        merged: dict = {}
        for name, color, kind, lines in layers:
            entry = merged.setdefault(kind, [("Schnitt" if kind == "cut" else "Linien" if kind == "line" else "Gravur"),
                                             color, kind, []])
            entry[3].extend(lines)
        out = [tuple(v) for v in merged.values()]
        return out, len(layers) - len(out)
    room = limit - len(keep) - 1
    by_size = sorted(fills, key=lambda n: -len(layers[n][3]))
    single, rest = set(by_size[:room]), by_size[room:]
    out, extra = [], []
    for n, layer in enumerate(layers):
        if n in single or n in keep:
            out.append(layer)
        else:
            extra.extend(layer[3])
    pos = next((k for k, l in enumerate(out) if l[2] != "fill"), len(out))  # vor Linien und Schnitt
    out.insert(pos, (f"Weitere Farben ({len(rest)})", "#808080", "fill", extra))
    return out, len(rest)


def lightburn(layers: list, settings: dict | None = None) -> str:
    """LightBurn-Projekt (.lbrn2). layers: [(Name, Farbe, Art, Linien)] in mm, Y nach unten –
    LightBurn rechnet Y nach oben, deshalb wird gespiegelt. `settings` je Art („cut“, „line“,
    „fill“): {speed (mm/s), power (%), passes, interval (mm)}."""
    settings = settings or {}
    layers, _ = lightburn_plan(layers)
    height = max((y for _, _, _, lines in layers for pts, _ in lines for _, y in pts), default=0.0)
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n',
           '<LightBurnProject AppVersion="1.4.00" FormatVersion="1" MaterialHeight="0" '
           'MirrorX="False" MirrorY="False">\n']
    for index, (name, _color, kind, _lines) in enumerate(layers):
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
    for index, (_name, _color, _kind, lines) in enumerate(layers):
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
