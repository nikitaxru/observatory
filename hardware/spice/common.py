"""Common-mode DC present before K1 release, followed by a floating plate pair."""

import csv
from itertools import chain, product
from pathlib import Path

from firmware.sensors import probe

from .handover import branch, measure
from .mod1 import FRONT
from .window import interlock


def circuit(supply, resistance, variant, dsr=220, leakage=(0, 0)):
    # With no DSR the plates can float independently. Sweep additional leakage
    # separately from the voltage-dependent off-state resistors in branch().
    baseline = variant == "differential_only"
    lines = [
        "Common DC on both plates before K1 release",
        ".options method=gear itl4=200",
        *FRONT,
        ".model touch sw(ron=0.1 roff=10G vt=1.5 vh=0.1)",
        "Vmirror mirror 0 pulse(0 3 3m 1u 1u 2 4)",
        "Vsense sense s 0",
        "Vreturn r 0 0",
        f"Vfault bus 0 {supply}",
        "Vlive live 0 pulse(3 0 190m 1u 1u 2 4)",
        "Sa feeda bus live 0 touch",
        "Sb feedb bus live 0 touch",
        f"Ra feeda a {resistance - 0.1}",
        f"Rb feedb b {resistance - 0.1}",
        f"Ia 0 a {leakage[0]}u",
        f"Ib 0 b {leakage[1]}u",
        "Cplates a b 2n",
        "CstrayA a 0 1n",
        "CstrayB b 0 1n",
        f"Rdsr a b {dsr}",
        *interlock(140, 1, differential_only=baseline),
    ]
    branch(lines, "guard" if baseline else variant, "loss")
    lines += [
        ".tran 100u 380m",
        ".meas tran min_v min v(probe) to=189m",
        ".meas tran max_v max v(probe) to=189m",
        ".meas tran max_return max par('abs(i(Vreturn))') to=189m",
        ".meas tran ready max v(ready) to=189m",
        ".meas tran source_dc find par('abs(i(Vfault))') at=130m",
        ".meas tran before find v(b) at=130m",
        ".meas tran ready_at when v(ready)=1.5 rise=1",
        ".meas tran final find v(probe) at=379m",
    ]
    return measure(lines)


def simulate():
    dc = product(
        (-14.4, -11, -5, -1, 1, 5, 11, 14.4),
        (0.3, 47, 1000),
        ("differential_only", "guard", "u1_short", "u2_short"),
        (220,),
        (0,),
        (0,),
    )
    recovery = product((14.4,), (47,), ("guard",), (220, "20k", "10G"), (-1, 1), (-1, 1))
    rows = []
    for supply, resistance, variant, dsr, ia, ib in chain(dc, recovery):
        data = circuit(supply, resistance, variant, dsr, (ia, ib))
        row = dict(
            supply_v=supply,
            source_ohm=resistance,
            variant=variant,
            dsr=dsr,
            ia_ua=ia,
            ib_ua=ib,
            **data,
        )
        rows.append(row)
        assert abs(data["before"]) > 0.9, row
        if variant == "differential_only":
            assert data["ready"] > 2, row
            if abs(supply) == 14.4 and resistance == 0.3:
                assert data["max_return"] > 0.65 and max(data["max_v"], -data["min_v"]) > 13
            continue
        assert data["ready"] == 0 and data["max_return"] < 1.1e-6, row
        assert data["source_dc"] < 0.55e-3, row
        assert 0.89 < data["min_v"] <= data["max_v"] < 0.98, row
        assert 0.3299 <= data["ready_at"] < 0.36, row
        expected = {220: "locked", "20k": "unlocked", "10G": "away"}[dsr]
        assert probe(data["final"] * 1000) == expected, row
    with Path("build/common.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print("Common DC", len(rows), "comparisons including floating recovery")


if __name__ == "__main__":
    simulate()
