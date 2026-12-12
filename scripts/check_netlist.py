"""Verify hardwired interlocks in the exported netlist and derive the assembly list."""

import csv
import itertools
from xml.etree import ElementTree


def check(path, bom):
    root = ElementTree.parse(path)
    omitted = {
        part.get("ref")
        for part in root.findall("./components/comp")
        if part.find("./property[@name='dnp']") is not None
    }
    assert omitted == {"J10", "R34", "R35", "C16"}, omitted
    print("KiCad base assembly, DNP:", sorted(omitted))
    nets = root.findall("./nets/net")
    # Each short signal name has to be unambiguous across the hierarchy.
    assert len({n.get("name").split("/")[-1] for n in nets}) == len(nets)
    nodes = {
        (node.get("ref"), int(node.get("pin"))): net.get("name").split("/")[-1]
        for net in root.findall("./nets/net")
        for node in net.findall("node")
    }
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
        "R34": "MAG_IN V33",
        "R35": "MAG_IN MAG",
        "C16": "MAG GND",
        "R32": "KEY_IN KEY",
        "R33": "KEY GND",
        "C15": "KEY GND",
        "D1": "VSYS V5",
        "R29": "V33 SENSE",
        "R30": "GND SENSE",
        "R31": "PROBE SENSE",
        "C10": "PROBE GND",
    }.items():
        assert [nodes[ref, i + 1] for i in range(len(ordered.split()))] == ordered.split(), ref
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
    devices = {
        item.get("ref"): item.findtext("value") for item in root.findall("./components/comp")
    }
    gates = []
    for ref in ["U2", "U3", "U4"]:
        assert nodes[ref, 7] == "GND" and nodes[ref, 14] == "V33"
        assert devices[ref] in ("SN74HCS08D", "SN74HCS00D")
        for a, b, y in [(1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11)]:
            gates.append(
                (nodes[ref, a], nodes[ref, b], nodes[ref, y], devices[ref] == "SN74HCS00D")
            )
    for row in itertools.product([False, True], repeat=8):
        d = dict(zip("ARM SAFE PWM SELECT INDEX PROOF AZ_OK SH_OK".split(), row))
        for _ in range(len(gates)):
            for a, b, y, inv in gates:
                if a in d and b in d:
                    d[y] = (d[a] and d[b]) != inv
        arm, safe, pwm, sel, index, proof, az, sh = row
        assert d["COIL_EN"] == (sel and index)
        assert d["AZ_PWM"] == (arm and safe and pwm and not sel and not proof and az)
        assert d["SH_PWM"] == (arm and safe and pwm and sel and index and proof and sh)
        assert not (d["AZ_PWM"] and d["SH_PWM"])
    print("KiCad netlist: pin map and all 256 static interlock states passed")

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
