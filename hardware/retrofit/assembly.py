"""DDW replacement insert. Generate a KiCad mechanical scene, never a fabrication PCB."""

import csv
import hashlib
import json
import os
import shutil
from functools import cache
from itertools import combinations
from pathlib import Path

import cadquery as cq

from hardware.cabinet.layout import G2_SHA
from hardware.retrofit.carrier import CARDS, GAP, LID, RISE, SUPPORTS, TERMINALS, THICK, H, W, point

OUT = Path("build/retrofit/4p4c")
MODELS = Path(
    os.environ.get(
        "KICAD10_3DMODEL_DIR", "/Applications/KiCad/KiCad.app/Contents/SharedSupport/3dmodels"
    )
)
SO = {8: "8_3.9x4.9", 14: "14_3.9x8.7", 16: "16_3.9x9.9"}
parts = {}
drawing = []
moving = {}
LOGIC_Z = DRIVE_Z = RISE
LIFT = 40
METAL = (0.73, 0.76, 0.8)
JACK_DEPTH = 18.05
JACK_LIP = 1.5  # projection beyond the control module edge for plug access


def solid(name, w, h, z, color):
    item = cq.Assembly()
    item.add(
        cq.Workplane("XY")
        .box(w, h, z, centered=(True, True, False))
        .edges("|Z")
        .fillet(min(w, h, 3) * 0.29),
        color=cq.Color(*color),
    )
    if name in {"Q0", "Q1", "A1", "A2", "A4", "DC", "LAN", "S3", "R30", "R31"}:
        mark = {
            "Q0": "Q0 / DC",
            "Q1": "Q1 / SH",
            "DC": "DC / DC",
            "S3": "ESP32-S3   /   N8R8",
            "LAN": "WIZ850io",
        }.get(name, name)
        item.add(
            cq.Workplane("XY").workplane(offset=z).text(mark, 2.6, 0.08, font="Arial"),
            color=cq.Color(0.92, 0.96, 1),
        )
    item.export(str(OUT / f"{name}.step"))
    return name


@cache
def bounds(path):
    return cq.importers.importStep(str(path)).val().BoundingBox()


def place(ref, x, y, model, z=0, rot=0, group=""):
    # Coordinates in mm from upper left. Use actual STEP extents, not the pin origin.
    local = ".3dshapes/" not in model
    path = (OUT if local else MODELS) / (model + ".step")
    b = bounds(path)
    dx, dy = -(b.xmin + b.xmax) / 2, -(b.ymin + b.ymax) / 2
    width, depth = (b.ylen, b.xlen) if rot % 180 else (b.xlen, b.ylen)
    moving[ref] = group
    if ref in parts:
        raise ValueError(ref)
    parts[ref] = (
        x - width / 2,
        y - depth / 2,
        z + b.zmin,
        x + width / 2,
        y + depth / 2,
        z + b.zmax,
    )
    root = "${KIPRJMOD}" if local else "${KICAD10_3DMODEL_DIR}"
    drawing.append(
        lambda lift: (
            f'''(footprint "Fit:{ref}" (layer "F.Cu") (at {x} {y} {rot})
        (property "Reference" "{ref}" (at 0 0 0)(layer "F.SilkS") hide (effects(font(size 1 1)(thickness 0.15))))
        (property "Value" "ENVELOPE ONLY" (at 0 0 0)(layer "F.Fab") hide (effects(font(size 1 1)(thickness 0.15))))
        (attr exclude_from_pos_files exclude_from_bom)
        (model "{root}/{model}.step" (offset(xyz {dx} {dy} {z + (lift if group else 0)}))(scale(xyz 1 1 1))(rotate(xyz 0 0 0))))'''
        )
    )


def label(x, y, s, size=1.4):
    drawing.append(
        f'(gr_text "{s}" (at {x} {y})(layer "F.SilkS")(effects(font(size {size} {size})(thickness {size * 0.16}))))'
    )


def line(x, y, xx, yy):
    drawing.append(f'(gr_line(start {x} {y})(end {xx} {yy})(layer "F.SilkS")(width 0.25))')


