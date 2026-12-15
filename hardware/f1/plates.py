"""Validate both phases of the DDW plate probe in ngspice."""

import argparse
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from math import exp
from pathlib import Path

MOD1 = Path(__file__).resolve().parent / "mod1.cir"
TEMPS = (-15, 25, 55)
STATES = {"outside": None, "dsr_open": "1T", "dsr_closed": "200", "dsr_220": "220"}
# BTS7960B §4.2.2/4.2.5: +50/−15 µA at Tj=150 °C, ±1 µA below 85 °C.
HOT = (-15, 0, 50)
CONSERVATIVE = (-50, 0, 50)
RETURN_RESISTOR = 2200
BIAS = {
    "R60": 47000,
    "R61+R75": 2 * RETURN_RESISTOR,
    "R62": 100000,
    "R71": 10000,
    "R72": 22000,
    "R73": 13300,
}
V33_BLEED = 100
EXTERNAL_PEAK = 30
C21 = 100e-9
DIODE = ".model BAT54 D(Is=100n N=1 Rs=2.2 Bv=30 Ibv=0.1m Eg=0.69 Xti=2)"
TOLERANCE = (-0.01, 0.01)
GUARD = 0.10


def one_case(tag, state, leakage, resistors, driving=None, powered=True):
    def n(name):
        return f"{name}{tag}"

    a, b, adc, rail, phase, sense = map(n, ("a", "b", "adc", "rail", "phase", "sense"))
    probe = n("probe")
    branch = [
        f"R60{tag} {rail} {a} {resistors[0]:.7g}",
        # For nominal behavior the series pair has the same extrema as its sum.
        f"R61{tag} {b} {n('plate_return')} {resistors[1] / 2:.7g}",
        f"R75{tag} {n('plate_return')} 0 {resistors[1] / 2:.7g}",
        f"R62{tag} {a} {adc} {resistors[2]:.7g}",
        f"R63{tag} {rail} 0 {V33_BLEED}",
        f"C21{tag} {adc} 0 {C21:g}",
        f"Dlow{tag} 0 {adc} BAT54",
        f"Dhigh{tag} {adc} {rail} BAT54",
    ]
    branch.extend(
        [
            f"R71{tag} {a} 0 {resistors[3]:.7g}",
            f"R72{tag} {probe} {a} {resistors[4]:.7g}",
            f"R73{tag} {rail} {b} {resistors[5]:.7g}",
            f"R74{tag} {probe} 0 100k",
            f"Dpl{tag} 0 {probe} BAT54",
            f"Dph{tag} {probe} {rail} BAT54",
        ]
    )
    if powered:
        branch.extend((f"B{tag} {phase} 0 V=V(pos)*3.3", f"Rg{tag} {phase} {probe} 30"))

    if powered:
        branch.append(f"Vrail{tag} {rail} 0 3.3")
    if STATES[state] is not None:
        dsr = STATES[state]
        # Include an extra one-percent tolerance at the ends of the DSR band.
        if len(resistors) > len(BIAS):
            dsr = {"200": "198", "220": "222.2"}.get(dsr, dsr)
        marker = resistors[6] if len(resistors) > len(BIAS) else 20000
        branch.append(f"X{tag} {a} {b} relay dsr={dsr} mark={marker:.7g}")
        branch.append(f"Bcoil{tag} {sense} 0 V=V(x{tag}.vcoil,x{tag}.collector)")
    else:
        branch.append(f"Vcoil{tag} {sense} 0 0")
    if driving is None:
        branch.extend((f"Ia{tag} 0 {a} {leakage[0]}u", f"Ib{tag} 0 {b} {leakage[1]}u"))
    else:
        for side, voltage in zip((a, b), driving, strict=True):
            branch.extend((f"Vdrive_{side} d{side} 0 {voltage}", f"Ro_{side} d{side} {side} .05"))
    branch.append(f"Bab{tag} {n('ab')} 0 V=V({a},{b})")
    vectors = [adc, n("ab"), sense, rail]
    if powered:
        vectors.append(f"i(vrail{tag})")
    return branch, vectors


