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
