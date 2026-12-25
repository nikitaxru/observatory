"""Check DDW protection and command input faults, plus DC bus energy bounds."""

import argparse
import csv
import re
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations, product
from math import sqrt
from pathlib import Path

from check import HAND_FILTERS, PLATE_PARTS, check_links, netlist
from plates import DIODE, EXTERNAL_PEAK, MOD1
from watchdog import run_suite as verify_watchdog

TEMPERATURES = (-15, 55)
INPUTS = (11, 14.5, 16)
PLATE_STRESS = (*INPUTS, -EXTERNAL_PEAK, EXTERNAL_PEAK)
BLOCKS = {"plates": PLATE_PARTS}
MODELS = (
    DIODE
    + """
.model BAT46W D(Is=20n N=1.08 Rs=2 Eg=0.69 Xti=2)
.model SWSTOP SW(Ron=0.02 Roff=1e11 Vt=0.5 Vh=0.05)
.model SWDRIVE SW(Ron=40 Roff=1e11 Vt=0.5 Vh=0.05)
.model SWVALID SW(Ron=50 Roff=1e11 Vt=0 Vh=.42)
"""
)
# plate_bands in firmware/f1/settings.py, volts
CLOSED = (0.275, 0.400)
PIN_CLAMP = ".model CLAMP D(Is=1n N=1.4 Rs=3)"


def spice_parts(xml):
    nodes, items = netlist(xml)
    check_links(nodes)
    pins = {}
    refs = set(PLATE_PARTS)
    for (ref, pin), name in nodes.items():
        if ref in refs:
            plain = name.lower()
            pins.setdefault(ref, []).append((int(pin), "0" if plain == "gnd" else plain))
    return {ref: (items[ref][0], [n for _, n in sorted(pins[ref])]) for ref in refs}


def render(parts, refs, fault):
    lines = []
    for ref in refs:
        value, nodes = parts[ref]
        a, b, *extra = nodes
        if fault and ref == fault[0]:
            if fault[1] is not None:
                x, y = fault[1]
                lines.append(f"Rshort_{ref} {nodes[x - 1]} {nodes[y - 1]} 0.01")
            continue
        if ref in {"D30", "D82"}:
            (c,) = extra
            lines += [f"{ref}a {a} {c} BAT54", f"{ref}b {c} {b} BAT54"]
        elif ref.startswith("D"):
            lines.append(f"{ref} {b} {a} BAT46W")
        else:
            quantity = re.match(r"([.0-9]+)\s*([knµM]?)", value)
            number, prefix = quantity.groups()
            suffix = {"": "", "k": "k", "M": "meg", "n": "n", "µ": "u"}[prefix]
            lines.append(f"{ref} {a} {b} {number}{suffix}")
    return "\n".join(lines)


def measure(key, node, t):
    return f"meas tran {key} find v({node}) at={t}"


def plates_circuit(vin, parts):
    # Duplicate the same fault on independent copies for the three contact states.
    # Each copy experiences sleep followed by both active output polarities.
    body = (
        MOD1.read_text()
        + f"""
.subckt plateboard pl_a pl_b pl_adc v33 probestim
V33src v33_src 0 3.3
R33src v33_src v33 1
Rpladc pl_adc 0 100meg
Rplaprobe pl_a 0 1g
Rplbprobe pl_b 0 1g
Bprobe ph 0 V=V(probestim)*V(v33)
Rgpio ph pl_probe 30
{parts}
.ends
Vdrive_a drive_a 0 PWL(0 0 .199 0 .2 {vin} .299 {vin} .3 0)
Vdrive_b drive_b 0 PWL(0 0 .299 0 .3 {vin})
Vprobe probestim 0 PWL(0 0 .089 0 .090 1 .189 1 .190 0)
Vgate active 0 PWL(0 0 .199 0 .19901 1)
"""
    )
    tests = []
    for state, dsr in (("outside", None), ("home_open", "1T"), ("home_closed", "220")):
        a, b, adc, v33 = (f"{state}_{key}" for key in ("a", "b", "adc", "v33"))
        body += f"X{state} {a} {b} {adc} {v33} probestim plateboard\n"
        for side, output in (("a", a), ("b", b)):
            body += f"S{state}{side} drive_{side} {output} active 0 SWSTOP\n"
        if dsr is not None:
            body += f"Xmod_{state} {a} {b} relay dsr={dsr}\n"
        tests.extend(
            measure(f"{state}_{key}", node, t)
            for key, node, t in (
                ("off", adc, 0.08),
                ("on", adc, 0.18),
                ("drive_a", adc, 0.28),
                ("drive_b", adc, 0.38),
                ("rail_a", v33, 0.28),
                ("rail_b", v33, 0.38),
            )
        )
    return body, "tran .2m .39 0 .2m", tests