def simulate(temp, cases, high_z=True):
    model = MOD1.read_text().replace("params: dsr=220", "params: dsr=220 mark=20k")
    model = model.replace("Rmark a b 20k", "Rmark a b {mark}")
    # U16's output is either high impedance (/OE high), or actively low.
    # R124 holds both INH pins below VIL with two 125 µA input currents
    # and 5 µA from the disabled buffer. Current sourcing is the adverse sign.
    enable = [
        "R124 sh_en 0 3.03k",
        "Iinput_leak 0 sh_en 255u",
        f"Rbuffer sh_en 0 {1e11 if high_z else 370}",
    ]
    body = [f"DDW F1 plate probe\n.temp {temp}", model, DIODE, "Vpos pos 0 0", *enable]
    fields = ["v(sh_en)"]
    for i, case in enumerate(cases):
        components, vectors = one_case(f"p{i}", *case)
        body.extend(components)
        fields.extend(v if v.startswith("i(") else f"v({v})" for v in vectors)
    # Write one vector per column. wrdata avoids ngspice display paging.
    body.extend(
        (
            ".control",
            "set wr_singlescale",
            "set numdgt=10",
            "dc Vpos 0 1 1",
            "wrdata vectors.csv " + " ".join(fields),
            "quit",
            ".endc",
            ".end",
        )
    )
    with tempfile.TemporaryDirectory(prefix="f1-plates-") as tmp:
        out = Path(tmp)
        (out / "probe.cir").write_text("\n".join(body), encoding="utf-8")
        run = subprocess.run(
            ["ngspice", "-b", "probe.cir"], cwd=tmp, text=True, capture_output=True, timeout=60
        )
        if run.returncode or not (out / "vectors.csv").exists():
            raise RuntimeError(run.stdout + "\n" + run.stderr)
        data = [
            list(map(float, line.split()[1:]))
            for line in (out / "vectors.csv").read_text().splitlines()
        ]
    if len(data) != 2 or any(len(line) != len(fields) for line in data):
        raise ValueError(f"Incomplete SPICE result at {temp} °C")
    if any(row[0] >= 0.8 for row in data):
        raise ValueError(f"SH_EN not safely low at {temp} °C, high-Z={high_z}")
    index = 1
    for case in cases:
        width = 5 if case[-1] else 4
        yield [row[index : index + width] for row in data]
        index += width


def resistor_corners():
    return [
        tuple(
            value * (1 + error)
            for value, error in zip((*BIAS.values(), 20000), corner, strict=True)
        )
        for corner in product(TOLERANCE, repeat=len(BIAS) + 1)
    ]


def compare_bands(bands):
    home = min(bands["outside"]) - max(bands["dsr_open"])
    closed_max = max(*bands["dsr_closed"], *bands["dsr_220"])
    return home, min(bands["dsr_open"]) - closed_max


def delta_check():
    names = {"BTS7960B datasheet": HOT, "symmetric reserve": CONSERVATIVE}
    leak_axis = sorted(set(HOT) | set(CONSERVATIVE))
    corners = resistor_corners()
    all_ranges = {name: {state: [] for state in STATES} for name in names}
    by_range = {name: [] for name in names}

    def jobs():
        for state, temp in product(STATES, TEMPS):
            cases = [
                (state, (a, b), rc, None, True)
                for a, b, rc in product(leak_axis, leak_axis, corners)
                if any(a in allowed and b in allowed for allowed in names.values())
            ]
            for start in range(0, len(cases), 36):
                yield temp, cases[start : start + 36]

    def run(job):
        temp, cases = job
        return list(zip(cases, simulate(temp, cases), strict=True))

    with ThreadPoolExecutor(max_workers=4) as pool:
        for group in pool.map(run, jobs()):
            for (state, (a, b), *_), (off, on) in group:
                for name, allowed in names.items():
                    if a in allowed and b in allowed:
                        all_ranges[name][state].append(on[0] - off[0])
                        probe = max(abs(off[1]), abs(on[1])) if state != "outside" else 0.0
                        coil = max(abs(off[2]), abs(on[2])) if state != "outside" else 0.0
                        by_range[name].append((min(off[0], on[0]), max(off[0], on[0]), probe, coil))

    ok = True
    for name, bands in all_ranges.items():
        print(
            f"{name}, {len(by_range[name])} pairs, independent leakage on each output and ±1% resistors."
        )
        for state, values in bands.items():
            print(f"{state:12s} ΔADC {min(values):.3f}..{max(values):.3f} V")
        home, dsr = compare_bands(bands)
        min_adc = min(v[0] for v in by_range[name])
        max_adc = max(v[1] for v in by_range[name])
        max_probe = max(v[2] for v in by_range[name])
        max_coil = max(v[3] for v in by_range[name])
        print(f"HOME guard {home:+.3f} V; DSR guard {dsr:+.3f} V.")
        print(
            f"ADC {min_adc:.3f}..{max_adc:.3f} V; max |A−B| at HOME {max_probe:.3f} V; MOD1 coil {max_coil / 150 * 1e3:.4f} mA."
        )
        ok &= (
            min(home, dsr) >= GUARD
            and 0.05 <= min_adc <= max_adc <= 3.25
            and max_probe <= 1.0
            and max_coil / 150 < 0.001
        )
    return ok


