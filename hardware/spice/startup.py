"""Sweep the ADC sampling phase when Guard C first connects an occupied dock."""

import csv
from itertools import product
from pathlib import Path

from firmware.sensors import probe
from sim.simulator import Plant

from .handover import MOD, branch
from .mod1 import FRONT
from .slider import trace
from .window import interlock


def startup_trace(delay, dsr):
    # No motor supply or drive. The mirror contact has already returned.
    # Lump a 4 ms turn-on allowance into the timer for the two ideal switches.
    net = [
        "Guard C connects the stationary plates after POST has started",
        MOD,
        *FRONT,
        f"Xmod a b relay dsr={dsr}",
        "Vmirror mirror 0 3.3",
        "Vsense sense s 0",
        "Vreturn r 0 0",
        "Cplates a b 2n",
        "CstrayA a 0 1n",
        "CstrayB b 0 1n",
        *interlock(delay + 4, 1),
    ]
    branch(net, "guard", "loss")
    return trace(net, delay + 5)


def startup(mv, delay, phase):
    p = Plant()
    p.position = 0.45  # Neither endpoint. Must establish HOME before even selecting K1.
    first_lock = None
    first_mv = None
    for t in range(10, 1050, 10):
        offset = t - delay - 5 + phase
        reading = round(mv(offset))
        if offset >= 0 and first_mv is None:
            first_mv = reading
        if probe(reading) == "locked" and first_lock is None:
            first_lock = t
        p.override["probe_mv"] = reading
        p.c.step(10, p.inputs())
        assert not p.c.duty and not p.c.permit
        if p.c.home or p.c.relay:
            assert first_lock is not None and t - first_lock >= 150
        if p.c.error or p.c.relay:
            return first_mv, first_lock, t, p.c.error, p.c.relay
    raise AssertionError(p.c.snapshot())


def simulate():
    rows = []
    for delay, dsr in product((140, 280), (200, 220, "10G")):
        mv = startup_trace(delay, dsr)
        assert probe(mv(-1)) == "away"
        locked = dsr != "10G"
        for phase in range(100):
            first, lock_ms, end, fault, relay = startup(mv, delay, phase / 10)
            row = (delay, dsr, phase / 10, first, lock_ms, end, fault, int(relay))
            assert relay == locked and fault == ("" if locked else "dsr_or_probe"), row
            rows.append(row)
    transitions = sum(bool(row[-1]) and probe(row[3]) in ("unlocked", "invalid") for row in rows)
    assert transitions > 0
    with Path("build/startup.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            ["timer_ms", "dsr_ohm", "phase_ms", "first_mv", "lock_ms", "end_ms", "fault", "k1"]
        )
        writer.writerows(rows)
    print("Guard startup", len(rows), "phases including", transitions, "valid RC transitions")


if __name__ == "__main__":
    simulate()
