#!/usr/bin/env python3
"""Erzeugt ein fertiges xTool-Studio-Projekt (.xs) aus einer KiCad-Kupfer-DXF.

Ersetzt die manuellen Schritte in xTool Studio (DXF importieren, Objekte
zusammenführen, Bearbeitungsart und Parameter zuweisen, Umriss als Schnitt).
Parameter, Material und Gerät kommen aus einer Vorlage (.xs), die einmal von
Hand in xTool Studio erstellt und bewährt ist.

Erwartete DXF (KiCad: Plotten -> DXF):
  * Kupferlage, Polygonmodus, Einheit mm
  * Edge.Cuts unter "Auf allen Lagen plotten" angehakt
Daraus entstehen zwei Objekte, wie beim manuellen Weg:
  * Füllung (Gravieren): alle Konturen außer der inneren Randkontur
    -> gelasert wird genau das Kupfer zwischen den Leiterbahnen
  * Schnitt: die innere Kontur des Platinenrands

Aufruf (Vorlage liegt als vorlage_xtool_f2_ultra.xs neben dem Skript):
  python3 xs_from_dxf.py PROJEKT-F_Cu.dxf --drill PROJEKT-PTH.drl
  -> PROJEKT-F_Cu.xs, in xTool Studio öffnen, ausrichten, starten

Nur Python 3, keine weiteren Pakete nötig (Linux, Windows, macOS).
"""
import argparse
import copy
import hashlib
import io
import json
import math
import os
import sys
import time
import uuid
import zipfile

__version__ = "1.1.0"

# ---------------------------------------------------------------- DXF -> Konturen
# KiCad schreibt im Polygonmodus lose LINE/ARC/CIRCLE-Elemente. Diese werden zu
# geschlossenen Schleifen verkettet, so wie xTool Studio es beim Import macht.

TOL = 1e-3


def read_entities(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [l.strip() for l in f]
    pairs = list(zip(lines[0::2], lines[1::2]))
    ents, cur, in_ents = [], None, False
    for code, val in pairs:
        if code == "2" and val == "ENTITIES":
            in_ents = True
            continue
        if not in_ents:
            continue
        if code == "0":
            if cur:
                ents.append(cur)
            cur = {"type": val} if val in ("LINE", "ARC", "CIRCLE", "LWPOLYLINE") else None
            if val == "ENDSEC":
                break
            continue
        if cur is not None:
            cur.setdefault(code, []).append(val)
    return ents


def _f(e, c, i=0):
    return float(e[c][i])


def segments(ents):
    """Liefert Segmente (p0, p1, bulge) und volle Kreise (cx, cy, r)."""
    segs, circles = [], []
    for e in ents:
        t = e["type"]
        if t == "LINE":
            segs.append(((_f(e, "10"), _f(e, "20")), (_f(e, "11"), _f(e, "21")), None))
        elif t == "CIRCLE":
            circles.append((_f(e, "10"), _f(e, "20"), _f(e, "40")))
        elif t == "ARC":
            cx, cy, r = _f(e, "10"), _f(e, "20"), _f(e, "40")
            a0, a1 = math.radians(_f(e, "50")), math.radians(_f(e, "51"))
            if a1 < a0:
                a1 += 2 * math.pi
            p0 = (cx + r * math.cos(a0), cy + r * math.sin(a0))
            p1 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
            segs.append((p0, p1, ("arc", cx, cy, r, a0, a1)))
    return segs, circles


def _key(p):
    return (round(p[0] / TOL), round(p[1] / TOL))


def chain(segs):
    """Verkettet Segmente zu geschlossenen Schleifen (Liste von Segmentlisten)."""
    from collections import defaultdict
    ends = defaultdict(list)
    for i, (a, b, _) in enumerate(segs):
        ends[_key(a)].append(i)
        ends[_key(b)].append(i)
    used = [False] * len(segs)
    loops, open_paths = [], 0
    for start in range(len(segs)):
        if used[start]:
            continue
        used[start] = True
        a, b, g = segs[start]
        loop = [(a, b, g)]
        first, cur = a, b
        while _key(cur) != _key(first):
            nxt = next((j for j in ends[_key(cur)] if not used[j]), None)
            if nxt is None:
                open_paths += 1
                break
            used[nxt] = True
            p, q, g = segs[nxt]
            if _key(p) == _key(cur):
                loop.append((p, q, g))
                cur = q
            else:
                loop.append((q, p, ("rev", g) if g else None))
                cur = p
        loops.append(loop)
    return loops, open_paths


def polyline(loop, step_deg=10):
    """Schleife als Punktliste (Bögen angenähert) – für Fläche/Enthaltensein."""
    pts = []
    for a, b, g in loop:
        pts.append(a)
        if g:
            rev = g[0] == "rev"
            _, cx, cy, r, a0, a1 = g[1] if rev else g
            n = max(2, int(math.degrees(a1 - a0) / step_deg))
            angs = [a0 + (a1 - a0) * k / n for k in range(1, n)]
            if rev:
                angs.reverse()
            pts += [(cx + r * math.cos(t), cy + r * math.sin(t)) for t in angs]
    return pts


def circle_poly(c, n=36):
    cx, cy, r = c
    return [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def area(pts):
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))) / 2


