"""Pfad-Geometrie ohne GUI: SVG-Pfade lesen und in Linienzüge wandeln, Schnittpfade prüfen,
Konturen versetzen (Kerf), DXF schreiben und Mittellinien aus einer Strichmaske ziehen."""
from __future__ import annotations

import math
import re

from PIL import Image, ImageMorph

_TOKEN_RE = re.compile(r"([MmLlHhVvCcZz])|(-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
_TRANSLATE_RE = re.compile(r'transform="translate\(\s*(-?[\d.eE+-]+?)[ ,]+(-?[\d.eE+-]+?)\s*\)"')
_D_RE = re.compile(r'\bd="([^"]*)"')
_RUN_RE = re.compile(b"[^\x00]+")

# Ein Teilpfad ist (Startpunkt, Segmente, geschlossen). Ein Segment ist (x, y) für eine
# Linie oder (x1, y1, x2, y2, x, y) für eine kubische Bézierkurve – alles absolut.


def parse_d(d: str, ox: float = 0.0, oy: float = 0.0) -> list:
    items: list[tuple[str, list[float]]] = []
    for m in _TOKEN_RE.finditer(d):
        if m.group(1):
            items.append((m.group(1), []))
        elif items:
            items[-1][1].append(float(m.group(2)))

    subs: list = []
    segs: list | None = None
    x = y = sx = sy = 0.0

    def begin(nx, ny):
        nonlocal segs, x, y, sx, sy
        x, y = sx, sy = nx, ny
        segs = []
        subs.append([(x + ox, y + oy), segs, False])

    for cmd, n in items:
        rel = cmd.islower()
        c = cmd.upper()
        if c == "Z":
            if subs:
                subs[-1][2] = True
            x, y = sx, sy
            segs = None
            continue
        if c == "M":
            for i in range(0, len(n) - 1, 2):
                nx, ny = (x + n[i], y + n[i + 1]) if rel else (n[i], n[i + 1])
                if i == 0:
                    begin(nx, ny)
                else:
                    x, y = nx, ny
                    segs.append((x + ox, y + oy))
            continue
        if segs is None:  # Zeichnen nach Z ohne neues M: gleicher Startpunkt
            begin(x, y)
        if c == "L":
            for i in range(0, len(n) - 1, 2):
                x, y = (x + n[i], y + n[i + 1]) if rel else (n[i], n[i + 1])
                segs.append((x + ox, y + oy))
        elif c == "H":
            for v in n:
                x = x + v if rel else v
                segs.append((x + ox, y + oy))
        elif c == "V":
            for v in n:
                y = y + v if rel else v
                segs.append((x + ox, y + oy))
        elif c == "C":
            for i in range(0, len(n) - 5, 6):
                bx, by = (x, y) if rel else (0.0, 0.0)
                p = (bx + n[i] + ox, by + n[i + 1] + oy, bx + n[i + 2] + ox, by + n[i + 3] + oy,
                     bx + n[i + 4] + ox, by + n[i + 5] + oy)
                x, y = bx + n[i + 4], by + n[i + 5]
                segs.append(p)
    return [tuple(s) for s in subs if s[1]]


def element_offset(el: str) -> tuple[float, float]:
    m = _TRANSLATE_RE.search(el)
    return (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)


def element_subs(el: str, dx: float = 0.0, dy: float = 0.0) -> list:
    m = _D_RE.search(el)
    if not m:
        return []
    ox, oy = element_offset(el)
    return parse_d(m.group(1), ox + dx, oy + dy)


def bbox(subs: list) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for start, segs, _ in subs:
        xs.append(start[0])
        ys.append(start[1])
        for s in segs:
            xs.extend(s[0::2])
            ys.extend(s[1::2])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def flatten(sub, step: float = 1.0, max_n: int = 24) -> list[tuple[float, float]]:
    """Teilpfad als Punktliste. Bei geschlossenen Pfaden wird der Startpunkt nicht wiederholt."""
    (x, y), segs, closed = sub
    pts = [(x, y)]
    for s in segs:
        if len(s) == 2:
            x, y = s
            pts.append((x, y))
            continue
        x1, y1, x2, y2, x3, y3 = s
        length = math.hypot(x1 - x, y1 - y) + math.hypot(x2 - x1, y2 - y1) + math.hypot(x3 - x2, y3 - y2)
        n = max(2, min(max_n, int(length / step) + 1))
        for i in range(1, n + 1):
            t = i / n
            mt = 1 - t
            a, b, c, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
            pts.append((a * x + b * x1 + c * x2 + d * x3, a * y + b * y1 + c * y2 + d * y3))
        x, y = x3, y3
    if closed and len(pts) > 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6:
        pts.pop()
    return pts


def fmt(v: float, prec: int = 2) -> str:
    s = f"{v:.{prec}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def polyline_d(pts, closed: bool, prec: int = 2) -> str:
    out = [f"M{fmt(pts[0][0], prec)},{fmt(pts[0][1], prec)}"]
    out.extend(f"L{fmt(x, prec)},{fmt(y, prec)}" for x, y in pts[1:])
    if closed:
        out.append("Z")
    return "".join(out)


# -------------------------------------------------------------- Vereinfachen

def rdp(pts: list, tol: float) -> list:
    """Ramer-Douglas-Peucker ohne Rekursion."""
    n = len(pts)
    if n < 3 or tol <= 0:
        return list(pts)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a]
        bx, by = pts[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        best, idx = 0.0, -1
        for i in range(a + 1, b):
            px, py = pts[i]
            dist = abs(dx * (ay - py) - dy * (ax - px)) / norm if norm > 1e-9 else math.hypot(px - ax, py - ay)
            if dist > best:
                best, idx = dist, i
        if best > tol:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(pts, keep) if k]


