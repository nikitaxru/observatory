"""Exercise the two independent watchdog channels using the native KiCad netlist."""

import argparse
import re
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import combinations, product
from pathlib import Path
from xml.etree import ElementTree

MIN_TIMEOUT = 0.20
MAX_TIMEOUT = 0.45
MAX_FAULT_TIMEOUT = 0.70
FAULT_TIMES = (0.591, 0.809)
STOP_RISE = 0.800
STOP_FALL = 0.820


@dataclass(frozen=True)
class Corner:
    supply: float
    temp: int
    resistance: int
    capacitance: int
    input_error: int
    fast_charge: int
    sense_ratio: int = 0


@dataclass(frozen=True)
class Failure:
    ref: str
    a: int
    b: int
    at: float

    def __str__(self):
        how = f"short {self.a}–{self.b}" if self.b else f"open pin {self.a}"
        return f"{self.ref} {how} at {self.at:.3f} s"


def quantity(text):
    match = re.match(r"([\d.]+)\s*([kMµn]?)", text)
    if not match:
        raise ValueError(text)
    number, unit = match.groups()
    return float(number) * {"": 1, "k": 1e3, "M": 1e6, "µ": 1e-6, "n": 1e-9}[unit]


def read_parts(xml):
    doc = ElementTree.parse(xml)
    refs = {}
    for comp in doc.findall("./components/comp"):
        sheet = comp.find("sheetpath")
        ref = comp.get("ref")
        if sheet.get("names").rstrip("/").endswith("/Сторож WDI") and ref != "U30":
            refs[ref] = (comp.findtext("value"), {})
        if ref in {"R9", "R10", "R11", "R16", "R907", "R908", "R909", "R910", "D902"}:
            refs[ref] = (comp.findtext("value"), {})
    for net in doc.findall("./nets/net"):
        for member in net.findall("node"):
            ref = member.get("ref")
            if ref in refs:
                name = net.get("name").rsplit("/", 1)[-1].lower()
                if name.startswith("unconnected-"):
                    name = f"nc_{ref.lower()}_{member.get('pin')}"
                refs[ref][1][int(member.get("pin"))] = "0" if name == "gnd" else name
    if len(refs) < 40:
        raise ValueError("watchdog references missing from the native netlist")
    return {
        ref: (value, tuple(pins[i] for i in range(1, len(pins) + 1)))
        for ref, (value, pins) in refs.items()
    }


def bridge_clock(stop_high, corner):
    end = STOP_RISE if stop_high else STOP_FALL
    # Power-on while the processor is idle. High and low dwell are 20 ms.
    states = [(0, 0)]
    for i in range(36):
        t = 0.12 + i * 0.02
        if t > end + 1e-6:
            break
        states.extend(((t - 1e-5, i % 2), (t, (i + 1) % 2)))
    states.append((1.65, int(stop_high)))
    words = " ".join(f"{t:.5f} {level}" for t, level in states)
    # Buffer VIH/VIL and guaranteed VOH/VOL are exercised with finite drive.
    high_loss, low = (0.10, 0.03) if corner.fast_charge > 0 else (0.42, 0.25)
    return f"""
Vsrc supply 0 PWL(0 0 1m 0 3m {corner.supply} 1.65 {corner.supply})
Rsrc supply v5 .18
V33diag v33 0 3.3
Vlog_raw log_raw 0 PWL(0 0 1m {10.15 if corner.fast_charge < 0 else 16})
Rlog_src log_raw vin_log .22
Vwd_sign wd_sign 0 PWL({words})
Bwd_drv wd_drv 0 V=3.3*V(wd_sign)
Rwd_drv wd_drv wdi 50
Bwdi_5v wd_clk 0 V=(V(v5)<4.5) ? 0 : ({low}+max(V(v5)-{high_loss}-{low},0)*.5*(1+tanh((V(wdi_buf_in)-1.55)/.07)))
Rwd_clk wd_clk wdi_5v 36
Rwd_float wdi_buf_in 0 100meg
Iwd_pin 0 wdi_buf_in {corner.input_error}u
"""


def models(c):
    saturation = "1.4e-13" if c.fast_charge > 0 else "1.0e-15"
    amplitude = "120" if c.fast_charge > 0 else "55"
    diode_is = "3e-10" if c.fast_charge > 0 else "2e-14"
    return f"""
.temp {c.temp}
.model N3904 NPN(IS={saturation} BF={amplitude} VAF=60 RB=30 RE=.25 RC=2)
.model P3906 PNP(IS={saturation} BF={amplitude} VAF=50 RB=30 RE=.25 RC=3)
.model D4148 D(IS=2n N=1.9 RS=.5)
.model D54C D(IS=10n N=1.1 RS=2)
.model LBAV D(IS={diode_is} N=1.5 RS=12 TT=3u CJO=2p)
.model M7002 NMOS(LEVEL=1 VTO={".60" if c.fast_charge > 0 else "2.75"} KP=.17 RD=2 RS=2 CGSO=22p CGDO=7p)
"""