def ic(ref, x, y, pins, z=0, group=""):
    place(ref, x, y, f"Package_SO.3dshapes/SOIC-{SO[pins]}mm_P1.27mm", z, group=group)


def hardware():
    """Simplified fastener and paired signal connector envelopes."""
    for name, h, r in [("POST", LOGIC_Z, 2.75), ("M3", DRIVE_Z, 3.5), ("HEAD", 2.5, 2.7)]:
        body = cq.Workplane("XY").circle(r).extrude(h)
        if name == "HEAD":
            body = body.faces(">Z").workplane().polygon(6, 3).cutBlind(-1.5)
        else:
            body = body.faces(">Z").workplane().hole(3, 4)
        part = cq.Assembly()
        part.add(body, color=cq.Color(*METAL))
        part.export(str(OUT / f"{name}.step"))
    for kind, n, pitch, h in [("CPU", 16, 2.54, LOGIC_Z), ("DRV", 5, 2.54, DRIVE_Z)]:
        # Reserved mating space. Not a claim about the fit of a specific header pair.
        for side, height in [("SOCKET", h - 2.5), ("PLUG", 2.5)]:
            solid(kind + side, 2 * pitch, n * pitch, height, (0.15, 0.16, 0.18))


def bridge_model():
    """Show the integral G2 connections at the hole centres in Pololu's STEP."""
    bridge = cq.Assembly()
    original = cq.importers.importStep(str(OUT / "G2.step"))
    # Keep the original coloured model separate. The added parts lie within
    # its XY projection. Check actual volumes instead of bounding boxes here.
    for kind, points, r in [
        ("M2", [(8.255, 2.286), (24.13, 18.034)], 1.9),
        ("power", [(30.734, 2.66 + 5 * i) for i in range(4)], 0.85),
        ("signal", [(1.27, 1.27 + 2.54 * i) for i in range(8)], 0.32),
    ]:
        for x, y in points:
            profile = cq.Workplane("XY", origin=(x, y, -4)).circle(r)
            if kind == "M2":
                profile = profile.circle(1.05)
            stem = profile.extrude(4 if kind == "M2" else 6)
            if original.val().intersect(stem.val()).Volume() > 1e-4:
                raise ValueError(f"G2 interference at {x}, {y}")
            bridge.add(stem, color=cq.Color(*METAL))
    bridge.export(str(OUT / "LINKS.step"))


def audiostar_jack():
    """Evercom 5301-440XXX Rev A. The mating face is at Y=0, tab down.

    Housing, drill centres and lead pitch follow the drawing. The cavity,
    contact springs and retention barbs are simplified for the fit study.
    """
    jack = cq.Assembly()
    dark = cq.Color(0.10, 0.12, 0.16)
    width, height = 11.10, 11.45
    shell = cq.Workplane("XY").box(width, JACK_DEPTH, height, centered=(True, False, False))
    shell = shell.edges("|Y").fillet(0.28)
    for w, z, h in [(8.7, 2.55, 7.45), (5.25, 1.0, 2), (3.2, -0.1, 1.2)]:
        mouth = cq.Workplane("XY", origin=(0, -0.1, z)).box(w, 12, h, centered=(True, False, False))
        shell = shell.cut(mouth)
    jack.add(shell, color=dark)
    for x in (-3.75, 3.75):
        post = cq.Workplane("XY", origin=(x, 7.90, 0)).circle(1.55).extrude(-3.85)
        slot = cq.Workplane("XY", origin=(x, 7.90, -3.85)).box(
            0.5, 4, 3.5, centered=(True, True, False)
        )
        jack.add(post.edges("<Z").chamfer(0.45).cut(slot), color=dark)
    for index in range(4):
        # Pin 1 is 1.91 mm to the right of the left locating post.
        x = -3.75 + 1.91 + index * 1.27
        y = 7.90 + 8.89 - (0 if index % 2 else 2.54)
        jack.add(
            cq.Workplane("XY", origin=(x, y, 0)).circle(0.23).extrude(-3), color=cq.Color(*METAL)
        )
        wire = cq.Solid.makeCylinder(0.23, 9.6, (1.02 * (index - 1.5), 1, 10.05), (0, 1, -0.36))
        jack.add(wire, color=cq.Color(0.97, 0.73, 0.21))
    jack.export(str(OUT / "5301-4P4C.step"))