def _smooth(pts: list, closed: bool, radius: int = 2) -> list:
    """Gleitender Mittelwert gegen die Treppchen der Pixelkette."""
    n = len(pts)
    if n < 5:
        return list(pts)
    out = []
    for i in range(n):
        if closed:
            idx = [(i + k) % n for k in range(-radius, radius + 1)]
        else:
            r = min(radius, i, n - 1 - i)
            idx = range(i - r, i + r + 1)
        cnt = len(idx)
        out.append((sum(pts[j][0] for j in idx) / cnt, sum(pts[j][1] for j in idx) / cnt))
    return out


def curve_d(pts: list, closed: bool, corner_deg: float, prec: int = 2) -> str:
    """Catmull-Rom-Spline durch die Punkte als kubische Béziers; Knicke bleiben Ecken."""
    n = len(pts)
    if n < 3:
        return polyline_d(pts, closed and n > 2, prec)

    def tangent(i):
        if closed:
            a, b = pts[(i - 1) % n], pts[(i + 1) % n]
        elif i == 0 or i == n - 1:
            return (0.0, 0.0)
        else:
            a, b = pts[i - 1], pts[i + 1]
        p = pts[i]
        v1 = (p[0] - a[0], p[1] - a[1])
        v2 = (b[0] - p[0], b[1] - p[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 < 1e-9 or l2 < 1e-9:
            return (0.0, 0.0)
        cos = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)))
        if math.degrees(math.acos(cos)) > corner_deg:
            return (0.0, 0.0)
        # Tangente begrenzen, damit kurze Nachbarsegmente nicht überschwingen
        k = min(l1, l2) / max(l1, l2)
        return ((b[0] - a[0]) / 6 * (0.5 + 0.5 * k), (b[1] - a[1]) / 6 * (0.5 + 0.5 * k))

    tan = [tangent(i) for i in range(n)]
    f = lambda v: fmt(v, prec)
    out = [f"M{f(pts[0][0])},{f(pts[0][1])}"]
    last = n if closed else n - 1
    for i in range(last):
        j = (i + 1) % n
        p, q = pts[i], pts[j]
        out.append(f"C{f(p[0] + tan[i][0])},{f(p[1] + tan[i][1])},"
                   f"{f(q[0] - tan[j][0])},{f(q[1] - tan[j][1])},{f(q[0])},{f(q[1])}")
    if closed:
        out.append("Z")
    return "".join(out)


# ------------------------------------------------------------------- Kerf