def elements(parts, c, fault):
    for ref, (value, nets) in parts.items():
        nodes = list(nets)
        if fault and ref == fault.ref:
            a = nodes[fault.a - 1]
            if fault.b:
                b = nodes[fault.b - 1]
                yield f"Bfail {a} {b} I=V({a},{b})/pow(10,10-12*V(fail_ctl))"
            else:
                replacement = f"{ref.lower()}_open"
                nodes[fault.a - 1] = replacement
                yield f"Bfail {replacement} {a} I=V({replacement},{a})/pow(10,-1+11*V(fail_ctl))"
                yield f"Rkeep {replacement} 0 1g"
                yield f"Ckeep {replacement} 0 5p"
        if ref.startswith("R"):
            a, b = nodes
            n = quantity(value)
            # Fast and slow corners combine discharge resistor changes in the same
            # direction, comparator reference divider changes in opposite directions.
            sign = c.resistance
            if a.endswith("_ref"):
                sign *= -1
            factor = 1 + sign * 0.017
            if a.endswith("_cap") and b.endswith("_sense"):
                factor *= 1 - c.sense_ratio * 0.017
            if a.endswith("_sense") and b == "0":
                factor *= 1 + c.sense_ratio * 0.017
            yield f"{ref} {a} {b} {n * factor}"
        elif ref.startswith("C"):
            a, b = nodes
            nominal = quantity(value)
            factor = (
                1 + 0.10 * c.capacitance
                if value.startswith("1 µF")
                else (0.30 / 0.47 if c.fast_charge < 0 else 0.60 / 0.47)
                if value == "470 nF"
                else 1
            )
            yield f"{ref} {a} {b} {nominal * factor}"
            if value.startswith("1 µF"):
                # The PET part specifies 1250 MΩ at 20 °C. Also stress
                # the hot corner at 50 MΩ (a 25x reduction).
                yield f"RL_{ref} {a} {b} {50 if c.input_error < 0 else 1250}meg"
        elif ref.startswith("D"):
            a, b, *rest = nodes
            if value == "BAV199":
                (mid,) = rest
                yield f"{ref}a {a} {mid} LBAV"
                yield f"{ref}b {mid} {b} LBAV"
                yield f"BIR_{ref} {mid} {a} I={0 if c.input_error > 0 else '80n'}*tanh(max(V({mid},{a}),0)/.04)"
            elif value == "BAT54C":
                (cathode,) = rest
                yield f"{ref}a {a} {cathode} D54C"
                yield f"{ref}b {b} {cathode} D54C"
            else:
                yield f"{ref} {b} {a} D4148"
        elif ref.startswith("Q"):
            x, e, y = nodes
            if value == "2N7002":
                yield f"M{ref} {y} {x} {e} {e} M7002"
                # 10 µA datasheet IDSS at 48 V / 150 °C plus a conservative
                # near-threshold allowance at the worst comparator VOL of 0.55 V.
                yield f"Boff_{ref} {y} {e} I=250u*tanh(V({y},{e})/.5)"
            else:
                yield f"{ref} {y} {x} {e} {'N3904' if value == 'MMBT3904' else 'P3906'}"
        else:
            out, minus, plus, ground, plus_b, minus_b, out_b, vcc = nodes
            # TI LM2903B SOIC limits at its separate VIN_LOG supply.
            # Its reference, output pull-up and charging circuit use V5.
            offset = c.input_error * 0.004
            yield f"Bcc_{ref} {vcc} {ground} I=800u*tanh(max(V({vcc},{ground}),0)/.8)"

            for unit, a, b, y in (("a", minus, plus, out), ("b", minus_b, plus_b, out_b)):
                yield f"IBp_{ref}{unit} {ground} {b} {50 if c.input_error == 1 else 0}n"
                yield f"IBn_{ref}{unit} {ground} {a} {50 if c.input_error == -1 else 0}n"
                yield f"Rout_{ref}{unit} {y} {ground} 1g"
                yield f"Vlo_{ref}{unit} lo_{ref}{unit} {ground} {'.55' if c.fast_charge > 0 else '.025'}"
                yield (
                    f"Bcmp_{ref}{unit} {y} lo_{ref}{unit} I=V({y},lo_{ref}{unit})*.0125"
                    f"*(1+tanh((V({vcc},{ground})-1.9)/.1))"
                    f"*(1+tanh(({offset}-V({b},{a}))/.0015))"
                )


