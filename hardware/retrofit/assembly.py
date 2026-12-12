"""DDW replacement insert. Generate a KiCad mechanical scene, never a fabrication PCB."""

import hashlib
import json
import os
import shutil
from functools import cache
from itertools import combinations
from pathlib import Path

import cadquery as cq

from hardware.cabinet.layout import G2_SHA

OUT = Path("build/retrofit/assembly")
MODELS = Path(
    os.environ.get(
        "KICAD10_3DMODEL_DIR", "/Applications/KiCad/KiCad.app/Contents/SharedSupport/3dmodels"
    )
)
W, H = 168, 148  # trial carrier envelope, NOT a dimension of the DDW enclosure
SO = {8: "8_3.9x4.9", 14: "14_3.9x8.7", 16: "16_3.9x9.9"}
parts = {}
drawing = []


def solid(name, w, h, z, color):
    item = cq.Assembly()
    item.add(
        cq.Workplane("XY").box(w, h, z, centered=(True, True, False)).edges("|Z").fillet(1),
        color=cq.Color(*color),
    )
    if name != "LAN":
        mark = {"CUT": "K0   /   STOP", "DOCK": "K1   /   SHUT", "DC": "DC / DC"}[name]
        item.add(
            cq.Workplane("XY").workplane(offset=z).text(mark, 2.6, 0.08, font="Arial"),
            color=cq.Color(0.92, 0.96, 1),
        )
    item.export(str(OUT / f"{name}.step"))
    return name


@cache
def bounds(path):
    return cq.importers.importStep(str(path)).val().BoundingBox()


def place(ref, x, y, model, z=0, rot=0):
    # Coordinates in mm from upper left. Use actual STEP extents, not the pin origin.
    local = ".3dshapes/" not in model
    path = (OUT if local else MODELS) / (model + ".step")
    b = bounds(path)
    dx, dy = -(b.xmin + b.xmax) / 2, -(b.ymin + b.ymax) / 2
    if rot == 180:
        dx, dy = -dx, -dy
    elif rot:
        raise ValueError(rot)
    if ref in parts:
        raise ValueError(ref)
    parts[ref] = (
        x - b.xlen / 2,
        y - b.ylen / 2,
        z + b.zmin,
        x + b.xlen / 2,
        y + b.ylen / 2,
        z + b.zmax,
    )
    root = "${KIPRJMOD}" if local else "${KICAD10_3DMODEL_DIR}"
    drawing.append(f'''(footprint "Fit:{ref}" (layer "F.Cu") (at {x} {y})
        (property "Reference" "{ref}" (at 0 0 0)(layer "F.SilkS") hide (effects(font(size 1 1)(thickness 0.15))))
        (property "Value" "ENVELOPE ONLY" (at 0 0 0)(layer "F.Fab") hide (effects(font(size 1 1)(thickness 0.15))))
        (attr exclude_from_pos_files exclude_from_bom)
        (model "{root}/{model}.step" (offset(xyz {dx} {dy} {z}))(scale(xyz 1 1 1))(rotate(xyz 0 0 {rot}))))''')


def label(x, y, s, size=1.4):
    drawing.append(
        f'(gr_text "{s}" (at {x} {y})(layer "F.SilkS")(effects(font(size {size} {size})(thickness {size * 0.16}))))'
    )


def line(x, y, xx, yy):
    drawing.append(f'(gr_line(start {x} {y})(end {xx} {yy})(layer "F.SilkS")(width 0.25))')


def ic(ref, x, y, pins):
    place(ref, x, y, f"Package_SO.3dshapes/SOIC-{SO[pins]}mm_P1.27mm")