def shield(name, x, y, w, h, z, fasteners, header, title):
    logic = name == "CPU"
    style = "CPU" if logic else "DRV"
    board = cq.Assembly()
    body = cq.Workplane("XY").box(w, h, THICK, centered=(True, True, False)).edges("|Z").fillet(1.5)
    top = z + THICK
    for i, (u, v) in enumerate(fasteners):
        place(f"{name}_POST{i}", x + u, y + v, "POST" if logic else "M3")
        place(f"{name}_HEAD{i}", x + u, y + v, "HEAD", top, group=name)
        pt = (u - w / 2, h / 2 - v)
        bore = cq.Workplane("XY").center(*pt).circle(1.7).extrude(THICK)
        body = body.cut(bore)
        pad = cq.Workplane("XY", origin=(*pt, THICK)).circle(3.8).circle(1.7).extrude(0.005)
        board.add(pad, color=cq.Color(0.87, 0.67, 0.25))
    board.add(body, color=cq.Color(*((0.09, 0.24, 0.5) if logic else (0.11, 0.22, 0.25))))
    mx, my = (44, 19) if logic else (32, 6)
    board.add(
        cq.Workplane("XY", origin=(mx - w / 2, h / 2 - my, THICK)).text(
            title, 2.6, 0.005, font="Arial"
        ),
        color=cq.Color(0.96, 0.96, 1),
    )
    board.export(str(OUT / f"{name}.step"))
    b = bounds(OUT / f"{name}.step")
    if abs(b.xlen - w) > 0.01 or abs(b.ylen - h) > 0.01:
        raise ValueError(f"{name}: artwork would shift the module off its fasteners")
    place(name, x + w / 2, y + h / 2, name, z, group=name)
    hx, hy = header
    place(name + "_SOCKET", x + hx, y + hy, style + "SOCKET")
    place(name + "_PLUG", x + hx, y + hy, style + "PLUG", z - 2.5, group=name)
    return top


def mount(card):
    x, y, w, h = card.outline
    hx, hy = tuple((u + v) / 2 for u, v in zip(card.header[0], card.header[-1], strict=True))
    posts = [(u - x, v - y) for u, v in card.posts]
    return shield(card.ref, x, y, w, h, RISE, posts, (hx - x, hy - y), card.title)


def controller():
    top = mount(CARDS[0])
    # Outer dimensions include headers. Confirm actual modules against the gauge.
    # Keep the antenna end and USB connector accessible from above and the left.
    place("A3", 31.5, 65, solid("S3", 63, 26, 13, (0.07, 0.18, 0.24)), top, group="CPU")
    place("A3_ETH", 13, 37, solid("LAN", 26, 25, 7, (0.12, 0.26, 0.55)), top, group="CPU")
    place(
        "RJ", 13, 37, "Connector_RJ.3dshapes/RJ45_Molex_9346520x_Horizontal", top + 10.5, -90, "CPU"
    )
    place(
        "USB",
        3.5,
        65,
        "Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
        top + 14.1,
        -90,
        "CPU",
    )
    audiostar_jack()
    place("J6", JACK_DEPTH / 2 - JACK_LIP, 95, "5301-4P4C", top, -90, "CPU")
    place("SW1", 46, 42, "Button_Switch_SMD.3dshapes/SW_Push_1P1T_NO_CK_KMR2", top, group="CPU")