def run_case(parts, case, fault, stuck_high, folder):
    path = folder / "case.cir"
    ctl = ""
    if fault:
        ctl = f"Vflt fail_ctl 0 PWL(0 0 {fault.at - 0.0003} 0 {fault.at} 1)\n"
    physical_nodes = sorted(
        {node for _, pins in parts.values() for node in pins if node not in {"0", "v5"}}
    )
    parasitic = "\n".join(
        f"Rp{i} {node} 0 1g\nCp{i} {node} 0 5p" for i, node in enumerate(physical_nodes)
    )
    path.write_text(
        "F1 alternating WDI / inhibit\n"
        + models(case)
        + bridge_clock(stuck_high, case)
        + ctl
        + parasitic
        + "\n"
        + "\n".join(elements(parts, case, fault))
        + "\n.options method=gear rshunt=1e12 reltol=.002\n.control\nset wr_singlescale\n"
        "tran .5m 1.64 0 .5m\nwrdata wdi.tsv v(bridge_oe_n) v(v5) v(wd1_cap) v(wd2_cap)\nquit\n.endc\n.end\n"
    )
    proc = subprocess.run(
        ["ngspice", "-b", path.name], cwd=folder, capture_output=True, text=True, timeout=20
    )
    if proc.returncode or not (folder / "wdi.tsv").is_file() or "aborted" in proc.stderr:
        raise RuntimeError(f"{fault}, {case}: {proc.stderr}\n{proc.stdout[-400:]}")
    trace = []
    with (folder / "wdi.tsv").open() as stream:
        for line in stream:
            t, oe, supply, _, _ = map(float, line.split())
            trace.append((t, oe, supply))
    if trace[-1][0] < 1.63:
        raise RuntimeError(f"short transient {fault}, {case}")
    stopped = STOP_RISE if stuck_high else STOP_FALL

    # HCT guarantees OE high >=2.0 V. Below that, assume drive can persist.
    def permits(oe, supply):
        return supply >= 0.8 and oe < 2.0

    if not fault:
        if any(permits(oe, supply) for t, oe, supply in trace if 0.005 <= t < 0.095):
            raise ValueError(f"enabled on startup without WDI: {case}")
        if any(oe > 0.8 or supply < 4.5 for t, oe, supply in trace if 0.20 <= t < 0.58):
            raise ValueError(f"nominal permission dropped while WDI was active: {case}")
    running_to = max(
        (t for t, oe, supply in trace if permits(oe, supply) and t >= stopped), default=stopped
    )
    return running_to - stopped


def run_suite(xml, nominal_only=False):
    parts = read_parts(xml)
    corners = [
        Corner(*entry)
        for entry in product((4.75, 5.25), (-30, 60), (-1, 1), (-1, 1), (-1, 1), (-1, 1), (-1, 1))
    ]
    faults = []
    if not nominal_only:
        # Top/bottom switches are both enumerated since their topology differs.
        fault_corners = [
            Corner(v5, temp, 1, 1, 1, 1, 1) for v5, temp in product((4.75, 5.25), (-30, 60))
        ]
        for ref, (_, nodes) in parts.items():
            pairs = [(i, 0) for i in range(1, len(nodes) + 1)]
            if len(nodes) == 2:
                pairs = [(1, 0)]
            pairs += list(combinations(range(1, len(nodes) + 1), 2))
            for a, b in pairs:
                # Omit a short between two terminals already wired together.
                if b and nodes[a - 1] == nodes[b - 1]:
                    continue
                for at in FAULT_TIMES:
                    faults.append(Failure(ref, a, b, at))

    def measure(args):
        c, f, stuck = args
        with tempfile.TemporaryDirectory(prefix="f1-wdi-") as tmp:
            return c, f, stuck, run_case(parts, c, f, stuck, Path(tmp))

    with ThreadPoolExecutor(max_workers=4) as pool:
        normal = list(pool.map(measure, product(corners, (None,), (True, False))))
        times = [duration for _, _, _, duration in normal]
        print(
            f"watchdog: nominal {len(times)} transients, timeout {min(times):.4f}–{max(times):.4f} s",
            flush=True,
        )
        violations = [row for row in normal if not MIN_TIMEOUT <= row[-1] <= MAX_TIMEOUT]
        for row in violations[:8]:
            print(f"  nominal out of range: {row}")
        if faults:
            results = list(pool.map(measure, product(fault_corners, faults, (True, False))))
            worst = max(results, key=lambda row: row[-1])
            failed = [row for row in results if row[-1] > MAX_FAULT_TIMEOUT]
            print(
                f"watchdog: {len(results)} single-fault transients, {Counter('rejected' if r[-1] > 0.7 else 'disabled' for r in results)}"
            )
            shortest = min(row[-1] for row in results)
            print(f"watchdog: single-fault timeout {shortest:.4f}–{worst[-1]:.4f} s")
            print(
                f"watchdog: longest timeout {worst[-1]:.4f} s after WDI; injected {worst[1]}, {worst[0]}"
            )
            for row in failed[:16]:
                print(f"  fault out of range: {row}")
            violations.extend(failed)
    if violations:
        raise ValueError(f"watchdog timing contract failed in {len(violations)} transients")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    parser.add_argument("--nominal", action="store_true")
    args = parser.parse_args()
    run_suite(args.xml, args.nominal)
