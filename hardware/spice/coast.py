"""Interrupt a moving shutter between limits. Comparative stress test, not motor data."""

import csv
from itertools import product
from pathlib import Path

from firmware.sensors import probe

from .handover import MOD, branch, measure
from .mod1 import FRONT, STATES
from .window import LADDER, NOMINAL, common_thresholds, interlock, thresholds

# Time relative to simultaneous opening of the two motor supply poles. Both
# plate leads can float. The local MOD 1 NO contact is *still closed*.
# An ideal mechanical speed history prescribes the back EMF. Coast and contact
# release times are independent inputs, not predictions from the schematic.
VARIANTS = {
    "fast": ("guard", 1, 2),
    "delayed": ("guard", 140, 142),
    "monitored": ("guard", 140, 2),
    "u1_short": ("u1_short", 140, 2),
    "u2_short": ("u2_short", 140, 2),
    "latest": ("guard", 280, 2),
}


def circuit(voltage, high, hold, decay, inductance, variant):
    switch, cmd, mirror = VARIANTS[variant]
    a, b = high, "b" if high == "a" else "a"
    op, cl = STATES["between"]
    monitored = variant not in ("fast", "delayed")
    # A finite envelope on both differential spikes permits comparisons
    # without claiming to simulate the arc or choosing a real suppressor.
    lines = [
        "Shutter motor feed interrupted during motion",
        ".options method=gear itl4=200",
        MOD,
        *FRONT,
        f"Xmod a b relay dsr=220 op={op} cl={cl}",
        "Cplates a b 2n",
        "CstrayA a 0 1n",
        "CstrayB b 0 1n",
        "Vsense sense s 0",
        "Vreturn r 0 0",
        f"Vbus src 0 {voltage}",
        "Rfeed src feed 0.3",
        f"Sfeed feed {a} no 0 touch",
        f"Sback {b} back no 0 touch",
        "Rback back 0 0.3",
        "Vno no 0 pulse(3 0 1m 1u 1u 2 4)",
        f"Vlocal relay 0 pulse(3 0 {1 + hold}m 1u 1u 2 4)",
        f"Slocal {a} motor relay 0 touch",
        f"Clocal {a} motor 100p",
        f"Larm motor rm {inductance}m",
        "Rarm rm emf 1",
        f"Bemf emf {b} v={0.70 * voltage:g}*exp(-max(0,time-1m)/{decay}m)",
        ".func tv(x) {max(0,x-24)*5+min(0,x+24)*5}",
        "Bplate a b i=tv(v(a,b))",
        f"Blocal {a} motor i=tv(v({a},motor))",
    ]
    persistent = hold > 640
    if monitored:
        lines += interlock(cmd, 1, offset_mv=3)
        lines += [
            "Vaux mirror 0 pulse(0 3 3m 1u 1u 2 4)",
        ]
        if persistent:
            lines += [".meas tran max_timer max v(timer)"]
        else:
            lines += [
                ".meas tran ready_at when v(timer)=0.5 rise=1",
                ".meas tran before find par('abs(v(a)-v(b))') when v(timer)=0.499 rise=1",
            ]
    else:
        lines += [
            f"Vcmd cmd 0 pulse(0 3 {1 + cmd}m 1u 1u 2 4)",
            f"Vaux nc 0 pulse(0 3 {1 + mirror}m 1u 1u 2 4)",
            ".meas tran ready_at when v(nc)=1.5 rise=1",
            f".meas tran before find par('abs(v(a)-v(b))') at={mirror + 0.95}m",
        ]
    branch(lines, switch, "loss")
    lines += [
        ".tran 100u 640m",
        ".meas tran initial find i(Larm) at=0.9m",
        ".meas tran vmax max v(probe)",
        ".meas tran vmin min v(probe)",
        ".meas tran plate_max max par('abs(v(a)-v(b))')",
        ".meas tran return_peak max par('abs(i(Vreturn))')",
        ".meas tran final find v(probe) at=639m",
    ]
    return measure(lines)


def retrigger():
    """A second excursion must cancel the first, partially elapsed interval."""
    tests = {
        "A-B": ("Vb b 0 0", thresholds(NOMINAL, 3.3, 0, 0)),
        "B-GND": ("Vb b a 0", common_thresholds(NOMINAL, LADDER, 3.3, 0)),
    }
    for delay, name in product((140, 280), tests):
        return_source, (low, high) = tests[name]
        # Release the command at 1 ms. Apply a positive excursion after
        # 100 ms, then a negative one 95 ms later, with no K1 motion.
        data = measure(
            [
                "Guard C timer retrigger",
                ".model touch sw(ron=0.1 roff=10G vt=1.5 vh=0.1)",
                "Vdd v 0 3.3",
                "Vmirror mirror 0 3.3",
                return_source,
                "Va a 0 pwl(0 0 101m 0 103m 2 108m 2 110m 0 205m 0 207m -0.6 212m -0.6 214m 0)",
                *interlock(delay, 1),
                ".tran 10u 510m",
                ".meas tran positive find v(a) when v(mr)=1.5 fall=1",
                ".meas tran negative find v(a) when v(mr)=1.5 fall=2",
                ".meas tran clear when v(mr)=1.5 rise=3",
                ".meas tran release when v(ready)=1.5 rise=1",
            ]
        )
        assert abs(data["positive"] - high) < 0.015, data
        assert abs(data["negative"] - low) < 0.015, data
        assert abs((data["release"] - data["clear"]) * 1000 - delay) < 0.1, data
        print("Guard C retrigger", name, delay, "ms", data)


def simulate():
    retrigger()
    rows = []
    for voltage, high, (hold, decay), inductance, variant in product(
        (11, 14.4),
        "ab",
        ((5, 20), (45, 220), (300, 60), (300, 220), (1000, 5000)),
        (0.5, 3),
        VARIANTS,
    ):
        data = circuit(voltage, high, hold, decay, inductance, variant)
        row = dict(
            supply_v=voltage,
            high=high,
            local_ms=hold,
            emf_tau_ms=decay,
            armature_mh=inductance,
            variant=variant,
            **data,
        )
        rows.append(row)
        assert data["initial"] > 1, row
        if variant in ("fast", "delayed"):
            continue
        assert -0.10 < data["vmin"] <= data["vmax"] < 1.05, row
        if hold > 640:
            assert data["max_timer"] < 0.5 and probe(1000 * data["final"]) == "away", row
        else:
            assert data["ready_at"] >= 0.140 and probe(1000 * data["final"]) == "locked", row
            if hold == 300 and decay == 220:
                assert data["ready_at"] >= 0.440, row
    with Path("build/coast.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=[*rows[0], "max_timer"])
        writer.writeheader()
        writer.writerows(rows)
    for variant in VARIANTS:
        cases = [row for row in rows if row["variant"] == variant]
        lo, hi = min(r["vmin"] for r in cases), max(r["vmax"] for r in cases)
        if variant in ("fast", "delayed"):
            assert lo < -4 and hi > 4
        print("Coast", variant, len(cases), "unclamped ADC V", lo, "..", hi)


if __name__ == "__main__":
    simulate()
