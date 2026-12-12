"""Handover of the DDW plate pair at the limit, with the local motor contact open."""

import csv
import re
import subprocess
import tempfile
from itertools import product
from pathlib import Path

from firmware.sensors import probe

from .mod1 import FRONT, STATES
from .window import interlock

# At the end of travel the local contact has already interrupted the motor.
# No arc, spinning motor, supply transients or RP2040 clamp model here.
MOD = Path("hardware/spice/mod1.cir").read_text()
RELEASE = ("brake", "loss")
FAULT = ("sense", "return")
# Each tuple is a pair of independent switches. A failed package shorts
# both its channels. 100 pF per output is an assumption, not an I/O rating.
VARIANTS = {
    "direct": (),
    "guard": (True, True),
    "u1_short": (False, True),
    "u2_short": (True, False),
}


def measure(lines):
    with tempfile.TemporaryDirectory() as work:
        Path(work, "switch.cir").write_text("\n".join(lines + [".end", ""]))
        process = subprocess.run(
            ["ngspice", "-b", "switch.cir"], cwd=work, capture_output=True, text=True
        )
    metrics = re.findall(r"^(\w+)\s+=\s+([-+.0-9e]+)", process.stdout, re.M)
    results = {k: float(v) for k, v in metrics}
    expected = {s.split()[2] for s in lines if s.startswith(".meas")}
    if process.returncode or not expected.issubset(results):
        raise ValueError((expected - results.keys(), process.stderr[-800:]))
    return results


def branch(lines, variant, case):
    # Before Guard A, NC1/NC2 of K1 carried the measurement directly.
    if variant == "direct":
        for plate, node, fault in (("a", "s", "sense"), ("b", "r", "return")):
            if case in RELEASE:
                lines.append(f"S{node} {plate} {node} nc 0 touch")
            elif case == fault:
                lines.append(f"Rnc {plate} {node} 0.1")
        return
    # With the guard, there is no signal current through K1. R7/R8 are
    # always in series. Leak equivalent at 14.4 V: 1 uA per open section.
    lines.append(".model opto sw(ron=2.5 roff=14.4meg vt=1.5 vh=0.1)")
    for plate, node in (("a", "s"), ("b", "r")):
        lines.append(f"Rlimit{node} {plate} {node}0 15")
        for i, intact in enumerate(VARIANTS[variant]):
            ends = f"{node}{i} {node}1" if i == 0 else f"{node}1 {node}"
            if intact:
                control = ("cmd", "nc")[i]
                lines += [f"S{node}{i} {ends} {control} 0 opto", f"C{node}{i} {ends} 100p"]
            else:
                lines.append(f"R{node}{i} {ends} 0.01")


def circuit(temp, voltage, high, dsr, case, variant):
    op, cl = STATES["open" if high == "a" else "closed"]
    lines = [
        "MOD 1 handover at end of travel",
        ".options method=gear itl4=200",
        f".temp {temp}",
        MOD,
        *FRONT,
        f"Xmod a b relay dsr={dsr} op={op} cl={cl}",
        "Cplates a b 2n",
        "CstrayA a 0 1n",
        "CstrayB b 0 1n",
        "Vsense sense s 0",
        "Vreturn r 0 0",
    ]
    if case in RELEASE:
        # Start in DC equilibrium. After 1 ms, brake for 300 ms, or lose
        # both drive connections immediately. Logic still runs on USB.
        release = 301 if case == "brake" else 1
        contact = release + (2 if variant == "direct" else 284)
        power = f"pulse({voltage} 0 1m 1u 1u 2 4)" if case == "brake" else str(voltage)
        if variant == "direct":
            lines.append(f"Von nc 0 pulse(0 3 {contact}m 1u 1u 2 4)")
        else:
            lines += interlock(280, release)
            lines.append(f"Von mirror 0 pulse(0 3 {release + 2}m 1u 1u 2 4)")
        lines += [
            f"Voff no 0 pulse(3 0 {release}m 1u 1u 2 4)",
            "Sa a supplya no 0 touch",
            "Sb b supplyb no 0 touch",
            ".meas tran stored find par('v(xmod.vcoil)-v(xmod.minus)') at=0.9m",
            f".meas tran settled find v(probe) at={contact + 20}m",
            f".meas tran final find v(probe) at={contact + 300}m",
        ]
        stop = contact + 310
    else:
        # AUX reports drive but one pole did not transfer. Start with G2
        # braking, then force drive even if firmware would have disallowed it.
        stop = 22
        power = f"pulse(0 {voltage} 1m 1u 1u 1 2)"
        other = "b" if case == "sense" else "a"
        if variant != "direct":
            lines += interlock(140, 100)
            lines.append("Von mirror 0 0")
        lines += [
            f"Rno {other} supply{other} 0.1",
            ".meas tran before find v(probe) at=0.9m",
            ".meas tran return_dc find par('abs(i(Vreturn))') at=20m",
        ]
    branch(lines, variant, case)
    for plate in "ab":
        lines += [
            f"V{plate} src{plate} 0 {power if plate == high else 0}",
            f"R{plate} src{plate} supply{plate} 0.3",
        ]
    lines += [
        f".tran 50u {stop}m",
        ".meas tran vmax max v(probe)",
        ".meas tran vmin min v(probe)",
        ".meas tran sense_peak max par('abs(i(Vsense))')",
        ".meas tran return_peak max par('abs(i(Vreturn))')",
    ]
    return measure(lines)


def simulate():
    rows = []
    for temp, voltage, high, dsr, case, variant in product(
        (-15, 25, 55), (11, 14.4), "ab", (200, 220, "10G"), RELEASE + FAULT, VARIANTS
    ):
        data = circuit(temp, voltage, high, dsr, case, variant)
        row = dict(
            temp_c=temp, supply_v=voltage, high=high, dsr=dsr, case=case, variant=variant, **data
        )
        rows.append(row)
        if case in RELEASE:
            assert data["stored"] > voltage - 2.5, row
            for key in ("settled", "final"):
                assert (probe(1000 * data[key]) == "locked") == (dsr != "10G"), row
        if variant != "direct":
            assert 0 < data["vmin"] <= data["vmax"] < 1, row
            if case in FAULT:
                assert probe(1000 * data["before"]) == "away" and data["return_dc"] < 1.1e-6, row
    # Preserve two counterexamples. The sense pole can expose the ADC.
    # An open sense lead can also hide current flowing in the ground lead.
    direct = [r for r in rows if r["variant"] == "direct"]
    assert any(r["vmax"] > 12 and r["case"] == "sense" for r in direct)
    assert any(
        r["case"] == "return" and r["return_dc"] > 0.05 and probe(r["before"] * 1000) == "away"
        for r in direct
    )
    with Path("build/handover.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]) + ["before", "return_dc"])
        writer.writeheader()
        writer.writerows(rows)
    for variant in VARIANTS:
        runs = [r for r in rows if r["variant"] == variant]
        print(
            "MOD1",
            variant,
            len(runs),
            "max ADC V",
            max(r["vmax"] for r in runs),
            "return A at 20ms under fault",
            max(r.get("return_dc", 0) for r in runs),
        )


if __name__ == "__main__":
    simulate()