def build():
    parts.clear()
    drawing.clear()
    OUT.mkdir(parents=True, exist_ok=True)
    g2 = Path("build/enclosure/g2.step")
    if hashlib.sha256(g2.read_bytes()).hexdigest() != G2_SHA:
        raise ValueError("Unexpected driver geometry")
    shutil.copyfile(g2, OUT / "G2.step")
    # Approximate module envelopes. The DDW switch is mounted on the lid, not this board.
    dark = (0.12, 0.17, 0.23)
    blue = (0.09, 0.33, 0.58)
    place("ETH", 21, 21, solid("LAN", 26, 37, 1.6, blue), 6)
    place("RJ", 21, 13, "Connector_RJ.3dshapes/RJ45_Molex_9346520x_Horizontal", 7.6, 180)
    place("UETH", 21, 32, "Package_QFP.3dshapes/LQFP-48_7x7mm_P0.5mm", 7.6)
    place(
        "USB",
        48,
        3.5,
        "Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
        rot=180,
    )
    place(
        "COM",
        80,
        3,
        "Connector_Dsub.3dshapes/DSUB-9_Pins_Horizontal_P2.77x2.84mm_EdgePinOffset4.94mm_Housed_MountingHolesOffset4.94mm",
        rot=180,
    )
    place("MCU", 49, 26, "RF_Module.3dshapes/ESP32-S3-WROOM-1")
    ic("RS", 80, 26, 16)
    label(21, 45, "LAN   /   W5500")
    label(48, 10, "USB-C")
    label(49, 43, "ESP32-S3")
    label(80, 14, "RS-232   /   #505")
    label(80, 36, "MAX3232")
    place("BUCK", 116, 18, solid("DC", 27, 21, 13, dark))

    term = "TerminalBlock_Phoenix.3dshapes/TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal"
    for ref, x, y in [("DIRECT", 152, 6), ("SW", 136, 6)]:
        place(ref, x, y, term, rot=180)
    label(152, 15, "DIRECT")
    label(136, 15, "STOP")
    place("K0", 146, 33, solid("CUT", 26, 25, 26, blue))
    place("F1", 113, 41, "Fuse.3dshapes/Fuseholder_Blade_Mini_Keystone_3568")
    label(124, 41, "LOG")
    line(7, 48, 96, 48)
    for i, (x, n, title) in enumerate(
        [(15, 4, "ENC"), (34, 5, "DOCK"), (56, 6, "FIELD"), (80, 6, "LOCAL")]
    ):
        place(
            "J" + str(i), x, 57, f"Connector_JST.3dshapes/JST_XH_B{n}B-XH-A_1x0{n}_P2.50mm_Vertical"
        )
        label(x, 64, title)
    for i in range(7):
        ic("U" + str(11 + i), 12 + i * 13, 77, 14)
    label(24, 86, "INTERLOCKS")
    line(7, 91, 95, 91)
    for i in range(2):
        place("ISO" + str(i), 14 + i * 16, 105, "Package_DIP.3dshapes/DIP-8_W7.62mm")
        ic("MON" + str(i), 14 + i * 16, 120, 8)
    label(22, 130, "GUARD   /   A+B")
    place("SW1", 32, 136, "Button_Switch_SMD.3dshapes/SW_Push_1P1T_NO_CK_KMR2")
    label(19, 136, "RESET")
    place("K1", 69, 114, solid("DOCK", 44, 38, 39, dark))

    line(97, 7, 97, 141)
    for i, (y, axis) in enumerate([(69, "AZ"), (107, "SH")], 1):
        place("F" + str(i + 1), 110, y - 15, "Fuse.3dshapes/Fuseholder_Blade_Mini_Keystone_3568")
        place("G" + str(i), 143, y, "G2", 6)
        label(143, y + 13.5, f"G{i}   /   {axis}   +   I LIMIT")
        place("BUF" + str(i), 110, y, "Capacitor_THT.3dshapes/CP_Radial_D12.5mm_P5.00mm")
        for j in range(2):
            ic("U" + str(19 + 2 * i + j), 122 + j * 10, 128 + (i - 1) * 11, 8)
    for x, s in ((110, "SHUT"), (151, "ROT")):
        place(s, x, 142, term)
        label(x, 133, s)
    label(47, 143, "DDW    /    F     +     FIT STUDY ONLY", 1.45)
    for i in range(7):
        x = 12 + i * 13
        place(f"CB{i}", x + 4.6, 74, "Capacitor_SMD.3dshapes/C_0805_2012Metric")
        for j in range(3):
            place(f"RP{i}_{j}", x - 4.6, 73 + 3 * j, "Resistor_SMD.3dshapes/R_0805_2012Metric")
    for i in range(2):
        place(f"SHUNT{i}", 152, 125 + i * 4, "Resistor_SMD.3dshapes/R_2512_6332Metric")
    for ref, (x0, y0, _, x1, y1, _) in parts.items():
        if not (0 <= x0 < x1 <= W and (y0 >= 0 or ref in {"USB", "COM"}) and y1 <= H):
            raise ValueError("Outside trial outline: " + ref)
    for a, b in combinations(parts, 2):
        p, q = parts[a], parts[b]
        if {a, b} == {"ETH", "RJ"}:  # through-hole Ethernet jack on the module itself
            continue
        if all(min(p[j + 3], q[j + 3]) - max(p[j], q[j]) > 0.01 for j in range(3)):
            raise ValueError(f"Envelopes overlap: {a}, {b}")
    drawing.append(
        f'(gr_rect(start 0 0)(end {W} {H})(stroke(width 0.1)(type default))(fill none)(layer "Edge.Cuts"))'
    )
    (OUT / "DDW-F0.kicad_pro").write_text(
        json.dumps({"meta": {"filename": "DDW-F0.kicad_pro", "version": 1}}, separators=(",", ":"))
        + "\n"
    )
    (OUT / "DDW-F0.kicad_pcb").write_text(
        '(kicad_pcb(version 20240108)(generator "pcbnew")(general(thickness 1.6))(paper "A4")'
        '(title_block(title "DDW insert / FIT ONLY / NO COPPER")(rev "F0"))\n'
        + "\n".join(drawing)
        + ")\n"
    )
    (OUT / "envelopes.json").write_text(json.dumps(parts, indent=2))
    print(
        len(parts),
        "envelopes checked. Z above / below PCB faces, mm:",
        max(v[5] for v in parts.values()),
        -min(v[2] for v in parts.values()) - 1.6,
    )


if __name__ == "__main__":
    build()