def inside(pt, poly):
    x, y = pt
    c = False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            c = not c
    return c


def bbox(polys):
    xs = [p[0] for poly in polys for p in poly]
    ys = [p[1] for poly in polys for p in poly]
    return min(xs), min(ys), max(xs), max(ys)



def fmt(v):
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def loop_to_path(loop, tr, mirror_sweep):
    """Schleife -> SVG-Pfad mit L- und A-Befehlen (lokale Koordinaten)."""
    a = tr(loop[0][0])
    out = [f"M{fmt(a[0])} {fmt(a[1])}"]
    for p, q, g in loop:
        x, y = tr(q)
        if g is None:
            out.append(f"L{fmt(x)} {fmt(y)}")
            continue
        rev = g[0] == "rev"
        _, cx, cy, r, a0, a1 = g[1] if rev else g
        span = a1 - a0
        large = 1 if span > math.pi else 0
        # DXF-Bogen läuft gegen den Uhrzeigersinn; sichtbar bleibt das so
        # (SVG sweep=0), nur Rückwärtslauf oder Spiegeln kehrt es um
        sweep = 0 if not rev else 1
        if mirror_sweep:
            sweep = 1 - sweep
        out.append(f"A{fmt(r)} {fmt(r)} 0 {large} {sweep} {fmt(x)} {fmt(y)}")
    out.append("Z")
    return "".join(out)


def circle_to_path(c, tr):
    cx, cy, r = c
    x0, y0 = tr((cx - r, cy))
    x1, y1 = tr((cx + r, cy))
    return (f"M{fmt(x0)} {fmt(y0)}A{fmt(r)} {fmt(r)} 0 0 0 {fmt(x1)} {fmt(y1)}"
            f"A{fmt(r)} {fmt(r)} 0 0 0 {fmt(x0)} {fmt(y0)}Z")


def read_drills(paths):
    """Excellon (KiCad) -> [("circle", x, y, d)] und [("slot", x0, y0, x1, y1, d)]."""
    import re
    holes = []
    for p in paths:
        tools, d, start, route = {}, None, None, False
        for line in open(p, encoding="utf-8", errors="replace"):
            line = line.strip()
            m = re.match(r"T(\d+)C([\d.]+)", line)
            if m:
                tools[m.group(1)] = float(m.group(2))
                continue
            m = re.fullmatch(r"T(\d+)", line)
            if m:
                d = tools.get(m.group(1))
                continue
            m = re.match(r"(G0[01])?X([-\d.]+)Y([-\d.]+)", line)
            if m and d:
                pt = (float(m.group(2)), float(m.group(3)))
                if m.group(1) == "G00":
                    start = pt
                elif m.group(1) == "G01" and route:
                    holes.append(("slot", *start, *pt, d))
                else:
                    holes.append(("circle", *pt, d))
            elif line == "M15":
                route = True
            elif line == "M16":
                route = False
    return holes


