"""Parametric control cabinet, mechanical review only. Requires the separate CAD environment."""

import csv
import hashlib
import json
from pathlib import Path

import cadquery as cq
import ezdxf
from cadquery import Vector
from OCP.BRepAdaptor import BRepAdaptor_Surface

from .layout import BOARDS, DRIVES, G2_SHA, HEIGHT, ITEMS, PORTS, RAILS, WIDTH, holes, validate

OUT = Path("build/cabinet")
SRC = Path("build/delivery")
G2 = Path("build/enclosure/g2.step")
SHELL = "314552"
STEEL = "9baeb4"
WHITE = "e5ece9"
DARK = "1c2c34"
TEAL = "108673"
ORANGE = "ed9a37"
BASE = cq.Assembly(name="DDW")


def add(group, obj, color):
    rgb = [int(color[k : k + 2], 16) / 255 for k in (0, 2, 4)]
    BASE.add(obj, name=f"{group}_{len(BASE.children):04}", color=cq.Color(*rgb, 1, True))


def box(group, x, y, z, w, h, d, color, r=0):
    p = cq.Workplane("XY").box(w, h, d, centered=False)
    if r:
        p = p.edges("|Z").fillet(r)
    add(group, p.val().translate((x, y, z)), color)


def cyl(x, y, z, r, h):
    return cq.Solid.makeCylinder(r, h, Vector(x, y, z))


def plate():
    # Back wall + four returns of the enclosure, no mains distribution.
    box("shell", -35, -50, -27, 500, 650, 2, SHELL)
    for x in (-35, 462):
        box("shell", x, -50, -25, 3, 650, 213, SHELL)
    for y in (-50, 597):
        box("shell", -32, y, -25, 494, 3, 213, SHELL)
    panel = cq.Solid.makeBox(WIDTH, HEIGHT, 2, Vector(0, 0, -2))
    drawing = ezdxf.new("R2010", units=ezdxf.units.MM)
    for layer in ("OUTLINE", "DRILL", "REFERENCE"):
        drawing.layers.add(layer)
    ms = drawing.modelspace()
    ms.add_lwpolyline(
        [(0, 0), (WIDTH, 0), (WIDTH, HEIGHT), (0, HEIGHT)],
        close=True,
        dxfattribs={"layer": "OUTLINE"},
    )
    for ref, x, y, diam in holes():
        panel = panel.cut(cyl(x, y, -3, diam / 2, 4))
        ms.add_circle((x, y), diam / 2, dxfattribs={"layer": "DRILL"})
        if not ref.startswith("DIN"):
            r = 2.7 if ref in BOARDS else 1.85
            add(ref, cyl(x, y, 0, r, 12).cut(cyl(x, y, 0, diam / 2, 12)), STEEL)
        else:
            add(ref, cyl(x, y, 1, 4, 2), DARK)
    add("tray", panel, "b6c4c9")
    for ref, p in ITEMS.items():
        ms.add_lwpolyline(
            [(p.x, p.y), (p.x + p.w, p.y), (p.x + p.w, p.y + p.h), (p.x, p.y + p.h)],
            close=True,
            dxfattribs={"layer": "REFERENCE"},
        )
        ms.add_text(ref, height=4, dxfattribs={"layer": "REFERENCE"}).set_placement(
            (p.x + 6, p.y + 8)
        )
    drawing.saveas(OUT / "panel-review.dxf")
    for x, y, w in RAILS:
        box("rail", x, y - 12, 0, w, 24, 1, STEEL)
        for s in (-1, 1):
            box("rail", x, y + s * 11 - 0.5, 1, w, 1, 5.5, STEEL)
            box("rail", x, y + s * 14 - 3.5, 6.5, w, 7, 1, "8498a2")
    for y in (202, 370):
        box("duct", 12, y, 0, 401, 21, 28, "80959d", 2)
        box("duct", 11, y - 1, 28, 403, 23, 2, WHITE, 1)
    with (OUT / "panel-holes.csv").open("w", newline="") as f:
        rows = csv.writer(f)
        rows.writerow(["ref", "x_mm", "y_mm", "diameter_mm"])
        for ref, x, y, dia in holes():
            rows.writerow([ref, round(x, 3), round(y, 3), dia])


def door():
    leaf = cq.Solid.makeBox(500, 650, 5, Vector(-35, -50, 188))
    for name, (x, y) in PORTS.items():
        # Placeholders for D-series and DB9 feedthroughs, not panel machining files.
        leaf = leaf.cut(cyl(x, y, 187, 12, 8))
        box("door", x - 19, y - 18, 193, 38, 36, 4, DARK, 3)
        w, h = {"LAN": (16, 14), "PC-A": (15, 7), "USB-B": (12, 12), "RS-232": (24, 11)}[name]
        box("door", x - w / 2 - 1, y - h / 2 - 1, 197, w + 2, h + 2, 3, STEEL, 1)
        box("door", x - w / 2, y - h / 2, 200, w, h, 1, "06161c", 1)
        if name == "RS-232":
            for row, n in enumerate([5, 4]):
                for i in range(n):
                    add(
                        "door",
                        cyl(
                            x + (i - (n - 1) / 2) * 4,
                            y + 2 - 4 * row,
                            201,
                            0.65,
                            2,
                        ),
                        "cca350",
                    )
        for dx in (-14, 14):
            add("door", cyl(x + dx, y + dx, 197, 1.65, 1), STEEL)
    for x, r, c in ((65, 30, "bb3428"), (193, 13, TEAL), (315, 13, DARK)):
        leaf = leaf.cut(cyl(x, 126, 187, 11, 8))
        add("door", cyl(x, 126, 193, r + 7, 4), "efbd37" if x == 65 else STEEL)
        add("door", cyl(x, 126, 197, r - 4, 11), DARK)
        add("door", cyl(x, 126, 208, r, 12), c)
    add("door", leaf, SHELL)