def simulate(parts, block, fault, supply, temp, folder):
    body, analysis, measures = plates_circuit(supply, render(parts, BLOCKS[block], fault))
    circuit = body
    spice = folder / "case.cir"
    spice.write_text(
        f"F1 {block} {fault} {supply} V {temp} C\n.temp {temp}\n{MODELS}\n{circuit}\n.control\n"
        + analysis
        + "\n"
        + "\n".join(measures)
        + "\nquit\n.endc\n.end\n",
        encoding="utf-8",
    )
    args = ["ngspice", "-b", spice.name]
    result = subprocess.run(args, cwd=folder, capture_output=True, text=True, timeout=15)
    if "Timestep too small" in result.stderr:
        spice.write_text(spice.read_text().replace(".control", ".options method=gear\n.control"))
        result = subprocess.run(args, cwd=folder, capture_output=True, text=True, timeout=15)
    readings = {
        name: float(value)
        for name, value in re.findall(r"^([a-z0-9_]+)\s*=\s*([-+.\deE]+)", result.stdout, re.M)
    }
    if result.returncode or any(line.split()[2] not in readings for line in measures):
        raise RuntimeError(
            f"{block} {fault} {supply} V {temp} °C: {result.stderr}\n{result.stdout[-1600:]}"
        )
    return readings


BTS_INPUT_PULLS = (("R23", 1), ("R22", 1), ("R123", 1), ("R122", 1), ("R24", 2), ("R124", 2))


def ohms(items, ref):
    value = re.match(r"([.\d]+)\s*(k)?", items[ref][0])
    return float(value[1]) * (1000 if value[2] else 1)