def hole_poly(h, n=24):
    """Bohrung als Punktliste (DXF-Koordinaten); Langloch als Stadionform."""
    if h[0] == "circle":
        _, x, y, d = h
        return circle_poly((x, y, d / 2), n)
    _, x0, y0, x1, y1, d = h
    r = d / 2
    a = math.atan2(y1 - y0, x1 - x0)
    pts = [(x1 + r * math.cos(a + t), y1 + r * math.sin(a + t))
           for t in (-math.pi / 2 + math.pi * k / (n // 2) for k in range(n // 2 + 1))]
    pts += [(x0 + r * math.cos(a + t), y0 + r * math.sin(a + t))
            for t in (math.pi / 2 + math.pi * k / (n // 2) for k in range(n // 2 + 1))]
    return pts


def build_geometry(dxf_path, mirror=False, drills=()):
    segs, circles = segments(read_entities(dxf_path))
    loops, open_paths = chain(segs)
    if open_paths:
        print(f"Warnung: {open_paths} offene Kontur(en) in {dxf_path}", file=sys.stderr)
    polys = [polyline(l) for l in loops]
    areas = [area(p) for p in polys]

    outer = max(range(len(loops)), key=lambda i: areas[i])
    obb = bbox([polys[outer]])
    # innere Randkontur: größte Kontur innerhalb der äußeren mit fast gleicher Box
    inner, best = None, 0
    for i, p in enumerate(polys):
        if i == outer:
            continue
        bb = bbox([p])
        if max(abs(bb[k] - obb[k]) for k in range(4)) < 0.5 and areas[i] > best:
            inner, best = i, areas[i]
    if inner is None:
        sys.exit("Keine innere Randkontur gefunden – Edge.Cuts beim Plotten 'Auf allen Lagen plotten'?")

    x0, y0, x1, y1 = obb
    w, h = x1 - x0, y1 - y0
    if mirror:
        tr = lambda q: (x1 - q[0], y1 - q[1])  # noqa: E731
    else:
        tr = lambda q: (q[0] - x0, y1 - q[1])  # noqa: E731

    fill = [loop_to_path(l, tr, mirror) for i, l in enumerate(loops) if i != inner]
    # KiCad schreibt jede Bohrmarke mehrfach (pro Lage); xTool übernimmt sie nur einmal
    uniq = {(round(x, 3), round(y, 3), round(r, 3)): (x, y, r) for x, y, r in circles}
    fill += [circle_to_path(c, tr) for c in uniq.values()]
    fill_d = "".join(fill)

    ib = bbox([polys[inner]])
    if mirror:
        ctr = lambda q: (ib[2] - q[0], ib[3] - q[1])  # noqa: E731
    else:
        ctr = lambda q: (q[0] - ib[0], ib[3] - q[1])  # noqa: E731
    cut_d = loop_to_path(loops[inner], ctr, mirror)
    cut_off = ((x1 - ib[2]) if mirror else (ib[0] - x0), y1 - ib[3])

    holes = None
    hs = read_drills(drills) if drills else []
    if hs:
        local = [[tr(q) for q in hole_poly(h)] for h in hs]
        hx = min(p[0] for poly in local for p in poly)
        hy = min(p[1] for poly in local for p in poly)
        d = "".join("M" + "L".join(f"{fmt(x - hx)} {fmt(y - hy)}" for x, y in poly) + "Z"
                    for poly in local)
        holes = {"d": d, "off": (hx, hy), "n": len(hs),
                 "w": max(p[0] for poly in local for p in poly) - hx,
                 "h": max(p[1] for poly in local for p in poly) - hy}
    return {
        "holes": holes,
        "fill_d": fill_d, "w": w, "h": h,
        "cut_d": cut_d, "cw": ib[2] - ib[0], "ch": ib[3] - ib[1], "cut_off": cut_off,
        "n_fill": len(fill),
    }


def load_xs(path):
    z = zipfile.ZipFile(path)
    return z, {n: z.read(n) for n in z.namelist()}


def template_center(disp):
    t = disp.get("transform") or [1, 0, 0, 1, disp["x"], disp["y"]]
    a, b, c, d, e, f = t
    cx, cy = disp["width"] / 2, disp["height"] / 2
    return a * cx + c * cy + e, b * cx + d * cy + f


def place(disp, x, y, w, h):
    disp.update(x=x, y=y, offsetX=x, offsetY=y, graphicX=x, graphicY=y, angle=0,
                width=round(w, 6), height=round(h, 6),
                transform=[1, 0, 0, 1, x, y])
    for k in ("skew", "localSkew"):
        disp[k] = {"x": 0, "y": 0}
    disp["scale"] = {"x": 1, "y": 1}
    disp["groupTag"] = str(uuid.uuid4())
    disp.pop("sourceId", None)


HOLE_LAYER = "#1e88e5"


def write_preview(path, geo):
    m = 1
    parts = [f'<path d="{geo["fill_d"]}" fill="#9e9e9e" fill-rule="evenodd"/>',
             f'<path transform="translate({geo["cut_off"][0]} {geo["cut_off"][1]})" d="{geo["cut_d"]}" '
             'fill="none" stroke="#e53935" stroke-width="0.08"/>']
    if geo["holes"]:
        hx, hy = geo["holes"]["off"]
        parts.append(f'<path transform="translate({hx} {hy})" d="{geo["holes"]["d"]}" '
                     'fill="none" stroke="#1e88e5" stroke-width="0.08"/>')
    with open(path, "w", encoding="utf-8") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-m} {-m} {geo["w"] + 2 * m} {geo["h"] + 2 * m}" '
                f'width="{geo["w"] + 2 * m}mm" height="{geo["h"] + 2 * m}mm">'
                f'<rect x="{-m}" y="{-m}" width="{geo["w"] + 2 * m}" height="{geo["h"] + 2 * m}" fill="white"/>'
                + "".join(parts) + "</svg>")


def add_hole_bindings(mode, cut_id, hole_id):
    """Kopiert die Binding-Gruppe des Konturschnitts für die Bohrungen
    (gleiche Parameter, aber eigene Kopie zum getrennten Anpassen)."""
    rid = lambda p: p + uuid.uuid4().hex[:12]  # noqa: E731
    bindings = mode["bindings"]
    primary = next(b for b in bindings if cut_id in b.get("displayIds", []) and "shadowOf" not in b)
    group = [primary] + [b for b in bindings if b.get("shadowOf") == primary["bindingId"]]
    new_primary_id = rid("binding:")
    patch_map = {}
    for b in group:
        nb = copy.deepcopy(b)
        nb["bindingId"] = new_primary_id if b is primary else rid("binding:")
        if b is primary:
            nb["displayIds"] = [hole_id]
        else:
            nb["displayIds"] = []
            nb["shadowOf"] = new_primary_id
        new_patches = []
        for pid in b.get("patchIds", []):
            if pid not in patch_map:
                np = copy.deepcopy(mode["patches"][pid])
                np["id"] = patch_map[pid] = rid("patch:")
                mode["patches"][np["id"]] = np
            new_patches.append(patch_map[pid])
        if "patchIds" in b:
            nb["patchIds"] = new_patches
        bindings.append(nb)


def split_hole_canvas(files, canvas_file, hole_id):
    """Verschiebt die Bohrungen auf eine eigene Leinwand, die vor der Gravur
    bearbeitet wird (xTool hält die Ebenenreihenfolge innerhalb einer Leinwand
    nicht zuverlässig ein)."""
    main_id = canvas_file.split("/")[1]
    hid = str(uuid.uuid4())
    doc = json.loads(files[canvas_file])
    hdisp = [d for d in doc["displays"] if d["id"] == hole_id]
    doc["displays"] = [d for d in doc["displays"] if d["id"] != hole_id]
    files[canvas_file] = json.dumps(doc, indent=2).encode()
    files[f"canvases/{hid}/displays-0.json"] = json.dumps({**doc, "displays": hdisp}, indent=2).encode()

    meta_file = f"canvases/{main_id}.json"
    meta = json.loads(files[meta_file])
    hmeta = copy.deepcopy(meta)
    lay = meta["layerData"].pop(HOLE_LAYER)
    for v in meta["layerData"].values():
        v["order"] = max(1, v.get("order", 2) - 1)
    meta["chunkLayout"]["displayCount"] = len(doc["displays"])
    meta["title"] = "2 Gravur + Kontur"
    hmeta.update(id=hid, title="1 Bohrungen", layerData={HOLE_LAYER: lay})
    hmeta["chunkLayout"]["displayCount"] = 1
    hmeta["groupData"] = {}
    files[meta_file] = json.dumps(meta, indent=2).encode()
    files[f"canvases/{hid}.json"] = json.dumps(hmeta, indent=2).encode()

    dev_file = next(n for n in files if n.startswith("devices/") and n.endswith(".json"))
    dev = json.loads(files[dev_file])
    proc = dev["processing"][main_id]
    hproc = copy.deepcopy(proc)
    hproc["id"] = hid
    for m, mode in proc["modes"].items():
        prim = next(b["bindingId"] for b in mode["bindings"] if hole_id in b.get("displayIds", []))
        grp = lambda b: b["bindingId"] == prim or b.get("shadowOf") == prim  # noqa: E731
        hmode = hproc["modes"][m]
        hmode["bindings"] = [dict(b, canvasId=hid) for b in mode["bindings"] if grp(b)]
        mode["bindings"] = [b for b in mode["bindings"] if not grp(b)]
        for md in (mode, hmode):
            used = {p for b in md["bindings"] for p in b.get("patchIds", [])}
            md["patches"] = {k: v for k, v in md["patches"].items() if k in used}
    dev["processing"] = {hid: hproc, **dev["processing"]}
    files[dev_file] = json.dumps(dev, indent=2).encode()
    return hid


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    here = os.path.dirname(os.path.realpath(__file__))  # auch über Symlink in /usr/local/bin
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("dxf", help="Kupfer-DXF aus KiCad (mit Edge.Cuts)")
    ap.add_argument("-t", "--template", default=os.path.join(here, "vorlage_xtool_f2_ultra.xs"),
                    help="Vorlage .xs mit Parametern (Standard: vorlage_xtool_f2_ultra.xs neben dem Skript)")
    ap.add_argument("-o", "--out", help="Ausgabe .xs (Standard: wie DXF, Endung .xs)")
    ap.add_argument("--name", help="Projektname (Standard: Dateiname)")
    ap.add_argument("--mirror", action="store_true", help="spiegeln (Unterseite B.Cu)")
    ap.add_argument("--preview", nargs="?", const=True,
                    help="zusätzlich SVG-Vorschau schreiben (grau = wird graviert, "
                         "rot = Konturschnitt, blau = Bohrungen)")
    ap.add_argument("--drill", action="extend", nargs="+", default=[],
                    help="Excellon-Bohrdatei (mehrfach möglich: PTH, NPTH); Bohrungen werden "
                         "zuerst mit den Schnitt-Parametern ausgeschnitten")
    ap.add_argument("--eine-leinwand", action="store_true",
                    help="Bohrungen nicht auf eigene Leinwand legen, sondern als erste Ebene "
                         "(Reihenfolge wird von xTool nicht immer eingehalten)")
    a = ap.parse_args()
    if not os.path.isfile(a.template):
        sys.exit(f"Vorlage nicht gefunden: {a.template}")
    a.out = a.out or os.path.splitext(a.dxf)[0] + ".xs"

    geo = build_geometry(a.dxf, a.mirror, a.drill)
    z, files = load_xs(a.template)

    canvas_file = next(n for n in files if n.startswith("canvases/") and n.endswith("/displays-0.json"))
    disp_doc = json.loads(files[canvas_file])
    tfill = next(d for d in disp_doc["displays"] if d.get("isFill"))
    tcut = next(d for d in disp_doc["displays"] if not d.get("isFill"))

    cx, cy = template_center(tfill)
    fx, fy = cx - geo["w"] / 2, cy - geo["h"] / 2

    fill = copy.deepcopy(tfill)
    fill["id"] = str(uuid.uuid4())
    place(fill, fx, fy, geo["w"], geo["h"])
    h = hashlib.sha256(geo["fill_d"].encode()).hexdigest()
    fill["vectorRef"] = {"vectorHash": h, "bucketType": "svg", "originalField": "dPath"}
    fill.pop("dPath", None)

    cut = copy.deepcopy(tcut)
    cut["id"] = str(uuid.uuid4())
    place(cut, fx + geo["cut_off"][0], fy + geo["cut_off"][1], geo["cw"], geo["ch"])
    cut["dPath"] = geo["cut_d"]
    cut.pop("vectorRef", None)

    displays = [fill, cut]
    holes = None
    if geo["holes"]:
        hg = geo["holes"]
        holes = copy.deepcopy(tcut)
        holes["id"] = str(uuid.uuid4())
        place(holes, fx + hg["off"][0], fy + hg["off"][1], hg["w"], hg["h"])
        holes.update(dPath=hg["d"], isCompoundPath=True, enableDash=False,
                     layerTag=HOLE_LAYER, layerColor=HOLE_LAYER, zOrder=tcut.get("zOrder", 0) + 1)
        displays.append(holes)
    disp_doc["displays"] = displays
    files[canvas_file] = json.dumps(disp_doc, indent=2).encode()

    canvas_meta = canvas_file.rsplit("/", 1)[0] + ".json"
    cmeta = json.loads(files[canvas_meta])
    cmeta.setdefault("chunkLayout", {})["displayCount"] = len(displays)
    if holes:
        # eigene Ebene für die Bohrungen, ganz vorne -> wird zuerst bearbeitet
        for lay in cmeta["layerData"].values():
            lay["order"] = lay.get("order", 1) + 1
        cmeta["layerData"][HOLE_LAYER] = {"name": HOLE_LAYER.upper(), "order": 1, "visible": True}
    files[canvas_meta] = json.dumps(cmeta, indent=2).encode()

    vec = {"bucketType": "svg", "chunkIndex": 0, "entries": {h: geo["fill_d"]}}
    files["vectors/svg/data-0.json"] = json.dumps(vec, indent=2).encode()
    idx = {"bucketType": "svg", "version": "1.0", "entryCount": 1,
           "entries": {h: {"hash": h, "size": len(geo["fill_d"].encode())}}}
    files["vectors/svg/index.json"] = json.dumps(idx, indent=2).encode()

    idmap = {tfill["id"]: fill["id"], tcut["id"]: cut["id"]}
    dev_file = next(n for n in files if n.startswith("devices/") and n.endswith(".json"))
    dev = json.loads(files[dev_file])
    for proc in dev["processing"].values():
        for mode in proc["modes"].values():
            for b in mode.get("bindings", []):
                b["displayIds"] = [idmap[i] for i in b.get("displayIds", []) if i in idmap]
            mode["ignoredDisplayIds"] = []
            if holes:
                add_hole_bindings(mode, cut["id"], holes["id"])
                mode["data"]["isProcessByLayer"] = True
    files[dev_file] = json.dumps(dev, indent=2).encode()

    hole_canvas = None
    if holes and not a.eine_leinwand:
        hole_canvas = split_hole_canvas(files, canvas_file, holes["id"])

    now = int(time.time() * 1000)
    proj = json.loads(files["project.json"])
    pid = str(uuid.uuid4())
    proj.update(projectId=pid, projectTraceID=pid, created=now, modify=now,
                projectName=a.name or os.path.splitext(os.path.basename(a.out))[0])
    proj.setdefault("customProjectData", {})["projectTraceID"] = pid
    if hole_canvas:
        proj["modules"]["canvases"] = [hole_canvas] + proj["modules"]["canvases"]
        proj["activeCanvasId"] = hole_canvas
    proj.get("versionInfo", {})["savedAt"] = now
    files["project.json"] = json.dumps(proj, indent=2).encode()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in z.infolist():
            n = info.filename
            if n.endswith("/"):
                out.writestr(n, b"")
            else:
                out.writestr(n, files[n])
        names = set(z.namelist())
        for n in sorted(files, key=lambda n: n.count("/")):
            if n not in names:
                d = n.rsplit("/", 1)[0] + "/"
                if d not in names:
                    out.writestr(d, b"")
                    names.add(d)
                out.writestr(n, files[n])
    with open(a.out, "wb") as f:
        f.write(buf.getvalue())
    if a.preview:
        pv = a.preview if isinstance(a.preview, str) else os.path.splitext(a.out)[0] + "_vorschau.svg"
        write_preview(pv, geo)
        print(f"Vorschau: {pv}")
    print(f"{a.out}: Füllung {geo['w']:.2f} x {geo['h']:.2f} mm ({geo['n_fill']} Konturen), "
          f"Schnitt {geo['cw']:.2f} x {geo['ch']:.2f} mm"
          + (f", {geo['holes']['n']} Bohrungen" if geo["holes"] else "")
          + (" auf eigener Leinwand '1 Bohrungen' (zuerst starten)" if hole_canvas
             else " (erste Ebene)" if geo["holes"] else ""))


if __name__ == "__main__":
    main()
