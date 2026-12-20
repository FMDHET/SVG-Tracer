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


# ------------------------------------------------- Nachzeichnen wie im CAD
#
# Eine getracte Kontur wird in Ecken zerlegt; gerade Stücke werden zu Geraden, der Rest
# zu wenigen glatten Bézierkurven (Kurvenanpassung nach Schneider, „Graphics Gems“).

def _resample(pts: list, closed: bool, step: float) -> list:
    src = pts + pts[:1] if closed else pts
    out = [src[0]]
    carry = 0.0
    for a, b in zip(src, src[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg < 1e-9:
            continue
        pos = step - carry
        while pos <= seg:
            t = pos / seg
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            pos += step
        carry = seg - (pos - step)
    if closed:
        if len(out) > 1 and math.hypot(out[-1][0] - out[0][0], out[-1][1] - out[0][1]) < step * 0.5:
            out.pop()
    elif math.hypot(out[-1][0] - src[-1][0], out[-1][1] - src[-1][1]) > 1e-6:
        out.append(src[-1])
    return out


def _box(vals: list, r: int) -> list:
    """Gleitender Mittelwert über 2r+1 Werte; `vals` ist bereits um r je Seite verlängert."""
    n = len(vals) - 2 * r
    width = 2 * r + 1
    acc = sum(vals[:width])
    out = [acc / width]
    for i in range(1, n):
        acc += vals[i + width - 1] - vals[i - 1]
        out.append(acc / width)
    return out


def _smooth_open(pts: list, r: int, passes: int = 3) -> list:
    """Glättet einen offenen Zug; die Endpunkte bleiben durch Punktspiegelung fest."""
    n = len(pts)
    r = min(r, (n - 1) // 2)
    if r < 1:
        return pts
    for _ in range(passes):
        cols = []
        for k in (0, 1):
            v = [p[k] for p in pts]
            head = [2 * v[0] - v[i] for i in range(r, 0, -1)]
            tail = [2 * v[-1] - v[-1 - i] for i in range(1, r + 1)]
            cols.append(_box(head + v + tail, r))
        pts = list(zip(cols[0], cols[1]))
    return pts


def _smooth_closed(pts: list, r: int, passes: int = 3) -> list:
    n = len(pts)
    r = min(r, (n - 1) // 2)
    if r < 1:
        return pts
    for _ in range(passes):
        cols = []
        for k in (0, 1):
            v = [p[k] for p in pts]
            cols.append(_box(v[-r:] + v + v[:r], r))
        pts = list(zip(cols[0], cols[1]))
    return pts


def _corners(pts: list, closed: bool, w: int, angle_deg: float) -> list[int]:
    """Indizes der Knicke: Richtungswechsel über ±w Punkte größer als der Winkel."""
    n = len(pts)
    if n < 2 * w + 1:
        return []
    cos_limit = math.cos(math.radians(angle_deg))
    score = {}
    rng = range(n) if closed else range(w, n - w)
    for i in rng:
        a, p, b = pts[(i - w) % n], pts[i], pts[(i + w) % n]
        v1 = (p[0] - a[0], p[1] - a[1])
        v2 = (b[0] - p[0], b[1] - p[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 < 1e-9 or l2 < 1e-9:
            continue
        c = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
        if c < cos_limit:
            score[i] = c
    out = []
    for i in sorted(score, key=score.get):  # schärfste zuerst, Nachbarn unterdrücken
        if all(min(abs(i - j), n - abs(i - j) if closed else n) > w for j in out):
            out.append(i)
    return sorted(out)


def _unit(x, y):
    length = math.hypot(x, y)
    return (x / length, y / length) if length > 1e-12 else (0.0, 0.0)


def _bez(c, t):
    mt = 1 - t
    a, b, cc, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
    return (a * c[0][0] + b * c[1][0] + cc * c[2][0] + d * c[3][0],
            a * c[0][1] + b * c[1][1] + cc * c[2][1] + d * c[3][1])


def _generate(pts, u, t1, t2):
    p0, p3 = pts[0], pts[-1]
    c00 = c01 = c11 = x0 = x1 = 0.0
    for p, t in zip(pts, u):
        mt = 1 - t
        b0, b1, b2, b3 = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
        a1 = (t1[0] * b1, t1[1] * b1)
        a2 = (t2[0] * b2, t2[1] * b2)
        c00 += a1[0] * a1[0] + a1[1] * a1[1]
        c01 += a1[0] * a2[0] + a1[1] * a2[1]
        c11 += a2[0] * a2[0] + a2[1] * a2[1]
        tx = p[0] - (p0[0] * (b0 + b1) + p3[0] * (b2 + b3))
        ty = p[1] - (p0[1] * (b0 + b1) + p3[1] * (b2 + b3))
        x0 += a1[0] * tx + a1[1] * ty
        x1 += a2[0] * tx + a2[1] * ty
    det = c00 * c11 - c01 * c01
    chord = math.hypot(p3[0] - p0[0], p3[1] - p0[1])
    al = ar = 0.0
    if abs(det) > 1e-12:
        al = (x0 * c11 - x1 * c01) / det
        ar = (c00 * x1 - c01 * x0) / det
    if al < chord * 1e-3 or ar < chord * 1e-3 or al > chord * 3 or ar > chord * 3:
        al = ar = chord / 3
    return (p0, (p0[0] + t1[0] * al, p0[1] + t1[1] * al), (p3[0] + t2[0] * ar, p3[1] + t2[1] * ar), p3)


def _fit(pts, t1, t2, err2, out, depth=0):
    n = len(pts)
    if n == 2:
        d = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) / 3
        out.append((pts[0], (pts[0][0] + t1[0] * d, pts[0][1] + t1[1] * d),
                    (pts[1][0] + t2[0] * d, pts[1][1] + t2[1] * d), pts[1]))
        return
    u = [0.0]
    for a, b in zip(pts, pts[1:]):
        u.append(u[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = u[-1] or 1.0
    u = [v / total for v in u]
    curve = None
    worst, split = 0.0, n // 2
    for attempt in range(4):
        curve = _generate(pts, u, t1, t2)
        worst, split = 0.0, n // 2
        for i in range(1, n - 1):
            q = _bez(curve, u[i])
            d = (q[0] - pts[i][0]) ** 2 + (q[1] - pts[i][1]) ** 2
            if d > worst:
                worst, split = d, i
        if worst < err2:
            out.append(curve)
            return
        if worst > err2 * 16 or depth > 40:
            break
        # Newton-Schritt: Parameter näher an die Kurve rücken
        d1 = [(3 * (curve[k + 1][0] - curve[k][0]), 3 * (curve[k + 1][1] - curve[k][1])) for k in range(3)]
        d2 = [(2 * (d1[k + 1][0] - d1[k][0]), 2 * (d1[k + 1][1] - d1[k][1])) for k in range(2)]
        nu = []
        for p, t in zip(pts, u):
            q = _bez(curve, t)
            mt = 1 - t
            q1 = (mt * mt * d1[0][0] + 2 * mt * t * d1[1][0] + t * t * d1[2][0],
                  mt * mt * d1[0][1] + 2 * mt * t * d1[1][1] + t * t * d1[2][1])
            q2 = (mt * d2[0][0] + t * d2[1][0], mt * d2[0][1] + t * d2[1][1])
            num = (q[0] - p[0]) * q1[0] + (q[1] - p[1]) * q1[1]
            den = q1[0] ** 2 + q1[1] ** 2 + (q[0] - p[0]) * q2[0] + (q[1] - p[1]) * q2[1]
            nu.append(min(1.0, max(0.0, t - num / den)) if abs(den) > 1e-12 else t)
        u = nu
    split = max(1, min(n - 2, split))
    tc = _unit(pts[split - 1][0] - pts[split + 1][0], pts[split - 1][1] - pts[split + 1][1])
    _fit(pts[:split + 1], t1, tc, err2, out, depth + 1)
    _fit(pts[split:], (-tc[0], -tc[1]), t2, err2, out, depth + 1)


def _chord_dev(pts: list) -> float:
    ax, ay = pts[0]
    dx, dy = pts[-1][0] - ax, pts[-1][1] - ay
    norm = math.hypot(dx, dy)
    if norm < 1e-9:
        return max(math.hypot(p[0] - ax, p[1] - ay) for p in pts)
    return max(abs(dx * (ay - p[1]) - dy * (ax - p[0])) for p in pts) / norm


def redraw(pts: list, closed: bool, tol: float, corner_deg: float = 60.0, prec: int = 2) -> str | None:
    """Zeichnet einen Linienzug neu: Geraden, wo er gerade ist, sonst wenige glatte Kurven.
    `tol` ist die erlaubte Abweichung vom Original."""
    if len(pts) < (3 if closed else 2):
        return None
    step = max(0.75, tol / 3)
    p = _resample(pts, closed, step)
    if len(p) < (8 if closed else 2):
        return None
    w = max(2, round(2.0 * tol / step))
    r = max(1, round(tol / step))
    # Ecken auf einer leicht geglätteten Fassung suchen, damit Pixelstufen nicht zählen
    light = _smooth_closed(p, max(1, r // 2), 2) if closed else _smooth_open(p, max(1, r // 2), 2)
    corners = _corners(light, closed, w, corner_deg)

    f = lambda v: fmt(v, prec)
    pieces = []  # (Punkte, t1, t2); None-Tangente = Ecke
    if closed and not corners:
        sm = _smooth_closed(p, r)
        n = len(sm)
        t = _unit(sm[1][0] - sm[-1][0], sm[1][1] - sm[-1][1])
        half = n // 2
        th = _unit(sm[half + 1][0] - sm[half - 1][0], sm[half + 1][1] - sm[half - 1][1])
        pieces.append((sm[:half + 1], t, (-th[0], -th[1])))
        pieces.append((sm[half:] + sm[:1], th, (-t[0], -t[1])))
    else:
        if closed:
            p = p[corners[0]:] + p[:corners[0]]
            cuts = [c - corners[0] for c in corners] + [len(p)]
            p = p + p[:1]
        else:
            cuts = [0] + [c for c in corners if 0 < c < len(p) - 1] + [len(p) - 1]
        for a, b in zip(cuts, cuts[1:]):
            seg = p[a:b + 1]
            if len(seg) < 2:
                continue
            if _chord_dev(seg) <= tol:
                pieces.append(([seg[0], seg[-1]], None, None))
                continue
            sm = _smooth_open(seg, r)
            k = min(len(sm) - 1, max(1, r))
            t1 = _unit(sm[k][0] - sm[0][0], sm[k][1] - sm[0][1])
            t2 = _unit(sm[-1 - k][0] - sm[-1][0], sm[-1 - k][1] - sm[-1][1])
            pieces.append((sm, t1, t2))
    if not pieces:
        return None

    start = pieces[0][0][0]
    out = [f"M{f(start[0])},{f(start[1])}"]
    err2 = (tol * 0.6) ** 2
    for seg, t1, t2 in pieces:
        if t1 is None:
            out.append(f"L{f(seg[-1][0])},{f(seg[-1][1])}")
            continue
        curves: list = []
        _fit(seg, t1, t2, err2, curves)
        for c in curves:
            if _chord_dev(list(c)) < tol * 0.15:
                out.append(f"L{f(c[3][0])},{f(c[3][1])}")
            else:
                out.append(f"C{f(c[1][0])},{f(c[1][1])},{f(c[2][0])},{f(c[2][1])},{f(c[3][0])},{f(c[3][1])}")
    if closed:
        out.append("Z")
    return "".join(out)


def polygon_area(pts: list) -> float:
    n = len(pts)
    return abs(sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))) / 2


def redraw_element_d(subs: list, tol: float, corner_deg: float, prec: int = 2) -> str:
    """Alle Teilpfade eines Elements neu zeichnen; Splitter unter (2·tol)² entfallen."""
    out = []
    for sub in subs:
        pts = flatten(sub, max(0.75, tol / 3), 16)
        if sub[2] and polygon_area(pts) < (2 * tol) ** 2:
            continue
        d = redraw(pts, sub[2], tol, corner_deg, prec)
        if d:
            out.append(d)
    return "".join(out)


# ------------------------------------------------- Pfade schreiben und umformen

def subs_d(subs: list, prec: int = 2) -> str:
    """Teilpfade zurück in ein Pfad-Attribut (absolute Koordinaten)."""
    out = []
    for (x, y), segs, closed in subs:
        out.append(f"M{fmt(x, prec)},{fmt(y, prec)}")
        for s in segs:
            if len(s) == 2:
                out.append(f"L{fmt(s[0], prec)},{fmt(s[1], prec)}")
            else:
                out.append("C" + " ".join(f"{fmt(s[i], prec)},{fmt(s[i + 1], prec)}" for i in (0, 2, 4)))
        if closed:
            out.append("Z")
    return "".join(out)


def transform_subs(subs: list, scale: float = 1.0, dx: float = 0.0, dy: float = 0.0) -> list:
    """Erst skalieren, dann verschieben."""
    out = []
    for (x, y), segs, closed in subs:
        new = [tuple(v * scale + (dx if i % 2 == 0 else dy) for i, v in enumerate(s)) for s in segs]
        out.append(((x * scale + dx, y * scale + dy), new, closed))
    return out


def signed_area(pts: list) -> float:
    n = len(pts)
    return sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n)) / 2


def path_length(pts: list, closed: bool) -> float:
    src = pts + pts[:1] if closed else pts
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(src, src[1:]))


def point_in_polygon(x: float, y: float, pts: list) -> bool:
    inside = False
    n = len(pts)
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


# ------------------------------------------------------------ Formerkennung
#
# Ein geschlossener Umriss, der innerhalb der Toleranz ein Kreis, eine Ellipse, ein
# Rechteck oder ein Vieleck aus Geraden ist, wird durch die exakte Form ersetzt. Der
# Umlaufsinn bleibt erhalten, damit Löcher Löcher bleiben.

_KAPPA = 0.5522847498307936


def _ellipse_sub(cx, cy, a, b, ccw: bool):
    k = _KAPPA
    quad = [((cx + a, cy), (cx + a, cy + k * b, cx + k * a, cy + b, cx, cy + b)),
            ((cx, cy + b), (cx - k * a, cy + b, cx - a, cy + k * b, cx - a, cy)),
            ((cx - a, cy), (cx - a, cy - k * b, cx - k * a, cy - b, cx, cy - b)),
            ((cx, cy - b), (cx + k * a, cy - b, cx + a, cy - k * b, cx + a, cy))]
    if ccw:  # Bildkoordinaten: positive Fläche = im Uhrzeigersinn auf dem Schirm
        return ((cx + a, cy), [q[1] for q in quad], True)
    segs = []
    for start, (x1, y1, x2, y2, _x, _y) in reversed(quad):
        segs.append((x2, y2, x1, y1, start[0], start[1]))
    return ((cx + a, cy), segs, True)


def _dev_to_polygon(pts: list, poly: list) -> float:
    worst = 0.0
    edges = list(zip(poly, poly[1:] + poly[:1]))
    for px, py in pts:
        best = float("inf")
        for (ax, ay), (bx, by) in edges:
            dx, dy = bx - ax, by - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
            best = min(best, math.hypot(px - ax - t * dx, py - ay - t * dy))
            if best < 1e-3:
                break
        worst = max(worst, best)
    return worst


def _closed_corners(pts: list, tol: float) -> list:
    """Eckpunkte eines geschlossenen Linienzugs (RDP, Start an der fernsten Stelle)."""
    n = len(pts)
    cx = sum(p[0] for p in pts) / n
    cy = sum(p[1] for p in pts) / n
    first = max(range(n), key=lambda i: (pts[i][0] - cx) ** 2 + (pts[i][1] - cy) ** 2)
    ring = pts[first:] + pts[:first]
    out = rdp(ring + ring[:1], tol)[:-1]
    changed = True
    while changed and len(out) > 3:  # fast gestreckte Ecken entfernen
        changed = False
        for i in range(len(out)):
            a, b, c = out[i - 1], out[i], out[(i + 1) % len(out)]
            base = math.hypot(c[0] - a[0], c[1] - a[1])
            dist = abs((c[0] - a[0]) * (a[1] - b[1]) - (c[1] - a[1]) * (a[0] - b[0])) / base if base > 1e-9 else 0.0
            if dist <= tol * 0.5:
                del out[i]
                changed = True
                break
    return out


def _refine_polygon(ring: list, corners: list, tol: float) -> list:
    """Legt durch die Punkte jeder Kante eine Ausgleichsgerade und schneidet benachbarte
    Geraden – die Ecken sitzen danach genauer als die abgetasteten Punkte."""
    n = len(corners)
    groups: list[list] = [[] for _ in range(n)]
    edges = [(corners[i], corners[(i + 1) % n]) for i in range(n)]
    for px, py in ring:
        best, idx = float("inf"), -1
        for i, ((ax, ay), (bx, by)) in enumerate(edges):
            dx, dy = bx - ax, by - ay
            L2 = dx * dx + dy * dy
            if L2 < 1e-12:
                continue
            t = ((px - ax) * dx + (py - ay) * dy) / L2
            if not 0.12 <= t <= 0.88:  # Punkte an den Ecken gehören zu keiner Kante sicher
                continue
            dist = abs(dx * (ay - py) - dy * (ax - px)) / math.sqrt(L2)
            if dist < best:
                best, idx = dist, i
        if idx >= 0 and best <= 3 * tol:
            groups[idx].append((px, py))
    lines = []
    for i, pts in enumerate(groups):
        (ax, ay), (bx, by) = edges[i]
        if len(pts) < 3:
            lines.append((ax, ay, bx - ax, by - ay))
            continue
        mx = sum(p[0] for p in pts) / len(pts)
        my = sum(p[1] for p in pts) / len(pts)
        sxx = sum((p[0] - mx) ** 2 for p in pts)
        syy = sum((p[1] - my) ** 2 for p in pts)
        sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
        ang = 0.5 * math.atan2(2 * sxy, sxx - syy)
        lines.append((mx, my, math.cos(ang), math.sin(ang)))
    out = []
    for i in range(n):
        x1, y1, dx1, dy1 = lines[i - 1]
        x2, y2, dx2, dy2 = lines[i]
        den = dx1 * dy2 - dy1 * dx2
        old = corners[i]
        if abs(den) < 1e-6 * (math.hypot(dx1, dy1) * math.hypot(dx2, dy2) + 1e-12):
            out.append(old)
            continue
        t = ((x2 - x1) * dy2 - (y2 - y1) * dx2) / den
        new = (x1 + t * dx1, y1 + t * dy1)
        out.append(new if math.hypot(new[0] - old[0], new[1] - old[1]) <= 4 * tol + 2 else old)
    return out


def recognize(pts: list, tol: float):
    """Erkennt die Form eines geschlossenen Linienzugs. Liefert (Art, Teilpfad) oder None.
    Art: „circle“, „ellipse“, „rect“ oder „poly“."""
    if len(pts) < 4:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    if min(w, h) < 4 * tol:
        return None
    ccw = signed_area(pts) > 0
    cx, cy, a, b = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, w / 2, h / 2
    limit = max(tol, 0.012 * min(a, b))
    step = max(1.0, (w + h) / 60)
    ring = _resample(pts, True, step)
    if len(ring) >= 10:
        dev = max(abs(math.hypot((x - cx) / a, (y - cy) / b) - 1) for x, y in ring) * min(a, b)
        if dev <= limit:
            if abs(a - b) <= limit:
                r = (a + b) / 2
                return "circle", _ellipse_sub(cx, cy, r, r, ccw)
            return "ellipse", _ellipse_sub(cx, cy, a, b, ccw)
    corners = _closed_corners(ring if len(ring) >= 4 else pts, tol * 1.5)
    n = len(corners)
    if n < 3 or n > 16:
        return None
    corners = _refine_polygon(ring, corners, tol)
    if n == 4:
        right = True
        for i in range(4):
            p0, p1, p2 = corners[i - 1], corners[i], corners[(i + 1) % 4]
            v1 = (p0[0] - p1[0], p0[1] - p1[1])
            v2 = (p2[0] - p1[0], p2[1] - p1[1])
            n1, n2 = math.hypot(*v1), math.hypot(*v2)
            if n1 < 1e-9 or n2 < 1e-9 or abs((v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)) > 0.14:  # 90° ± 8°
                right = False
                break
        if right:
            ex, ey = corners[1][0] - corners[0][0], corners[1][1] - corners[0][1]
            ang = math.degrees(math.atan2(ey, ex)) % 90
            if min(ang, 90 - ang) <= 4:  # achsparallel
                x0, x1 = sorted([sum(sorted(p[0] for p in corners)[:2]) / 2, sum(sorted(p[0] for p in corners)[2:]) / 2])
                y0, y1 = sorted([sum(sorted(p[1] for p in corners)[:2]) / 2, sum(sorted(p[1] for p in corners)[2:]) / 2])
                quad = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            else:  # gedreht: Mittelpunkt, Richtung der ersten Kante, gemittelte Seitenlängen
                mx = sum(p[0] for p in corners) / 4
                my = sum(p[1] for p in corners) / 4
                L = math.hypot(ex, ey)
                ux, uy = ex / L, ey / L
                la = (L + math.hypot(corners[3][0] - corners[2][0], corners[3][1] - corners[2][1])) / 4
                lb = (math.hypot(corners[2][0] - corners[1][0], corners[2][1] - corners[1][1])
                      + math.hypot(corners[0][0] - corners[3][0], corners[0][1] - corners[3][1])) / 4
                side = 1 if (ux * (corners[2][1] - corners[1][1]) - uy * (corners[2][0] - corners[1][0])) > 0 else -1
                vx, vy = -uy * side, ux * side
                quad = [(mx + sx * la * ux + sy * lb * vx, my + sx * la * uy + sy * lb * vy)
                        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            if (signed_area(quad) > 0) != ccw:
                quad.reverse()
            if _dev_to_polygon(ring, quad) <= max(tol * 1.5, limit):
                return "rect", (quad[0], [tuple(q) for q in quad[1:]], True)
    if _dev_to_polygon(ring, corners) <= tol * 0.7:
        return "poly", (corners[0], [tuple(c) for c in corners[1:]], True)
    return None


def recognize_subs(subs: list, tol: float) -> tuple[list, dict]:
    """Ersetzt erkannte Teilpfade. Liefert (Teilpfade, {Art: Anzahl})."""
    out, found = [], {}
    for sub in subs:
        hit = None
        if sub[2]:
            only_lines = all(len(s) == 2 for s in sub[1])
            pts = flatten(sub, max(0.75, tol / 2), 24)
            hit = recognize(pts, tol)
            if hit and hit[0] == "poly" and only_lines and len(sub[1]) + 1 <= len(hit[1][1]) + 1:
                hit = None  # war schon ein Vieleck aus Geraden
        if hit:
            found[hit[0]] = found.get(hit[0], 0) + 1
            out.append(hit[1])
        else:
            out.append(sub)
    return out, found


# ------------------------------------------------------------ Pfadreparatur

def _signature(pts: list, closed: bool, n: int = 12) -> list:
    total = path_length(pts, closed)
    if total <= 1e-9:
        return [pts[0]] * n
    ring = _resample(pts, closed, total / n)
    return (ring + [ring[-1]] * n)[:n]


def repair_lines(items: list, close_tol: float, join_tol: float, eps: float) -> dict:
    """items: [(Schlüssel, Teilpfad)]. Schließt Pfade, deren Enden höchstens `close_tol`
    auseinanderliegen, hängt offene Pfade mit berührenden Enden aneinander und findet
    doppelte Pfade. Liefert {„subs“: {Schlüssel: Teilpfad oder None}, „closed“, „joined“, „dups“}."""
    subs = {key: sub for key, sub in items}
    closed_n = joined = 0

    def end(sub):
        s = sub[1][-1]
        return (s[-2], s[-1])

    # 1. schließen
    for key, sub in list(subs.items()):
        if not sub[2] and sub[1] and math.hypot(end(sub)[0] - sub[0][0], end(sub)[1] - sub[0][1]) <= close_tol \
                and len(sub[1]) >= 2:
            subs[key] = (sub[0], list(sub[1]), True)
            closed_n += 1

    # 2. offene Pfade verbinden
    def reverse(sub):
        pts = [sub[0]] + [(s[-2], s[-1]) for s in sub[1]]
        segs = []
        for i in range(len(sub[1]) - 1, -1, -1):
            s = sub[1][i]
            target = pts[i]
            segs.append(target if len(s) == 2 else (s[2], s[3], s[0], s[1], target[0], target[1]))
        return (pts[-1], segs, False)

    progress = True
    while progress and join_tol > 0:
        progress = False
        open_keys = [k for k, s in subs.items() if s is not None and not s[2] and s[1]]
        if len(open_keys) > 4000:
            break
        cell = max(join_tol, 1e-6)
        grid: dict = {}
        for k in open_keys:
            for which, (x, y) in (("s", subs[k][0]), ("e", end(subs[k]))):
                grid.setdefault((int(x // cell), int(y // cell)), []).append((k, which, x, y))
        for k in open_keys:
            a = subs.get(k)
            if a is None or a[2]:
                continue
            ex, ey = end(a)
            gx, gy = int(ex // cell), int(ey // cell)
            best = None
            for ix in (gx - 1, gx, gx + 1):
                for iy in (gy - 1, gy, gy + 1):
                    for k2, which, x, y in grid.get((ix, iy), ()):
                        if k2 == k or subs.get(k2) is None or subs[k2][2]:
                            continue
                        cur = subs[k2]
                        cx, cy = cur[0] if which == "s" else end(cur)
                        dist = math.hypot(cx - ex, cy - ey)
                        if dist <= join_tol and (best is None or dist < best[0]):
                            best = (dist, k2, which)
            if best is None:
                continue
            b = subs[best[1]]
            if best[2] == "e":
                b = reverse(b)
            segs = list(a[1])
            if math.hypot(b[0][0] - ex, b[0][1] - ey) > 1e-6:
                segs.append(b[0])
            segs.extend(b[1])
            merged = (a[0], segs, False)
            if math.hypot(end(merged)[0] - merged[0][0], end(merged)[1] - merged[0][1]) <= max(close_tol, join_tol):
                merged = (merged[0], segs, True)
                closed_n += 1
            subs[k] = merged
            subs[best[1]] = None
            joined += 1
            progress = True
            break

    # 3. doppelte Pfade
    dups = 0
    seen: dict = {}
    for key, sub in list(subs.items()):
        if sub is None:
            continue
        pts = flatten(sub, 2.0, 12)
        if len(pts) < 2:
            continue
        bb = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
        cellkey = tuple(round(v / max(eps * 4, 1e-6)) for v in bb)
        hit = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in seen.get((cellkey[0] + dx, cellkey[1] + dy), ()):
                    obb, osig, oclosed, olen = other
                    if oclosed != sub[2] or max(abs(a - b) for a, b in zip(bb, obb)) > eps * 2:
                        continue
                    if abs(olen - path_length(pts, sub[2])) > eps * 8 + 0.02 * olen:
                        continue
                    sig = _signature(pts, sub[2], 24)
                    # jeder Punkt muss nah am anderen Pfad liegen (Richtung und Startpunkt egal)
                    if _dev_to_polygon(sig, osig) <= eps * 2 and _dev_to_polygon(osig[::3], sig) <= eps * 3:
                        hit = True
                        break
                if hit:
                    break
            if hit:
                break
        if hit:
            subs[key] = None
            dups += 1
        else:
            seen.setdefault(cellkey[:2], []).append((bb, _signature(pts, sub[2], 24), sub[2], path_length(pts, sub[2])))
    return {"subs": subs, "closed": closed_n, "joined": joined, "dups": dups}


# ------------------------------------------------------------ Umlaufsinn

def reverse_sub(sub):
    """Teilpfad in Gegenrichtung (geschlossene bleiben geschlossen)."""
    start, segs, closed = sub
    segs = list(segs)
    if closed and segs:
        ex, ey = segs[-1][-2], segs[-1][-1]
        if math.hypot(ex - start[0], ey - start[1]) > 1e-9:
            segs.append((start[0], start[1]))  # die stillschweigende Schlusslinie ausschreiben
    pts = [start] + [(s[-2], s[-1]) for s in segs]
    out = []
    for i in range(len(segs) - 1, -1, -1):
        s, target = segs[i], pts[i]
        out.append(target if len(s) == 2 else (s[2], s[3], s[0], s[1], target[0], target[1]))
    return (pts[-1], out, closed)


def orient_subs(subs: list) -> list:
    """Richtet geschlossene Teilpfade so aus, dass Löcher gegenläufig zu ihrer Außenkontur
    sind – dann füllen „nonzero“ und „evenodd“ gleich."""
    polys = [flatten(s, 2.0, 12) if s[2] else None for s in subs]
    out = []
    for i, sub in enumerate(subs):
        pts = polys[i]
        if pts is None or len(pts) < 3:
            out.append(sub)
            continue
        px, py = pts[0]
        depth = sum(1 for j, other in enumerate(polys)
                    if j != i and other is not None and len(other) >= 3 and point_in_polygon(px, py, other))
        positive = signed_area(pts) > 0
        out.append(sub if positive == (depth % 2 == 0) else reverse_sub(sub))
    return out


def sub_depths(subs: list) -> list[int]:
    polys = [flatten(s, 2.0, 12) if s[2] else None for s in subs]
    out = []
    for i, pts in enumerate(polys):
        if pts is None or len(pts) < 3:
            out.append(0)
            continue
        px, py = pts[0]
        out.append(sum(1 for j, other in enumerate(polys)
                       if j != i and other is not None and len(other) >= 3 and point_in_polygon(px, py, other)))
    return out


def split_cubic(p0, s, t: float):
    """Teilt eine Bézierkurve (Startpunkt p0, Segment s) bei t in zwei Segmente."""
    x0, y0 = p0
    x1, y1, x2, y2, x3, y3 = s
    lerp = lambda a, b: a + (b - a) * t
    ax, ay = lerp(x0, x1), lerp(y0, y1)
    bx, by = lerp(x1, x2), lerp(y1, y2)
    cx, cy = lerp(x2, x3), lerp(y2, y3)
    dx, dy = lerp(ax, bx), lerp(ay, by)
    ex, ey = lerp(bx, cx), lerp(by, cy)
    fx, fy = lerp(dx, ex), lerp(dy, ey)
    return (ax, ay, dx, dy, fx, fy), (ex, ey, cx, cy, x3, y3)


# ------------------------------------------------- Objekte umformen, trennen, vergleichen

def affine_subs(subs: list, m) -> list:
    """Wendet x' = a·x + c·y + e, y' = b·x + d·y + f auf alle Punkte an (m = (a, b, c, d, e, f))."""
    a, b, c, d, e, f = m
    out = []
    for (x, y), segs, closed in subs:
        new = []
        for s in segs:
            q = []
            for i in range(0, len(s), 2):
                q.append(a * s[i] + c * s[i + 1] + e)
                q.append(b * s[i] + d * s[i + 1] + f)
            new.append(tuple(q))
        out.append(((a * x + c * y + e, b * x + d * y + f), new, closed))
    return out


def _line_cut(p, q, a, b) -> float | None:
    """Stelle t auf der Strecke p–q, an der sie die Strecke a–b kreuzt."""
    rx, ry = q[0] - p[0], q[1] - p[1]
    sx, sy = b[0] - a[0], b[1] - a[1]
    den = rx * sy - ry * sx
    if abs(den) < 1e-12:
        return None
    t = ((a[0] - p[0]) * sy - (a[1] - p[1]) * sx) / den
    u = ((a[0] - p[0]) * ry - (a[1] - p[1]) * rx) / den
    return t if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0 else None


def _seg_cuts(p0, s, a, b, n: int = 32) -> list[float]:
    if len(s) == 2:
        t = _line_cut(p0, s, a, b)
        return [t] if t is not None and 1e-6 < t < 1 - 1e-6 else []
    out = []
    prev = p0
    for j in range(1, n + 1):
        cur = _bez((p0, s[0:2], s[2:4], s[4:6]), j / n)
        t = _line_cut(prev, cur, a, b)
        if t is not None:
            v = (j - 1 + t) / n
            if 1e-6 < v < 1 - 1e-6 and (not out or v - out[-1] > 1e-6):
                out.append(v)
        prev = cur
    return out


def split_sub(sub, a, b) -> list | None:
    """Trennt einen Teilpfad an der Strecke a–b. Liefert offene Stücke oder None, wenn nichts kreuzt."""
    start, segs, closed = sub
    segs = list(segs)
    if closed:
        last = segs[-1][-2:] if segs else start
        if math.hypot(last[0] - start[0], last[1] - start[1]) > 1e-9:
            segs.append((start[0], start[1]))
    pieces, cur, cur_start, p0, cuts = [], [], tuple(start), tuple(start), 0
    for s in segs:
        rest, q0, base = tuple(s), p0, 0.0
        for t in _seg_cuts(p0, s, a, b):
            u = (t - base) / (1 - base)
            if len(rest) == 2:
                first = (q0[0] + (rest[0] - q0[0]) * u, q0[1] + (rest[1] - q0[1]) * u)
                mid = first
            else:
                first, rest = split_cubic(q0, rest, u)
                mid = first[4:6]
            cur.append(tuple(first))
            pieces.append((cur_start, cur, False))
            cur_start, cur, q0, base = tuple(mid), [], tuple(mid), t
            cuts += 1
        cur.append(tuple(rest))
        p0 = tuple(s[-2:])
    pieces.append((cur_start, cur, False))
    if not cuts:
        return None
    if closed and len(pieces) > 1:
        first, last = pieces.pop(0), pieces.pop()
        pieces.insert(0, (last[0], last[1] + first[1], False))
    return pieces


def _dist_to_lines(x: float, y: float, lines: list) -> float:
    best = float("inf")
    for pts in lines:
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            dx, dy = x2 - x1, y2 - y1
            den = dx * dx + dy * dy
            t = 0.0 if den <= 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / den))
            d = (x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2
            if d < best:
                best = d
    return math.sqrt(best)


def same_shape(subs_a: list, subs_b: list, eps: float, samples: int = 80) -> bool:
    """Ob zwei Pfade deckungsgleich sind (auch bei anderer Richtung oder anderem Startpunkt)."""
    if len(subs_a) != len(subs_b) or not subs_a:
        return False
    lines = []
    for subs in (subs_a, subs_b):
        cur = []
        for sub in subs:
            pts = flatten(sub, 1.0, 24)
            if sub[2] and pts:
                pts = pts + [pts[0]]
            cur.append(pts)
        lines.append(cur)
    for mine, other in ((lines[0], lines[1]), (lines[1], lines[0])):
        pts = [q for line in mine for q in line]
        if len(pts) < 2:
            return False
        step = max(1, len(pts) // samples)
        if any(_dist_to_lines(x, y, other) > eps for x, y in pts[::step]):
            return False
    return True