def peripherals():
    # The tray below the PC allows for different local mini PC revisions.
    for ref in ("PC", "H1", "U1"):
        p = ITEMS[ref]
        box(ref, p.x, p.y, 0, p.w, p.h, 4, SHELL, 4)
        if ref == "PC":
            box(ref, p.x + 10, p.y + 4, 4, 124, 112, 40, DARK, 7)
            box(ref, p.x + 10, p.y + 4, 44, 124, 112, 1, "3b5665", 7)
            for i in range(11):
                box(ref, p.x + 22 + i * 9, p.y + 87, 45, 3, 18, 1, DARK, 1)
        elif ref == "H1":
            box(ref, p.x + 4, p.y + 2.5, 4, 108, 35, 14, DARK, 4)
            for k in range(4):
                box(ref, p.x + 12 + k * 25, p.y + 6, 18, 16, 7, 1, STEEL, 1)
                box(ref, p.x + 13 + k * 25, p.y + 7, 19, 14, 5, 1, DARK)
        else:
            box(ref, p.x + 4, p.y + 5, 4, 92, 22, 15, DARK, 3)
            box(ref, p.x + 72, p.y + 4, 19, 21, 24, 2, STEEL, 1)
    for ref in ("PS", "F", "S", "K0", "Q", "K1", "X1", "X2"):
        p = ITEMS[ref]
        n = {"F": 4, "X1": 24, "X2": 12}.get(ref, 1)
        stride = p.w / n
        for i in range(n):
            x = p.x + i * stride
            color = {
                "S": "eab32d",
                "K0": SHELL,
                "K1": SHELL,
                "Q": TEAL,
                "X1": "587483",
                "X2": "516472",
            }.get(ref, WHITE)
            top = p.depth
            box(ref, x, p.y, 7.5, stride - 0.4, p.h, top - 10, color, 1)
            box(
                ref,
                x + 0.35,
                p.y + p.h * 0.32,
                top - 2.5,
                stride - 1.1,
                p.h * 0.36,
                2.5,
                TEAL if ref == "PS" else color,
            )
            for yy in (p.y + 8, p.y + p.h - 8):
                for pin in range(3 if ref in ("K0", "K1") else 1):
                    cx = x + stride * ((pin + 0.5) / 3 if ref in ("K0", "K1") else 0.5)
                    r = min(4, stride * 0.28)
                    add(ref, cyl(cx, yy, top - 2.5, r, 1.2), DARK)
                    add(ref, cyl(cx, yy, top - 1.3, r * 0.66, 0.5), STEEL)
            if ref == "F":
                box(ref, x + 3, p.y + 35, top, stride - 6, 19, 4, DARK, 1)
    for ref in ("P1", "P2"):
        p = ITEMS[ref]
        box(ref, p.x, p.y, 0, p.w, p.h, 4, DARK, 3)
        box(ref, p.x + 3, p.y + 5, 4, 18, 42, 23, ORANGE, 2)
        add(ref, cyl(p.x + 36, p.y + 26, 4, 12, 44), SHELL)
        add(ref, cyl(p.x + 36, p.y + 26, 48, 10, 1), STEEL)


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    layout = validate()
    if hashlib.sha256(G2.read_bytes()).hexdigest() != G2_SHA:
        raise ValueError("unexpected Pololu md31b CAD model")
    plate()
    peripherals()
    door()
    motor = cq.importers.importStep(str(G2)).val()
    shapes = {}
    for ref in DRIVES:
        p = ITEMS[ref]
        shapes[ref] = motor.translate((p.x, p.y, 12))
        add(ref, shapes[ref], TEAL)
    # The viewer uses KiCad's detailed GLBs for these boards, with native silkscreen.
    BASE.export(str(OUT / "frame.glb"), tolerance=0.05, angularTolerance=0.25)
    for ref, (name, *_) in BOARDS.items():
        shape = cq.importers.importStep(str(SRC / (name + ".step"))).val()
        shapes[ref] = shape.translate(tuple(layout[ref]["origin"]))
        add(ref, shapes[ref], TEAL)
    for ref, shape in shapes.items():
        part = ITEMS[ref]
        b = shape.BoundingBox()
        if (
            b.zmin < 5
            or b.zmax > part.depth
            or abs(b.xmin - part.x) > 0.02
            or abs(b.ymin - part.y) > 0.02
        ):
            raise ValueError("unexpected envelope " + ref)
        axes = []
        for face in shape.Faces():
            if face.geomType() != "CYLINDER":
                continue
            c = BRepAdaptor_Surface(face.wrapped).Cylinder()
            if abs(c.Axis().Direction().Z()) > 0.999:
                axes.append((c.Location().X(), c.Location().Y(), c.Radius() * 2))
        for name, x, y, d in holes():
            if name == ref and not any(
                abs(x - a) < 0.02 and abs(y - b) < 0.02 and abs(d - diam) < 0.03
                for a, b, diam in axes
            ):
                raise ValueError(f"missing mounting axis {name} {x} {y}")
    (OUT / "layout.json").write_text(json.dumps(layout, ensure_ascii=False, indent=2))
    BASE.export(str(OUT / "DDW-cabinet.step"))
    print("STEP exported, mounting axes checked")


if __name__ == "__main__":
    build()