def stress_check():
    limits = []
    driven = [(16, 0), (0, 16), (0, 0), (16, 16)]
    stress = [(v, 0) for v in (-EXTERNAL_PEAK, EXTERNAL_PEAK)]
    stress += [(0, v) for v in (-EXTERNAL_PEAK, EXTERNAL_PEAK)]
    stress += [(v, v) for v in (-EXTERNAL_PEAK, EXTERNAL_PEAK)]
    for temp in TEMPS:
        cases = [
            (state, (0, 0), tuple(BIAS.values()), drive, True)
            for state, drive in product(STATES, driven)
        ] + [
            ("outside", (0, 0), tuple(BIAS.values()), drive, on)
            for drive, on in product(stress, (False, True))
        ]
        for case, readings in zip(cases, simulate(temp, cases), strict=True):
            for adc, _, _, rail, *current in readings:
                # The permanent rail bleeder is a load, not clamp injection.
                limits.append((adc, rail, max(0, current[0]) if current else 0.0, case[-1]))
    print(
        f"{len(limits)} drive/clamp readings (external ±{EXTERNAL_PEAK} V), "
        f"ADC {min(x[0] for x in limits):.3f}..{max(x[0] for x in limits):.3f} V, "
        f"off-rail up to {max(x[1] for x in limits if not x[3]):.3f} V."
    )
    resistor_power = (EXTERNAL_PEAK / 2) ** 2 / (RETURN_RESISTOR * (1 + min(TOLERANCE)))
    print(
        f"R61 and R75 dissipate at most {resistor_power:.3f} W each, rated at least 1 W each in 2512."
    )
    return resistor_power <= 0.5 and all(
        -0.30 <= a <= r + 0.30 and i <= 0.005 and (on or r <= 0.52) for a, r, i, on in limits
    )


def check():
    # Keep default differential and stress sweeps in high-Z, then test the
    # other valid way to stop the bridge while the firmware is running.
    active_low = [(state, (50, -50), tuple(BIAS.values()), None, True) for state in STATES]
    for temp in TEMPS:
        bands = {
            case[0]: [on[0] - off[0]]
            for case, (off, on) in zip(
                active_low, simulate(temp, active_low, high_z=False), strict=True
            )
        }
        if min(compare_bands(bands)) < GUARD:
            raise ValueError(f"no plate separation while SH_EN is actively low at {temp} °C")
    print("SH_INH below 0.8 V with 255 µA: high-Z plus R124, and commanded low.")
    # The driver's RC sees R62 in series with the plate source impedance.
    # R71 shunts that source to ground even outside HOME.
    settle_tau = (BIAS["R62"] + BIAS["R71"]) * 1.01 * C21 * 1.10
    settling_error = 1.0 * exp(-0.070 / settle_tau)
    print(
        f"C21 0805 X7R: tau <= {settle_tau * 1e3:.2f} ms; <= {settling_error * 1e3:.1f} mV after 70 ms per 1 V step."
    )
    if settling_error > 0.005:
        raise ValueError("C21 no longer settles in the prescribed probe interval")
    differential_ok = delta_check()
    stress_ok = stress_check()
    print("PASS" if differential_ok and stress_ok else "FAIL")
    return differential_ok and stress_ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", nargs="?", type=Path, help="native F1 netlist with fitted JP1/JP2")
    args = parser.parse_args()
    if args.xml:
        from check import check_links, netlist

        nodes, _ = netlist(args.xml)
        check_links(nodes)
    raise SystemExit(0 if check() else 1)
