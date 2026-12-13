"""Check F0's KiCad connectivity and steady states. No timing or relay model."""

import sys
from itertools import product
from pathlib import Path

from hardware.logic import node_map, schematic


def gate_model(root):
    nodes = node_map(root)
    parts = {c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")}
    gates = []
    for ref in ("U11", "U12", "U13", "U14", "U15"):
        if (nodes[ref, 7], nodes[ref, 14]) != ("GND", "V33") or parts[ref] not in {
            "SN74HCS08D",
            "SN74HCS00D",
        }:
            raise ValueError(ref)
        for a, b, y in [(1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11)]:
            gates.append((nodes[ref, a], nodes[ref, b], nodes[ref, y], parts[ref] == "SN74HCS00D"))

    def settle(inputs, latched):
        state = dict(inputs, AZ_Q=latched[0], SH_Q=latched[1])
        for a, b, y, inv in gates:
            state[y] = (state[a] & state[b]) ^ inv
        return state

    return settle


def check(path):
    root = schematic(path.read_bytes(), "F0")
    nets = root.findall("./nets/net")
    if len({n.get("name").rsplit("/", 1)[-1] for n in nets}) != len(nets):
        raise ValueError("Ambiguous hierarchical net")
    nodes = node_map(root)
    parts = {c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")}

    def expect(ref, names, value=None):
        pins = {n: net for (r, n), net in nodes.items() if r == ref}
        expected = names.split()
        if value and parts[ref] != value:
            raise ValueError(f"{ref}: expected {value}")
        if len(pins) != len(expected) or any(
            (not pins[i].startswith("unconnected-") if n == "-" else pins[i] != n)
            for i, n in enumerate(expected, 1)
        ):
            raise ValueError(f"{ref}: unexpected connections {pins}")

    expect("J1", "IN_DC GND")
    expect("F1", "IN_DC CTRL")
    expect("PS1", "CTRL GND V33 PGOOD")
    expect("J2", "CTRL STOP_RET")
    expect("SW1", "V33 RESET_NO")
    expect("A1", "STOP_RET PGOOD KEY WDI ARM RESET_NO GND V33 Q0_DRV SAFE Q0_AUX DRIVES_OK")
    expect("Q0", "IN_DC Q0_DRV STOP_RET GND BUS Q0_AUX")
    expect("Q1", "Q1_A SH_B COIL_EN STOP_RET GND V33 PLATE_A PLATE_B PROOF MIRROR")
    expect("A2", "V33 GND INDEX KEY ENC_A ENC_B DRY MAINS")
    expect(
        "A3",
        "V33 GND ENC_A ENC_B INDEX KEY SAFE PROOF DRY MAINS AZ_I SH_I PROBE AZ_OK SH_OK "
        "PWM DIR SELECT ARM WDI LAN_IF USB_IF UART_TX UART_RX",
    )
    expect("J4", "LAN_IF")
    expect("J5", "USB_IF")
    # Evercom drawing, looking into J6, latch below. Pins 3 and 4 are crossed
    # by the short Meade #505 clone lead. There is no supply on this connector.
    expect("J6", "GND - AS_TX AS_RX", "5301-4P4C")
    expect(
        "U31",
        "P1A PUMP_P P1B P2A P2B PUMP_N - GND - GND UART_TX UART_RX AS_RX AS_TX GND V33",
        "MAX3232ID",
    )
    for n, pair in enumerate(["P1A P1B", "P2A P2B", "PUMP_P GND", "PUMP_N GND", "V33 GND"], 31):
        expect(f"C{n}", pair, "100n / 16V")
    jack = root.find("./components/comp[@ref='J6']")
    if jack.findtext("footprint") != "Connector_RJ:RJ9_Evercom_5301-440xxx_Horizontal":
        raise ValueError("J6: verify 4P4C numbering before changing the footprint")
    for net, endpoints in [
        ("AS_TX", {("U31", 14), ("J6", 3)}),
        ("AS_RX", {("U31", 13), ("J6", 4)}),
        ("UART_TX", {("A3", 23), ("U31", 11)}),
        ("UART_RX", {("A3", 24), ("U31", 12)}),
    ]:
        if {pin for pin, name in nodes.items() if name == net} != endpoints:
            raise ValueError(f"{net}: unexpected AudioStar path")
    expect("A4", "PLATE_A PLATE_B COIL_EN MIRROR V33 GND PROBE")
    expect("J7", "ROT_A AZ_B")
    expect("J8", "PLATE_A PLATE_B")
    for i, (a, out) in enumerate([("AZ", "ROT_A"), ("SH", "Q1_A")]):
        expect(f"G{i + 1}", f"{a}_VIN GND {a}_PWM DIR_Q {a}_SET {a}_A {a}_B {a}_OK {a}_3V {a}_VM")
        expect(f"F{i + 2}", f"BUS {a}_VIN")
        expect(f"C{i + 1}", f"{a}_VM GND")
        expect(f"R{i + 1}", f"{a}_SET GND")
        expect(f"R{30 + i}", f"{a}_A {out}", "1m • Kelvin")
        expect(f"U{21 + 2 * i}", f"{out} GND GND - {a}_RAW V33 V33 {a}_A", "INA240A1D")
        expect(f"U{22 + 2 * i}", f"{a}_OK {a}_RAW {a}_HI GND {a}_RAW {a}_LO {a}_OK V33", "TLV9022D")
        expect(f"R{40 + 10 * i}", f"V33 {a}_HI", "10k 0.1%")
        expect(f"R{41 + 10 * i}", f"{a}_HI {a}_LO")
        expect(f"R{42 + 10 * i}", f"{a}_LO GND", "10k 0.1%")
        expect(f"R{43 + 10 * i}", f"{a}_3V {a}_OK", "4k7")
        expect(f"R{44 + 10 * i}", f"{a}_OK GND", "47k")
        expect(f"R{45 + 10 * i}", f"{a}_RAW {a}_I", "1k")
        expect(f"C{21 + 3 * i}", f"{a}_I GND", "100n")

    for i, net in enumerate(
        "PWM DIR SELECT ARM AZ_PWM SH_PWM COIL_EN INDEX KEY PROOF MIRROR SAFE".split(), 10
    ):
        expect(f"R{i}", net + " GND", "10k")
    expect(
        "U16",
        "AZ_CLEAR NOT_PWM ARM V33 AZ_Q - GND - SH_Q V33 ARM NOT_PWM SH_CLEAR V33",
        "SN74HCS74D",
    )
    expect("U17", "V33 DIR ARM V33 DIR_Q - GND - - V33 GND GND GND V33", "SN74HCS74D")
    settle = gate_model(root)

    names = "SAFE KEY INDEX PROOF MIRROR AZ_OK SH_OK SELECT ARM PWM".split()
    checks = 0
    for bits in product((0, 1), repeat=len(names)):
        inp = dict(zip(names, bits, strict=True))
        safe, key, home, proof, mirror, az, sh, select, arm, pwm = bits
        common = safe and key and az and sh
        allow = (
            common and not select and mirror and not proof,
            common and select and home and proof and not mirror,
        )
        for q in product((0, 1), repeat=2):
            x = settle(inp, q)
            if (x["AZ_CLEAR"], x["SH_CLEAR"]) != allow or x[
                "COIL_EN"
            ] != safe * key * home * select:
                raise ValueError((inp, q, "permit"))
            if (x["AZ_PWM"], x["SH_PWM"]) != (
                allow[0] * arm * pwm * q[0],
                allow[1] * arm * pwm * q[1],
            ):
                raise ValueError((inp, q, "drive"))
            if x["NOT_PWM"] != 1 - pwm or x["DRIVES_OK"] != az * sh:
                raise ValueError((inp, q, "feedback"))
            checks += 1
    # An asynchronous clear persists after its input recovers, until the next ARM edge.
    sequences = 0
    for mode in (0, 1):
        good = dict.fromkeys(names, 1)
        good.update(PROOF=mode, MIRROR=1 - mode, SELECT=mode, PWM=0)
        for pin in ["SAFE", "KEY", "AZ_OK", "SH_OK", "SELECT", "PROOF", "MIRROR"] + (
            ["INDEX"] if mode else []
        ):
            q = (0, 0)
            sequences += 1
            previous_arm = 0
            for arm, pulse, mutate, run in [
                (1, 0, False, 0),
                (1, 1, False, 1),
                (1, 1, True, 0),
                (1, 1, False, 0),
                (0, 1, False, 0),
                (1, 1, False, 0),  # ARM during PWM must fail
                (0, 0, False, 0),
                (1, 0, False, 0),
                (1, 1, False, 1),
            ]:
                edge = arm and not previous_arm
                previous_arm = arm
                inp = dict(good, ARM=arm, PWM=pulse)
                if mutate:
                    inp[pin] ^= 1
                s = settle(inp, q)
                q = tuple(
                    s[name] & (s["NOT_PWM"] if edge else q[i])
                    for i, name in enumerate(("AZ_CLEAR", "SH_CLEAR"))
                )
                s = settle(inp, q)
                if (s["AZ_PWM"], s["SH_PWM"]) != (run * (1 - mode), run * mode):
                    raise ValueError((mode, pin, q))
    print(
        f"F0 topology OK. {checks} settled combinations and {sequences} trip/rearm sequences passed."
    )


if __name__ == "__main__":
    check(Path(sys.argv[1]))