def driver(i):
    card = CARDS[1 if i else 2]
    x, y, _, _ = card.outline
    name = card.ref
    top = mount(card)
    place(f"G{i + 1}", x + 25, y + 23, "G2", top + 4, group=name)
    links = bounds(OUT / "LINKS.step")
    place(
        f"L{i + 1}",
        x + 25 - 16.51 + (links.xmin + links.xmax) / 2,
        y + 23 + 10.16 - (links.ymin + links.ymax) / 2,
        "LINKS",
        top + 4,
        group=name,
    )
    place(
        f"C{i + 1}",
        x + 51,
        y + 23,
        "Capacitor_THT.3dshapes/CP_Radial_D12.5mm_P5.00mm",
        top,
        group=name,
    )
    # Bus shunt and motor paths stay off the perforated signal grid.
    r = f"R{30 + i}"
    place(r, x + 32, y + 42, solid(r, 17, 6, 4, METAL), top, group=name)


def adapters():
    # Do not display a bare SOIC where a 0.6 inch adapter will actually go.
    positions = {}
    with Path("build/retrofit/bench/carrier.csv").open(encoding="utf-8-sig") as source:
        for row in list(csv.reader(source, delimiter=";"))[1:]:
            zone, pad, ref, net, xx, yy, layer = row
            if point(zone, pad) != (float(xx), float(yy)):
                raise ValueError("Regenerate the carrier coordinates")
            if ref.startswith("Х"):
                continue
            positions.setdefault(ref.split(".")[0], []).append((float(xx), float(yy), layer))
    created = set()
    for ref, points in positions.items():
        first, last = points[0], points[-1]
        x = sum(p[0] for p in points) / len(points)
        y = sum(p[1] for p in points) / len(points)
        upper = first[2] == "CTRL"
        z = RISE + THICK if upper else 0
        group = "CPU" if upper else ""
        if ref.startswith("U"):
            count = len(points)
            model = "SOIC" + str(count)
            if model not in created:
                created.add(model)
                solid(model, 18, (count // 2 - 1) * 2.54 + 4, 4, (0.08, 0.32, 0.22))
            place("ADP" + ref, x, y, model, z, group=group)
            ic(ref, x, y, count, z + 4, group)
        else:
            model = "RC" if ref.startswith("C") else "RES"
            if model not in created:
                created.add(model)
                solid(
                    model,
                    3.2 if model == "RC" else 7.7,
                    1.9,
                    3.5,
                    (0.68, 0.39, 0.16) if model == "RC" else (0.23, 0.53, 0.74),
                )
            place(ref, x, y, model, z, 90 if first[0] == last[0] else 0, group)


def base():
    for name, x, y, w, h, t in (
        ("DC", 31, 132, 27, 21, 13),
        ("Q0", 122, 120, 28, 27, 16),
        ("Q1", 88, 118, 33, 24, 16),
        ("A1", 58, 131, 22, 22, 10),
        ("A2", 80, 138, 20, 13, 10),
        ("A4", 99, 138, 16, 13, 10),
    ):
        place(
            "PS1" if name == "DC" else name,
            x,
            y,
            solid(
                name, w, h, t, (0.14, 0.26, 0.31) if name.startswith("A") else (0.09, 0.33, 0.58)
            ),
        )
    fuse = "Fuse.3dshapes/Fuseholder_Blade_Mini_Keystone_3568"
    for ref, x, y in [("F1", 124, 141), ("F2", 149, 30), ("F3", 149, 19)]:
        place(ref, x, y, fuse)
    # KiCad's side-pin HB9500 is a volume proxy only, not a verified KEFA land pattern.
    terminal = "TerminalBlock_Ningbo-Kagnex.3dshapes/TerminalBlock_Ningbo-Kagnex_HB9500_1x02_P9.5mm"
    for ref, y, text in TERMINALS:
        place(ref, 150, y, terminal, rot=90)
        label(150, y + 11.55, ref + "  " + text, 1.05)
    for ref, x, pins, title in [
        ("ENC", 23, 4, "ENC"),
        ("DOCK", 40, 5, "DOCK"),
        ("FIELD", 60, 6, "FIELD"),
    ]:
        y = 7
        place(ref, x, y, f"Connector_JST.3dshapes/JST_XH_B{pins}B-XH-A_1x0{pins}_P2.50mm_Vertical")
        label(x, y + 5.5, title, 1.25)
    adapters()
    for x, y in SUPPORTS:
        drawing.append(
            f'(gr_circle(center {x} {y})(end {x + 5} {y})(stroke(width 0.25)(type dash))(fill none)(layer "F.SilkS"))'
        )
    line(71.5, 3, 71.5, 100)
    line(138.5, 12, 138.5, 135)


def overlap(a, b):
    return all(min(a[j + 3], b[j + 3]) - max(a[j], b[j]) > 0.01 for j in range(3))


def validate():
    # No drilling assumed. Allow for the screw head/tool at all four provisional mounts.
    zones = [(x - 5, y - 5, -8, x + 5, y + 5, 65) for x, y in SUPPORTS]
    for ref, box in parts.items():
        x0, y0, z0, x1, y1, _ = box
        if not ((x0 >= 0 or ref in {"USB", "J6"}) and x1 <= W and 0 <= y0 < y1 <= H):
            raise ValueError("Outside trial outline: " + ref)
        if any(overlap(box, zone) for zone in zones) or z0 + THICK + GAP < 2:
            raise ValueError("Insufficient mounting clearance: " + ref)
        if "_HEAD" in ref or ref in {"J1", "J2", "J7", "J8"}:
            # Vertical driver access, reserving the entire plan of each terminal block.
            tool = (*box[:2], box[5], *box[3:5], 100)
            for other, p in parts.items():
                if overlap(tool, p):
                    raise ValueError(f"Tool blocked: {ref} by {other}")
    for a, b in combinations(parts, 2):
        p, q = parts[a], parts[b]
        # The through-hole tails pass through the module's own laminate.
        if (a, b) in {("G1", "L1"), ("G2", "L2")}:
            continue  # solid intersections tested in bridge_model
        if (a in {"CPU", "SHUT", "ROT"} and moving[b] == a) or (
            b in {"CPU", "SHUT", "ROT"} and moving[a] == b
        ):
            continue
        if overlap(p, q):
            raise ValueError(f"Envelopes overlap: {a}, {b} {p} {q}")
        for first, second in [(a, b), (b, a)]:
            if moving[first] and moving[first] != moving[second]:
                box = parts[first]
                if overlap((*box[:5], box[5] + LIFT), parts[second]):
                    raise ValueError(f"Lift blocked: {first} by {second}")


def build():
    parts.clear()
    bounds.cache_clear()
    drawing.clear()
    moving.clear()
    OUT.mkdir(parents=True, exist_ok=True)
    g2 = Path("build/enclosure/g2.step")
    if hashlib.sha256(g2.read_bytes()).hexdigest() != G2_SHA:
        raise ValueError("Unexpected driver geometry")
    shutil.copyfile(g2, OUT / "G2.step")
    hardware()
    bridge_model()
    base()
    controller()
    driver(1)
    driver(0)
    validate()
    from hardware.retrofit.gauge import print_gauge

    print_gauge(OUT / "DDW-F0-fit.pdf", parts)
    drawing.append(
        f'(gr_rect(start 0 0)(end {W} {H})(stroke(width 0.1)(type default))(fill none)(layer "Edge.Cuts"))'
    )
    for suffix, lift in [("", 0), ("-lift", LIFT)]:
        name = "DDW-F0" + suffix
        content = [item(lift) if callable(item) else item for item in drawing]
        (OUT / f"{name}.kicad_pro").write_text(
            json.dumps({"meta": {"filename": name + ".kicad_pro", "version": 1}}) + "\n"
        )
        (OUT / f"{name}.kicad_pcb").write_text(
            '(kicad_pcb(version 20240108)(generator "pcbnew")(general(thickness 1.6))(paper "A4")'
            '(title_block(title "DDW insert / FIT ONLY / NO COPPER")(rev "F0"))\n'
            + "\n".join(content)
            + ")\n"
        )
    (OUT / "envelopes.json").write_text(json.dumps(parts, indent=2))
    print(
        len(parts),
        "envelopes checked. Minimum inside depth with 5mm reserve:",
        round(GAP + THICK + max(v[5] for v in parts.values()) + LID, 2),
    )


if __name__ == "__main__":
    build()
