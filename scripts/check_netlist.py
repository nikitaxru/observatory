"""Verify hardwired interlocks in the exported netlist and derive the assembly list."""

import csv
from xml.etree import ElementTree

from factory.service import REVISION
from factory.spec import expected_mask, vectors
from hardware.logic import GateNetwork, node_map, unpopulated


def check(path, bom):
    root = ElementTree.parse(path)
    sheets = root.findall("./design/sheet")
    assert sheets and all(s.findtext("title_block/rev") == REVISION for s in sheets), REVISION
    omitted = unpopulated(root)
    assert omitted == {"J10", "R34", "R35", "C16"}, omitted
    print("KiCad base assembly, DNP:", sorted(omitted))
    nets = root.findall("./nets/net")
    # Each short signal name has to be unambiguous across the hierarchy.
    assert len({n.get("name").split("/")[-1] for n in nets}) == len(nets)
    nodes = node_map(root)
    for ref, ordered in {
        "J1": "V5 GND",
        "J2": "IR GND A_IN B_IN",
        "J3": "V33 IDX_IN OP_IN CL_IN GND",
        "J4": "V33 DRY_IN AC_IN SAFE_IN FB_IN GND",
        "J5": "GND AZ_PWM DIR AZ_OK AZ_CS",
        "J6": "GND SH_PWM DIR SH_OK SH_CS",
        "J7": "GND COIL_EN",
        "J8": "SENSE GND",
        "J9": "V33 KEY_IN",
        "J10": "V5 GND MAG_IN",
        "R1": "IR V5",
        "R2": "A_IN ENC_A",
        "R3": "ENC_A V33",
        "R4": "B_IN ENC_B",
        "R5": "ENC_B V33",
        "C1": "ENC_A GND",
        "C2": "ENC_B GND",
        "R34": "MAG_IN V33",
        "R35": "MAG_IN MAG",
        "C16": "MAG GND",
        "R32": "KEY_IN KEY",
        "R33": "KEY GND",
        "C15": "KEY GND",
        "D1": "VSYS V5",
        "R27": "AZ_I AZ_CS",
        "R28": "SH_I SH_CS",
        "R36": "AZ_I GND",
        "R37": "SH_I GND",
        "R29": "V33 SENSE",
        "R30": "GND SENSE",
        "R31": "PROBE SENSE",
        "C10": "PROBE GND",
    }.items():
        assert [nodes[ref, i + 1] for i in range(len(ordered.split()))] == ordered.split(), ref
    # Keep the electrical model tied to the assembled encoder and current inputs.
    for ref, value in {
        "R1": "220R",
        "R2": "1k",
        "R3": "68k",
        "R4": "1k",
        "R5": "68k",
        "R27": "1k",
        "R28": "1k",
        "R36": "10k",
        "R37": "10k",
        "C1": "1n",
        "C2": "1n",
    }.items():
        assert root.findtext(f'./components/comp[@ref="{ref}"]/value') == value, ref
    gpio = {
        int(n.get("pinfunction").split("_")[0][2:]): nodes["U1", int(n.get("pin"))]
        for n in root.findall('./nets/net/node[@ref="U1"]')
        if n.get("pinfunction", "").startswith("GP")
    }
    for start, ordered in [
        (0, "ENC_A ENC_B INDEX OPEN CLOSED DRY MAINS SAFE AZ_OK SH_OK PROOF KEY MAG"),
        (16, "PWM DIR SELECT ARM"),
        (26, "AZ_I SH_I PROBE"),
    ]:
        assert all(gpio[i] == name for i, name in enumerate(ordered.split(), start))
    assert gpio[13].startswith("unconnected-") and gpio[14].startswith("unconnected-")
    logic = GateNetwork(root)
    for vector in vectors():
        actual = logic.outputs(vector.inputs, vector.drive)
        assert actual == expected_mask(vector), (vector, actual)
        assert actual & 3 != 3
    print("KiCad netlist: pin map and all 256 static interlock states in both directions passed")

    with bom.open("w", newline="") as file:
        table = csv.writer(file)
        table.writerow(["Reference", "Value", "Footprint", "Sheet", "DNP", "Pin order"])
        for item in root.findall("./components/comp"):
            ref = item.get("ref")
            if ref.startswith("#"):
                continue
            pins = sorted((pin, n) for (key, pin), n in nodes.items() if key == ref)
            table.writerow(
                [
                    ref,
                    item.findtext("value"),
                    item.findtext("footprint"),
                    item.find("sheetpath").get("names"),
                    "DNP" if ref in omitted else "",
                    " ".join(n if not n.startswith("unconnected-") else "-" for _, n in pins),
                ]
            )