def hand_input_faults(xml):
    """Static shorts and bounded residual pulses at the connector, not an IEC ESD test."""
    nodes, items = netlist(xml)
    ingress = tuple(row[0] for row in HAND_FILTERS)
    bridge_nodes = {nodes[(f"U{x}", p)] for x, p in product((10, 12, 20, 22), ("2", "3"))}
    for i, (raw, sense, series, pull, clamp, cap) in enumerate(HAND_FILTERS):
        raw_members = {node for node, net in nodes.items() if net == raw}
        expected_raw = {(series, "1"), (pull, "2")}
        j7 = ("4", "5", "6", "1", "3")
        if i < 5:
            expected_raw.add(("J7", j7[i]))
        if i in (4, 5):
            expected_raw.add(("J9", "1" if i == 4 else "2"))
        if i == 4:
            expected_raw.add(("R319", "2"))
        sense_members = {node for node, net in nodes.items() if net == sense}
        if (
            raw_members != expected_raw
            or sense_members
            != {
                (series, "2"),
                (clamp, "3"),
                (cap, "1"),
                ("U34", str(21 + i)),
            }
            or {raw, sense} & bridge_nodes
        ):
            raise ValueError(
                f"unexpected direct path from {raw} toward a driver: {raw_members}, {sense_members}"
            )
    # With watchdog outputs high-Z the pulldowns decide the voltage. Use the
    # BTS §4.4.5 input data as a signed 125 µA source at each input.
    max_bts = max(125e-6 * count * 1.01 * ohms(items, r) for r, count in BTS_INPUT_PULLS)
    if max_bts >= 1.0:
        raise ValueError(f"bridge could be enabled without the controller: {max_bts:.3f} V")

    values = (None, 0, 12, 16, -30, 30)
    uniform = [(v,) * len(ingress) for v in values]
    mixed = [
        tuple(v if i == j else None for i in range(len(ingress)))
        for j, v in product(range(len(ingress)), values[1:])
    ]
    decks = list(product((-40, 25, 85), (0, 3.135, 3.465), (0.99, 1.01)))
    stats = []
    with tempfile.TemporaryDirectory(prefix="f1-hand-faults-") as tmp:
        path = Path(tmp) / "inputs.cir"
        for temp, supply, tol in decks:
            body = ["DDW Rev 7 isolated command inputs", DIODE, f".temp {temp}"]
            vectors = []
            for case, states in enumerate(uniform + mixed):
                rail = f"rail_{case}"
                body.append(f"Rrail{case} {rail} 0 {ohms(items, 'R63') * 1.05}")
                if supply:
                    body.append(f"Vpower{case} {rail} 0 {supply}")
                for i, state in enumerate(states):
                    _, _, series, pull, clamp, cap = HAND_FILTERS[i]
                    token = f"{case}_{i}"
                    pad, lead = f"pad_{token}", f"lead_{token}"
                    if state is not None:
                        body.append(f"Vkey{token} {lead} 0 {state}")
                    else:
                        body.append(f"Ropen{token} {lead} 0 1e12")
                    body.extend(
                        (
                            f"Rs{token} {lead} {pad} {ohms(items, series) * tol}",
                            f"Rp{token} {rail} {lead} {ohms(items, pull) * (2 - tol)}",
                            f"Dhi{token} {pad} {rail} BAT54",
                            f"Dlo{token} 0 {pad} BAT54",
                            f"Cf{token} {pad} 0 {int(items[cap][0].split()[0])}n",
                        )
                    )
                    vectors.append(f"v({pad})")
                vectors.append(f"v({rail})")
            commands = ["print " + " ".join(vectors[i : i + 8]) for i in range(0, len(vectors), 8)]
            body.extend((".control", "op", *commands, "quit", ".endc", ".end"))
            path.write_text("\n".join(body), encoding="utf-8")
            result = subprocess.run(
                ["ngspice", "-b", path], capture_output=True, text=True, check=True, timeout=12
            )
            readings = {
                n: float(v)
                for n, v in re.findall(
                    r"^(v\([a-z0-9_]+\))\s*=\s*([-+.\deE]+)", result.stdout, re.M
                )
            }
            for case, states in enumerate(uniform + mixed):
                repl = readings[f"v(rail_{case})"]
                for i, state in enumerate(states):
                    pad = readings[f"v(pad_{case}_{i})"]
                    # ±30 V is a short residual pulse; only a lasting miswire can feed the rail.
                    lasting = all(v is None or abs(v) <= 16 for v in states)
                    if not -0.6 < pad < repl + 0.6 or (lasting and not supply and repl >= 1):
                        raise ValueError(
                            f"J7/J9 clamp: {temp=}, {supply=}, {tol=}, {state=}, {pad=}, {repl=}"
                        )
                    if supply and (
                        (state == 0 and pad > 0.2 * supply)
                        or (state is None and pad < 0.8 * supply)
                    ):
                        raise ValueError(f"J7/J9 logic: {temp=}, {supply=}, {state=}, {pad=}")
                    stats.append((pad, pad - repl, repl if lasting and not supply else 0))
    print(
        f"J7/J9: {len(decks) * (len(uniform) + len(mixed))} fault combinations, {len(stats)} pin readings"
    )
    print(
        f"MCP input >= {min(v[0] for v in stats):.3f} V and <= VDD + {max(v[1] for v in stats):.3f} V, "
        f"V33 off <= {max(v[2] for v in stats):.3f} V, BTS inputs held below {max_bts:.3f} V"
    )
    # Mixed pin states share only the rail. With V33 off, all inputs high
    # bound rail injection. For any mix, bound one clamp by the series
    # resistor current at the extreme voltage, even if all of it entered the MCP.
    rail_max, pin_guard, transient = 3.465, 0.6, 30
    input_bound = max(
        (transient + rail_max + pin_guard) / (0.99 * ohms(items, series))
        for _, _, series, *_ in HAND_FILTERS
    )
    if input_bound >= 0.020:
        raise ValueError(f"MCP clamp current bound exceeds 20 mA: {input_bound:.4f} A")
    print(f"MCP conservative clamp current bound: {input_bound * 1000:.3f} mA per pin")


