"""Verify hardwired interlocks in the exported netlist and derive the assembly list."""

import csv

from factory.copper import GUARD_REVISION
from factory.service import REVISION
from factory.spec import expected_mask, vectors
from hardware.logic import GateNetwork, bom, node_map, schematic, unpopulated
from hardware.spice.window import BLEED, NETWORK


def check(path, output):
    root = schematic(path.read_bytes(), REVISION)
    omitted = unpopulated(root)
    assert omitted == {"J10", "R34", "R35", "C16"}, omitted
    print("KiCad base assembly, DNP:", sorted(omitted))
    nets = root.findall("./nets/net")
    # Each short signal name has to be unambiguous across the hierarchy.
    assert len({n.get("name").split("/")[-1] for n in nets}) == len(nets)
    nodes = node_map(root)
    pinout = {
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
        "Q1": "GND V5 J1_LOST",
        "R38": "GND V5",
        "R39": "J1_LOST V33",
        "C14": "GND VSYS",
        "R27": "AZ_I AZ_CS",
        "R28": "SH_I SH_CS",
        "R36": "AZ_I GND",
        "R37": "SH_I GND",
        "R29": "V33 SENSE",
        "R30": "GND SENSE",
        "R31": "PROBE SENSE",
        "C10": "PROBE GND",
    }
    values = {
        "D1": "1N4007",
        "Q1": "2N7000",
        "R38": "1k",
        "R39": "1k",
        "R1": "220R",
        "R2": "1k",
        "R3": "68k",
        "R4": "1k",
        "R5": "68k",
        "R27": "1k",
        "R28": "1k",
        "R29": "10k 1%",
        "R30": "3k9 1%",
        "R31": "4k7",
        "R32": "1k",
        "R33": "10k",
        "R36": "10k",
        "R37": "10k",
        "C1": "1n",
        "C2": "1n",
    }
    # The logic truth table drives ideal levels. Check reset, open contacts
    # and the unpowered bridge defaults independently of that model.
    for i, net in enumerate(("INDEX", "OPEN", "CLOSED", "DRY", "MAINS", "SAFE", "PROOF")):
        series, pull = f"R{6 + 2 * i}", f"R{7 + 2 * i}"
        contact = ("IDX", "OP", "CL", "DRY", "AC", "SAFE", "FB")[i]
        pinout[series] = f"{contact}_IN {net}"
        pinout[pull] = pinout[f"C{i + 3}"] = f"{net} GND"
        values[series], values[pull] = "1k", "10k"
    for i, net in enumerate(("PWM", "DIR", "SELECT", "ARM", "COIL_EN", "AZ_OK", "SH_OK"), 20):
        pinout[f"R{i}"] = net + (" GND" if i < 25 else " V33")
        values[f"R{i}"] = "10k"
    for i in range(11, 14):
        pinout[f"C{i}"] = "GND V33"
    values.update({f"C{i}": "100n" for i in range(3, 16)})
    for ref, ordered in pinout.items():
        assert [nodes[ref, i + 1] for i in range(len(ordered.split()))] == ordered.split(), ref
    for ref, value in values.items():
        assert root.findtext(f'./components/comp[@ref="{ref}"]/value') == value, ref
    gpio = {
        int(n.get("pinfunction").split("_")[0][2:]): nodes["U1", int(n.get("pin"))]
        for n in root.findall('./nets/net/node[@ref="U1"]')
        if n.get("pinfunction", "").startswith("GP")
    }
    for start, ordered in [
        (0, "ENC_A ENC_B INDEX OPEN CLOSED DRY MAINS SAFE AZ_OK SH_OK PROOF KEY MAG"),
        (15, "J1_LOST PWM DIR SELECT ARM"),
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

    write_bom(root, output)


def write_bom(root, output):
    with output.open("w", newline="") as file:
        parts = list(bom(root))
        table = csv.DictWriter(file, fieldnames=list(parts[0]))
        table.writeheader()
        table.writerows(parts)


def check_guard(path, output):
    """Verify the topology, including unnamed internal nets and distinct returns."""
    root = schematic(path.read_bytes(), GUARD_REVISION)
    nodes = node_map(root)
    parts = {row["Reference"]: row["Value"] for row in bom(root)}
    assert not unpopulated(root)
    assert parts == {
        "J1": "CTRL",
        "J2": "PLATES",
        "J3": "J8",
        "Q1": "AO3401A",
        "Q2": "AO3400A",
        "C1": "100n",
        "C2": "100n",
        "C3": "100n",
        "U1": "AQW212EH",
        "U2": "AQW212EH",
        "U3": "TLV9022D",
        "U4": "STM811SW16F",
        "U5": "TLV9022D",
        "R1": "1k",
        "R2": "220k",
        "R7": "15R",
        "R8": "15R",
        "R9": "1k",
        "R10": "1k",
        "R11": "100k",
        **{f"R{i}": f"{value} 0.1%" for i, value in enumerate(NETWORK, 12)},
        **{f"R{i}": value for i, value in enumerate(BLEED, 23)},
        **{f"R{i}": "270R" for i in range(3, 7)},
        **{f"H{i}": "M3" for i in range(1, 5)},
    }
    pinout = {
        "J1": "V33 GND COIL_EN K1_NC",
        "J2": "PLATE_A PLATE_B",
        "J3": "SENSE RETURN",
        "Q1": "gate V33 CMD_ON",
        "Q2": "READY GND LED_RET",
        "C1": "V33 GND",
        "C2": "V33 GND",
        "C3": "V33 GND",
        "R1": "COIL_EN gate",
        "R2": "V33 gate",
        "R3": "CMD_ON led1a",
        "R4": "CMD_ON led1b",
        "R5": "K1_NC led2a",
        "R6": "K1_NC led2b",
        "U1": "led1a LED_RET led1b LED_RET LINK_B limit_b LINK_A limit_a",
        "U2": "led2a LED_RET led2b LED_RET RETURN LINK_B SENSE LINK_A",
        "U3": "QUIET_N MON_A WIN_HI GND MON_A WIN_LO QUIET_N V33",
        "U4": "GND READY QUIET_N V33",
        "U5": "QUIET_N MON_B REF_HI GND MON_B REF_LO QUIET_N V33",
        "R7": "limit_a PLATE_A",
        "R8": "limit_b PLATE_B",
        "R9": "CMD_ON GND",
        "R10": "CMD_ON QUIET_N",
        "R11": "READY GND",
        "R12": "PLATE_A MON_A",
        "R13": "V33 MON_A",
        "R14": "MON_A GND",
        "R15": "PLATE_B MON_B",
        "R16": "V33 WIN_HI",
        "R17": "WIN_HI MON_B",
        "R18": "MON_B WIN_LO",
        "R19": "WIN_LO GND",
        "R20": "V33 REF_HI",
        "R21": "REF_HI REF_LO",
        "R22": "REF_LO GND",
        "R23": "PLATE_A MID_A",
        "R24": "MID_A GND",
        "R25": "PLATE_B MID_B",
        "R26": "MID_B GND",
    }
    signals = {}
    for ref, pins in pinout.items():
        for i, name in enumerate(pins.split(), 1):
            net = nodes.pop((ref, i))
            assert signals.setdefault(name, net) == net, (ref, i, name)
            if name.isupper():
                assert net == name, (ref, i, name)
    assert not nodes and len(set(signals.values())) == len(signals)
    print("Guard C: both voltage windows, delay and both paths, all component pins checked")
    write_bom(root, output)
