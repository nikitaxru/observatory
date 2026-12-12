"""Simulate a watchdog reset without rewinding the dome, encoder or shutter."""

import csv
from pathlib import Path

from firmware.control import Core
from firmware.restart import REASON, Ticket
from firmware.sensors import delta
from sim.simulator import SIM, Plant

SEARCH = dict(
    SIM, index_half_deg=1.2, recovery_verified=True, seek_pwm=30, seek_timeout=90000, seek_max_dps=6
)


class RestartPlant(Plant):
    def __init__(self):
        super().__init__()
        self.c = Core(SEARCH)
        self.override["key"] = True
        self.memory = {REASON: 0}
        self.ticket = Ticket(self.memory)
        self.ticket.clear()
        self.shutter_started = False
        self.travel = 0
        self.cut = False
        self.max_search = 0

    def reset(self, reason=1):
        # Only a released selector restarts the physical timer. A watchdog
        # resets the controller clock even when the guard stayed powered.
        self.guard_start = 0 if self.c.relay else self.guard_start - self.c.now
        self.memory[REASON] = reason
        self.ticket = Ticket(self.memory)
        self.c = Core(SEARCH, self.ticket.take(SEARCH["ticks"], reason == 1), reason == 1)
        self.shutter_started = False
        self.travel = 0
        self.cut = True

    def tick(self, cmd="", good=True):
        az = self.az
        previous = self.inputs()
        status = super().tick(cmd, good)
        c = self.c
        self.ticket.save(c)
        if self.cut:
            self.travel += abs(self.az - az)
            if c.relay or (c.duty and c.mode == "travel"):
                assert previous["index"] and abs(self.speed) < 0.001, self.trace
                assert c.direction == -1 and abs(delta(self.az)) <= 1.2
                self.shutter_started = True
            if c.mode in ("seek", "seek_stop"):
                self.max_search = max(self.max_search, c.duty)
                assert not c.relay and not previous["proof"] or c.error
                assert not c.permit and c.duty <= SEARCH["seek_pwm"]
        return status

    def recover(self):
        for _ in range(5100):
            state = self.tick(good=False)
            if state["fault"] or not (state["busy"] or state["recovering"]):
                return state
        raise TimeoutError(self.trace[-6:])


def at(angle, position):
    p = RestartPlant()
    p.advance(2000)
    if position:
        p.action("OPEN")
    if angle:
        p.action("AZ " + str(angle))
    assert not p.c.error, p.trace
    p.position = position
    p.reset()
    return p


def displaced(pos, gap, initial=0):
    """Move the shell relative to the wheel without generating any A/B transitions."""
    p = RestartPlant()
    p.az = initial
    p.advance(2000)
    p.action("OPEN")
    p.action("AZ " + str(pos))
    p.slip_deg += gap
    p.az += gap
    p.tick()
    return p


def slip_sweep():
    """Both approach directions, four starting phases, both signs of encoder slip."""
    errors = []
    with Path("build/wheel-slip.csv").open("w") as f:
        rows = csv.writer(f)
        rows.writerow(["start_deg", "slip_deg", "trigger", "correction_deg", "error_deg", "closed"])
        for direction in (-1, 1):
            for phase in range(4):
                start = (-direction * (45 + phase / 4)) % 360
                for quarters in range(-60, 61):
                    if abs(quarters) < 9:
                        continue
                    gap = quarters / 4
                    p = displaced(start, gap)
                    assert not p.c.needs_review and p.position == 1, p.trace
                    state = p.action("AZ 55" if direction > 0 else "AZ 310")
                    pos = state["position"]
                    assert not state["fault"] and pos["review"] and not state["permit"], p.trace
                    assert state["shutter_confirmed"] and state["shutter"] == "closed", p.trace
                    assert p.position == 0 and not p.c.relay and not p.c.duty, p.trace
                    residual = delta(p.az - state["az"])
                    assert abs(pos["correction_deg"] - gap) <= 0.5 and abs(residual) <= 0.5, p.trace
                    errors.append(abs(residual))
                    rows.writerow(
                        [start, gap, pos["source"], pos["correction_deg"], round(residual, 4), True]
                    )
    print(f"Wheel: {len(errors)} slips detected and closed, max residual {max(errors):.3f} deg")


def sweep():
    rows = []
    for angle in range(360):
        for position in (0, 0.5, 1):
            p = at(angle, position)
            start = p.az
            state = p.recover()
            assert not state["fault"] and state["home"] and not state["protect"], (angle, p.trace)
            assert not p.position and state["shutter"] == "closed" and not p.c.relay
            assert p.shutter_started == bool(position)
            rows.append(
                [
                    angle,
                    position,
                    round(start % 360, 3),
                    round(p.travel, 3),
                    round(delta(p.az), 3),
                    p.max_search,
                    int(p.shutter_started),
                    p.c.now,
                ]
            )
    with Path("build/recovery.csv").open("w") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "target_deg",
                "shutter_0_to_1",
                "actual_deg",
                "travel_deg",
                "final_deg",
                "max_seek_pwm",
                "k1",
                "time_ms",
            ]
        )
        w.writerows(rows)
    print(
        f"Watchdog: {len(rows)} runs, {sum(r[-2] for r in rows)} closures with K1, "
        f"max travel {max(r[3] for r in rows)} deg, worst {max(r[-1] for r in rows)} ms"
    )


if __name__ == "__main__":
    sweep()
    slip_sweep()