def fault_indicator(xml):
    """Compute threshold/hysteresis corners for the shared dual comparator."""
    _, items = netlist(xml)
    for axis in (56, 57):
        r_sh, r_top, r_bottom, r_out = (ohms(items, f"R{axis}{i}") for i in range(1, 5))
        edges = []
        peaks = []
        for rs, rt, rb, tol, bias, offset in product(
            (0.99, 1.01), (0.99, 1.01), (0.99, 1.01), (0.99, 1.01), (-15e-9, 15e-9), (-0.1, 0.1)
        ):
            a, b, c = r_sh * rs, r_top * rt, r_bottom * rb
            values = []
            for threshold in (1.194 * tol, 1.134 * tol):
                divider = threshold / c + bias
                values.append(((threshold + divider * b - offset) / a + divider) * 1000)
            edges.append(values)
            peaks.append((0.014 * a + offset - bias * (a + b)) * c / (a + b + c))
        on, off = zip(*edges, strict=True)
        if not (3.2 < min(on) < max(on) < 4 and max(peaks) < 5.5 and 3.465 / r_out < 0.001):
            raise ValueError(f"IS comparator headroom: {axis}, {min(on):.3f}–{max(on):.3f} mA")
        print(
            f"IS {('ROT' if axis == 56 else 'SHUT')}: {len(edges)} corners, "
            f"rise {min(on):.3f}–{max(on):.3f} mA, release {min(off):.3f}–{max(off):.3f} mA, "
            f"input <= {max(peaks):.3f} V at 14 mA"
        )


def hand_pilot(xml, *, r319_installed=True):
    nodes, items = netlist(xml)
    loads = (330, 1500, None) if r319_installed else (None,)
    cases = list(product(INPUTS, (0, 3.135, 3.465), loads, (False, True)))
    deck = ["DDW B5 and pilot", DIODE]
    vectors = []
    for index, (vin, v33, led_resistance, pressed) in enumerate(cases):
        pin = f"uni_{index}"
        rail = f"rail_{index}"
        feed = f"feed_{index}"
        key = f"key_{index}"
        for ref in ("R319", "R309", "R310", "R63"):
            if ref == "R319" and not r319_installed:
                continue
            mapped = {"VIN_LOG": feed, "V33": rail, "HC_B5": key, "UNI_N": pin, "GND": "0"}
            terminals = [mapped[nodes[ref, str(position)]] for position in (1, 2)]
            value = re.match(r"([.\d]+)\s*(k)?", items[ref][0])
            resistance = float(value[1]) * (1000 if value[2] else 1)
            deck.append(f"{ref}_{index} {' '.join(terminals)} {resistance}")
        deck.append(f"Vfeed{index} {feed} 0 {vin}")
        if v33:
            deck.append(f"Vlogic{index} {rail} 0 {v33}")
        deck.extend((f"Dlo{index} 0 {pin} BAT54", f"Dhi{index} {pin} {rail} BAT54"))
        if led_resistance:
            drop = 1.4 if led_resistance == 330 else 2.5
            deck.append(f"Bled{index} {key} 0 I=max(0,v({key})-{drop})/{led_resistance}")
        if pressed:
            deck.append(f"Rkey{index} {key} 0 5")
        vectors.extend((f"v({pin})", f"v({rail})"))
    deck.extend((".control", "op", "print " + " ".join(vectors), "quit", ".endc", ".end"))
    with tempfile.TemporaryDirectory(prefix="f1-pilot-") as tmp:
        path = Path(tmp) / "pilot.cir"
        path.write_text("\n".join(deck) + "\n", encoding="utf-8")
        result = subprocess.run(
            ["ngspice", "-b", path], capture_output=True, text=True, timeout=8, check=True
        )
    readings = {
        name: float(value)
        for name, value in re.findall(r"^(v\([a-z0-9_]+\))\s*=\s*([-+.\deE]+)", result.stdout, re.M)
    }
    low, high, off = [], [], []
    for index, corner in enumerate(cases):
        _, v33, _, pressed = corner
        pin = readings[f"v(uni_{index})"]
        rail = readings[f"v(rail_{index})"]
        if not v33 and rail <= 0.165:
            off.append(rail)
        elif v33 and pressed and pin <= 0.2 * v33:
            low.append(pin)
        elif v33 and not pressed and 0.8 * v33 <= pin <= v33 + 0.30:
            high.append(pin)
        else:
            raise ValueError(f"B5/pilot {corner}: UNI {pin:.3f} V, V33 {rail:.3f} V")
    title = "B5/pilot" if r319_installed else "B5 dry contact, R319 DNP"
    print(
        f"{title}: {len(cases)} scenarios, pressed <= {max(low):.3f} V, "
        f"released {min(high):.3f}..{max(high):.3f} V, V33 off <= {max(off):.3f} V"
    )