def offset_closed(pts: list, delta: float) -> list:
    """Verschiebt einen geschlossenen Linienzug um delta nach außen (negativ: nach innen)."""
    clean = [pts[0]]
    for p in pts[1:]:
        if math.hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > 1e-6:
            clean.append(p)
    if len(clean) > 1 and math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) < 1e-6:
        clean.pop()
    n = len(clean)
    if n < 3 or delta == 0:
        return clean
    area = sum(clean[i][0] * clean[(i + 1) % n][1] - clean[(i + 1) % n][0] * clean[i][1] for i in range(n))
    sign = 1.0 if area > 0 else -1.0
    normals = []
    for i in range(n):
        a, b = clean[i], clean[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        normals.append((sign * dy / length, -sign * dx / length))
    out = []
    for i in range(n):
        n1, n2 = normals[i - 1], normals[i]
        mx, my = n1[0] + n2[0], n1[1] + n2[1]
        q = max(0.5, (mx * mx + my * my) / 2)  # Gehrung begrenzen
        out.append((clean[i][0] + mx * delta / q, clean[i][1] + my * delta / q))
    return _drop_loops(out)


def _drop_loops(pts: list, window: int = 48) -> list:
    """Schneidet die kleinen Schlaufen heraus, die beim Versetzen an engen Kurven entstehen."""
    out = list(pts)
    i = 0
    while i < len(out) - 3:
        ax, ay = out[i]
        d1x, d1y = out[i + 1][0] - ax, out[i + 1][1] - ay
        for j in range(i + 2, min(i + window, len(out) - 1)):
            bx, by = out[j]
            d2x, d2y = out[j + 1][0] - bx, out[j + 1][1] - by
            den = d1x * d2y - d1y * d2x
            if abs(den) < 1e-12:
                continue
            t = ((bx - ax) * d2y - (by - ay) * d2x) / den
            u = ((bx - ax) * d1y - (by - ay) * d1x) / den
            if 0 <= t <= 1 and 0 <= u <= 1:
                out[i + 1:j + 1] = [(ax + t * d1x, ay + t * d1y)]
                break
        i += 1
    return out


# ------------------------------------------------------------- Pfadprüfung

def check_polylines(lines: list, eps: float, max_segments: int = 250_000) -> dict:
    """`lines`: Liste von (Punkte, geschlossen). Findet offene Pfade, doppelt liegende
    Linien und Überschneidungen. Marker sind Punkte in denselben Koordinaten."""
    open_marks: list = []
    open_count = 0
    segs: list = []  # (x1, y1, x2, y2, Pfad, Index, Anzahl, geschlossen)
    for pi, (pts, closed) in enumerate(lines):
        if len(pts) < 2:
            continue
        is_closed = closed or math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= eps
        if not is_closed:
            open_count += 1
            open_marks.extend((pts[0], pts[-1]))
        ring = closed and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 1e-9
        count = len(pts) if ring else len(pts) - 1
        for i in range(count):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            segs.append((a[0], a[1], b[0], b[1], pi, i, count, is_closed))

    # doppelte Linien: gleiche Segmente (auf eps gerastert) in mehr als einem Durchlauf
    seen: dict = {}
    dup_pairs: dict = {}
    dup_segments = 0
    for s in segs:
        a = (round(s[0] / eps), round(s[1] / eps))
        b = (round(s[2] / eps), round(s[3] / eps))
        if a == b:
            continue
        key = (a, b) if a < b else (b, a)
        first = seen.get(key)
        if first is None:
            seen[key] = (s[4], s[5])
        elif first[0] != s[4] or 2 < abs(first[1] - s[5]) < s[6] - 2:  # Nachbarn zählen nicht
            dup_segments += 1
            dup_pairs.setdefault((first[0], s[4]), ((s[0] + s[2]) / 2, (s[1] + s[3]) / 2))

    result = {
        "paths": len(lines), "segments": len(segs),
        "open": open_count, "open_marks": open_marks,
        "dup": len(dup_pairs), "dup_segments": dup_segments, "dup_marks": list(dup_pairs.values()),
        "cross": 0, "cross_marks": [], "cross_skipped": False,
    }
    if len(segs) > max_segments or not segs:
        result["cross_skipped"] = bool(segs)
        return result

    total = sum(math.hypot(s[2] - s[0], s[3] - s[1]) for s in segs)
    cell = max(eps * 4, 2.0 * total / len(segs))
    grid: dict = {}
    for idx, s in enumerate(segs):
        x0, x1 = sorted((s[0], s[2]))
        y0, y1 = sorted((s[1], s[3]))
        for cx in range(int(x0 // cell), int(x1 // cell) + 1):
            for cy in range(int(y0 // cell), int(y1 // cell) + 1):
                grid.setdefault((cx, cy), []).append(idx)

    tested: set = set()
    marks: dict = {}
    nseg = len(segs)
    for members in grid.values():
        if len(members) < 2:
            continue
        for ai in range(len(members)):
            i = members[ai]
            a = segs[i]
            for bi in range(ai + 1, len(members)):
                j = members[bi]
                b = segs[j]
                if a[4] == b[4]:
                    gap = abs(a[5] - b[5])
                    if gap <= 1 or (a[7] and gap == a[6] - 1):
                        continue
                key = i * nseg + j if i < j else j * nseg + i
                if key in tested:
                    continue
                tested.add(key)
                d1x, d1y = a[2] - a[0], a[3] - a[1]
                d2x, d2y = b[2] - b[0], b[3] - b[1]
                den = d1x * d2y - d1y * d2x
                if abs(den) < 1e-12:
                    continue
                t = ((b[0] - a[0]) * d2y - (b[1] - a[1]) * d2x) / den
                u = ((b[0] - a[0]) * d1y - (b[1] - a[1]) * d1x) / den
                if 1e-6 < t < 1 - 1e-6 and 1e-6 < u < 1 - 1e-6:
                    px, py = a[0] + t * d1x, a[1] + t * d1y
                    marks.setdefault((round(px / (eps * 4)), round(py / (eps * 4))), (px, py))
    result["cross"] = len(marks)
    result["cross_marks"] = list(marks.values())
    return result


# ---------------------------------------------------------------------- DXF

_ACI = {1: (255, 0, 0), 2: (255, 255, 0), 3: (0, 255, 0), 4: (0, 255, 255), 5: (0, 0, 255),
        6: (255, 0, 255), 7: (0, 0, 0), 8: (128, 128, 128), 9: (192, 192, 192)}


def aci_for(color: str) -> int:
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    return min(_ACI, key=lambda k: (r - _ACI[k][0]) ** 2 + (g - _ACI[k][1]) ** 2 + (b - _ACI[k][2]) ** 2)


def dxf(layers: list) -> str:
    """DXF R12 (ASCII). `layers`: Liste von (Name, ACI-Farbe, [(Punkte, geschlossen), ...])."""
    out = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009", "0", "ENDSEC",
           "0", "SECTION", "2", "TABLES",
           "0", "TABLE", "2", "LTYPE", "70", "1",
           "0", "LTYPE", "2", "CONTINUOUS", "70", "0", "3", "Solid line", "72", "65", "73", "0", "40", "0.0",
           "0", "ENDTAB",
           "0", "TABLE", "2", "LAYER", "70", str(len(layers))]
    for name, aci, _ in layers:
        out += ["0", "LAYER", "2", name, "70", "0", "62", str(aci), "6", "CONTINUOUS"]
    out += ["0", "ENDTAB", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
    for name, _, lines in layers:
        for pts, closed in lines:
            if len(pts) < 2:
                continue
            out += ["0", "POLYLINE", "8", name, "66", "1", "70", "1" if closed else "0"]
            for x, y in pts:
                out += ["0", "VERTEX", "8", name, "10", f"{x:.4f}", "20", f"{y:.4f}"]
            out += ["0", "SEQEND", "8", name]
    out += ["0", "ENDSEC", "0", "EOF"]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------- Mittellinie

def _thinning_luts() -> tuple[bytearray, bytearray]:
    """Zhang-Suen als zwei 3×3-Tabellen. Bit k des Index = Nachbar k, zeilenweise von
    oben links (Bit 4 = Mitte)."""
    first, second = bytearray(512), bytearray(512)
    for i in range(512):
        if not i & 16:
            continue
        n = [(i >> k) & 1 for k in (1, 2, 5, 8, 7, 6, 3, 0)]  # P2..P9 im Uhrzeigersinn ab oben
        total = sum(n)
        turns = sum(1 for k in range(8) if not n[k] and n[(k + 1) % 8])
        removable = 2 <= total <= 6 and turns == 1
        first[i] = 0 if removable and not (n[0] and n[2] and n[4]) and not (n[2] and n[4] and n[6]) else 1
        second[i] = 0 if removable and not (n[0] and n[2] and n[6]) and not (n[0] and n[4] and n[6]) else 1
    return first, second


_LUTS = None


def skeleton(mask: Image.Image, max_rounds: int = 600) -> Image.Image:
    """Dünnt eine L-Maske (≠0 = Strich) auf ein Pixel breite Linien aus."""
    global _LUTS
    if _LUTS is None:
        a, b = _thinning_luts()
        _LUTS = (ImageMorph.MorphOp(lut=a), ImageMorph.MorphOp(lut=b))
    im = mask.point([0] + [255] * 255)
    for _ in range(max_rounds):
        c1, im = _LUTS[0].apply(im)
        c2, im = _LUTS[1].apply(im)
        if not c1 and not c2:
            break
    return im


def _skeleton_chains(skel: Image.Image) -> list:
    """Zerlegt das Skelett in Ketten von Pixeln: (Punkte, geschlossen)."""
    w, h = skel.size
    data = skel.tobytes()
    pts: set = set()
    for y in range(h):
        base = y * w
        for m in _RUN_RE.finditer(data, base, base + w):
            for x in range(m.start() - base, m.end() - base):
                pts.add((x, y))

    adj: dict = {}
    for p in pts:
        x, y = p
        links = [q for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if q in pts]
        for dx in (-1, 1):
            for dy in (-1, 1):  # Diagonale nur, wenn nicht schon über eine Kante verbunden
                if (x + dx, y + dy) in pts and (x + dx, y) not in pts and (x, y + dy) not in pts:
                    links.append((x + dx, y + dy))
        adj[p] = links

    nodes = {p for p, links in adj.items() if len(links) != 2}
    used: set = set()
    visited: set = set()
    chains: list = []
    for node in nodes:
        for nb in adj[node]:
            if (node, nb) in used:
                continue
            chain = [node, nb]
            used.add((node, nb))
            used.add((nb, node))
            prev, cur = node, nb
            while cur not in nodes:
                a, b = adj[cur]
                nxt = b if a == prev else a
                used.add((cur, nxt))
                used.add((nxt, cur))
                chain.append(nxt)
                prev, cur = cur, nxt
            visited.update(chain)
            chains.append((chain, False))
    for p in pts:
        if p in visited or p in nodes:
            continue
        chain = [p]
        visited.add(p)
        prev, cur = p, adj[p][0]
        while cur != p:
            chain.append(cur)
            visited.add(cur)
            a, b = adj[cur]
            prev, cur = cur, (b if a == prev else a)
        chains.append((chain, True))
    return chains


def _prune_and_join(chains: list, spur: int) -> list:
    """Entfernt kurze Stummel an Verzweigungen und fügt Ketten zusammen, die danach nur
    noch zu zweit an einem Knoten hängen."""
    edges = {i: list(c) for i, (c, closed) in enumerate(chains) if not closed}
    loops = [(c, True) for c, closed in chains if closed and len(c) >= max(4, spur)]

    def ends_map():
        m: dict = {}
        for i, c in edges.items():
            m.setdefault(c[0], []).append(i)
            m.setdefault(c[-1], []).append(i)
        return m

    for _ in range(3):
        ends = ends_map()
        drop = []
        for i, c in edges.items():
            d0, d1 = len(ends[c[0]]), len(ends[c[-1]])
            if c[0] == c[-1]:
                continue
            if len(c) < spur and ((d0 == 1 and d1 >= 3) or (d1 == 1 and d0 >= 3)):
                drop.append(i)
            elif d0 == 1 and d1 == 1 and len(c) < max(3, spur // 2):
                drop.append(i)
        for i in drop:
            del edges[i]

        ends = ends_map()
        merged = False
        for node, ids in list(ends.items()):
            ids = ends.get(node, [])
            if len(ids) != 2 or ids[0] == ids[1]:
                continue
            a, b = ids
            ca, cb = edges[a], edges[b]
            if ca[-1] != node:
                ca.reverse()
            if cb[0] != node:
                cb.reverse()
            if ca[-1] != node or cb[0] != node:
                continue
            joined = ca + cb[1:]
            del edges[b]
            edges[a] = joined
            for end in (cb[-1],):
                lst = ends.get(end, [])
                ends[end] = [a if v == b else v for v in lst]
            ends[node] = []
            merged = True
        if not drop and not merged:
            break

    out = loops
    for c in edges.values():
        if len(c) > 3 and c[0] == c[-1]:
            out.append((c[:-1], True))
        elif len(c) >= 2:
            out.append((c, False))
    return out


def centerline(ink: Image.Image, mode: str = "spline", simplify: float = 0.0, spur: int = 10,
               corner_deg: float = 60.0, prec: int = 2) -> list[str]:
    """Mittellinien einer Strichmaske (≠0 = Strich) als Pfaddaten, ein Pfad je Linie."""
    pad = 2
    m = Image.new("L", (ink.width + 2 * pad, ink.height + 2 * pad), 0)
    m.paste(ink, (pad, pad))
    chains = _prune_and_join(_skeleton_chains(skeleton(m)), int(spur))
    prec = max(1, int(prec))
    out = []
    for chain, closed in chains:
        pts = [(x - pad + 0.5, y - pad + 0.5) for x, y in chain]
        if mode == "pixel":
            pts = rdp(pts + pts[:1], 0.01)[:-1] if closed else rdp(pts, 0.01)
            out.append(polyline_d(pts, closed, prec))
            continue
        pts = _smooth(pts, closed)
        tol = 0.6 + float(simplify)
        if closed:
            half = len(pts) // 2  # Ring an zwei festen Punkten teilen
            pts = rdp(pts[:half + 1], tol)[:-1] + rdp(pts[half:] + pts[:1], tol)[:-1]
            if len(pts) < 3:
                continue
        else:
            pts = rdp(pts, tol)
        out.append(polyline_d(pts, closed, prec) if mode == "polygon"
                   else curve_d(pts, closed, corner_deg, prec))
    return out