def plate_result(readings):
    states = ("outside", "home_open", "home_closed")
    drives = [
        (readings[f"{s}_drive_{side}"], readings[f"{s}_rail_{side}"])
        for s, side in product(states, ("a", "b"))
    ]
    deltas = [readings[f"{s}_on"] - readings[f"{s}_off"] for s in states]
    clamps = all(2.7 <= rail <= 3.6 and -0.30 <= adc <= rail + 0.30 for adc, rail in drives)
    separated = min(deltas[0] - deltas[1], deltas[1] - deltas[2]) > 0.10
    return clamps, separated


def false_closed(readings):
    """An open shutter that reads closed would let the firmware leave it open."""
    return any(
        CLOSED[0] <= readings[f"{state}_on"] - readings[f"{state}_off"] <= CLOSED[1]
        for state in ("outside", "home_open")
    )


def examine(xml, selected=None):
    parts = spice_parts(xml)
    cases = (
        (block, supply, temp)
        for block in BLOCKS
        if selected is None or selected == block
        for supply, temp in product(PLATE_STRESS, TEMPERATURES)
    )

    def corner(case):
        block, supply, temp = case
        faults = [
            (ref, pair)
            for ref in BLOCKS[block]
            for pair in [None, *combinations(range(1, len(parts[ref][1]) + 1), 2)]
        ]
        rows = []
        with tempfile.TemporaryDirectory(prefix="f1-faults-") as tmp:
            for fault in [None, *faults]:
                got = simulate(parts, block, fault, supply, temp, Path(tmp))
                key, pins = fault or ("nominal", None)
                mode = (
                    "normal"
                    if fault is None
                    else ("open" if pins is None else f"short {pins[0]}-{pins[1]}")
                )
                clamps, separated = plate_result(got)
                verdict = "normal" if clamps and separated else "inspection"
                if false_closed(got):
                    verdict = "unsafe"
                if fault is None and verdict != "normal":
                    raise ValueError(f"plate nominal failed: {supply} V {temp} °C {got}")
                details = f"clamp={clamps}; separation={separated}"
                if fault is not None:
                    rows.append((block, key, mode, supply, temp, verdict, details))
        return rows

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [row for result in pool.map(corner, cases) for row in result]


def report(rows):
    for block in BLOCKS:
        counts = Counter(row[5] for row in rows if row[0] == block)
        if counts:
            print(f"{block}: {sum(counts.values())} fault scenarios {dict(counts)}")
    affected = sorted(
        {
            (r[0], r[1], r[2], r[6] if r[5] == "inspection" else "see CSV")
            for r in rows
            if r[5] in {"unsafe", "inspection"}
        }
    )
    for block, ref, mode, details in affected:
        print(f"{block}: {ref} {mode}, {details}")
    for block, ref, mode, supply, temp, verdict, details in rows:
        if verdict == "unsafe":
            print(f"UNSAFE {block} {ref} {mode}, {supply} V, {temp} °C, {details}")


def regen_bounds(xml):
    """Bound rail rise if the available capacitance alone absorbs returned energy."""
    _, items = netlist(xml)
    ce2_uF = float(items["CE2"][0].split()[0])
    bridge_uF = sum(float(items[ref][0].split()[0]) for ref in ("CE520", "CE530"))
    bridge_uF += 1e-3 * sum(
        float(items[ref][0].split()[0]) for ref in ("C601", "C602", "C701", "C702")
    )
    cap_local = 0.8e-6 * bridge_uF
    cap_total = 0.8e-6 * (ce2_uF + bridge_uF)
    capacitances = (cap_local, cap_total)
    v0 = 12.2  # Upper steady-state acceptance target with a 12.0 V setting.
    ovp = 13.8  # Lowest specified trip value for the LRS-350-12 example.
    energies = [0.5 * c * (ovp**2 - v0**2) for c in capacitances]
    charges = [c * (ovp - v0) for c in capacitances]
    print(
        f"Regen at {v0:.1f} V, local / combined C minimum: "
        f"{cap_local * 1e6:.0f} / {cap_total * 1e6:.0f} µF. "
        f"To {ovp:.1f} V: {energies[0] * 1e3:.1f} / {energies[1] * 1e3:.1f} mJ "
        f"or {charges[0] * 1e3:.2f} / {charges[1] * 1e3:.2f} mC."
    )

    # Illustrations, not measured motor parameters. All currents in each axis
    # are measured in its motor lead. Same-sign ROT split can be unequal.
    winding_l = 0.5e-3
    examples = (
        ("ROT", 2, (8, 8), 2),
        ("SHUT", 1, (7,), 1),
    )
    for axis, coast_current, winding_currents, return_current in examples:
        coast_j = 0.5 * winding_l * coast_current**2
        abrupt_j = 0.5 * winding_l * sum(i**2 for i in winding_currents)
        abrupt = [sqrt(v0**2 + 2 * abrupt_j / c) for c in capacitances]
        regen = [v0 + return_current * 0.005 / c for c in capacitances]
        coast = [sqrt(v0**2 + 2 * coast_j / c) for c in capacitances]
        print(
            f"{axis} (illustrative): EN=0 after unloaded decay {coast[0]:.2f} / {coast[1]:.2f} V, "
            f"EN=0 under load {abrupt[0]:.2f} / {abrupt[1]:.2f} V, "
            f"quick PWM step at {return_current} A returned for 5 ms {regen[0]:.2f} / {regen[1]:.2f} V, "
            f"both low sides on: steady ideal VM {v0:.2f} V."
        )
        if coast[0] >= 13.3:
            raise ValueError(f"{axis} coast example exceeds the proposed normal-stop margin")
    imbalance_j = 0.5 * winding_l * 16**2
    print(
        "ROT EN=0 asymmetric bound (16 A in one winding in the same example): "
        + " / ".join(f"{sqrt(v0**2 + 2 * imbalance_j / c):.2f} V" for c in capacitances)
    )


def acs_adc_bounds(xml):
    """Verify the retained ratiometric current scale at the ADC1 pins."""
    _, items = netlist(xml)
    readings = []
    for series, shunt in (("R26", "R27"), ("R126", "R127")):
        feed = float(items[series][0].split()[0])
        load = float(items[shunt][0].split()[0])
        for supply, sensitivity, r_in, r_out, current in product(
            (4.75, 5.25), (0.096, 0.104), (0.99, 1.01), (0.99, 1.01), (-20, -16, -10, 0, 10, 16, 20)
        ):
            ratio = (load * r_out) / (feed * r_in + load * r_out)
            voltage = (0.5 + sensitivity * current / 5) * supply * ratio
            readings.append(voltage)
    low, high = min(readings), max(readings)
    if low < 0 or high > 3.15:
        raise ValueError(f"ACS712 divider exceeds the ADC range: {low:.3f}–{high:.3f} V")
    print(f"ACS712: {len(readings)} ADC corners, {low:.3f}–{high:.3f} V across ±20 A")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    parser.add_argument(
        "--block", choices=(*BLOCKS, "watchdog", "inputs", "indicator", "regen", "pilot-dnp", "acs")
    )
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    outcomes = examine(args.xml, args.block) if args.block in (None, "plates") else []
    report(outcomes)
    if args.block in (None, "watchdog"):
        verify_watchdog(args.xml)
    if args.block in (None, "inputs"):
        hand_input_faults(args.xml)
        hand_pilot(args.xml)
    if args.block in (None, "indicator"):
        fault_indicator(args.xml)
    if args.block == "pilot-dnp":
        hand_pilot(args.xml, r319_installed=False)
    if args.block in (None, "regen"):
        regen_bounds(args.xml)
    if args.block in (None, "acs"):
        acs_adc_bounds(args.xml)
    if args.csv:
        with args.csv.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("block", "ref", "fault", "supply_v", "temp_c", "verdict", "details"))
            writer.writerows(outcomes)
    raise SystemExit(any(row[5] == "unsafe" for row in outcomes))
