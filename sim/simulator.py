"""Deterministic electromechanical plant. No serial devices, no network."""

import json

from firmware.control import Core
from firmware.sensors import delta, tick_delta
from firmware.wire import Receiver, frame

SIM = dict(
    ticks=1440,
    north=0,
    off_max_mv=20,
    az_drive_min_mv=70,
    az_max_mv=240,
    sh_max_mv=220,
    sh_idle_min_mv=35,
    sh_idle_max_mv=65,
    load_mv=73,
    tol=0.75,
    dock_width=4,
    min_travel=2000,
    travel_timeout=6500,
    dry_ms=1000,
    stall_ms=850,
    az_timeout=40000,
    brake_ms=500,
)


class Plant:
    def __init__(self):
        self.az = self.position = self.speed = 0.0
        self.override = {}
        self.c = Core(SIM)
        self.slip_deg = 0.0
        self.last_ticks = self.edges = 0
        self.cycle = 0
        self.trace = []
        self.freeze = self.stuck = False
        self.guard_ms = 284  # 280 ms supervisor + 4 ms PhotoMOS
        self.guard_start = 0

    def inputs(self):
        c = self.c
        angle = abs(delta(self.az))
        at = angle <= 1.2
        isolated = c.relay or c.now - self.guard_start < self.guard_ms
        powered = c.relay and c.duty > 0
        load = powered and (self.position < 1 if c.direction > 0 else self.position > 0)
        s = dict(
            dry=True,
            mains=True,
            safe=True,
            j1_ok=True,
            proof=c.relay,
            sh_mv=115 if load else 50 if powered else 0,
            az_mv=98 if c.duty and not c.relay else 0,
            ticks=round((self.az - self.slip_deg) * SIM["ticks"] / 360) & 0xFFFFFF,
            az_ok=True,
            sh_ok=True,
            probe_mv=930 if angle > 3 or isolated else 78,
            index=at,
            opened=at and self.position >= 1,
            closed=at and self.position <= 0,
            bad_encoder=False,
        )
        s.update(self.override)
        s.setdefault("az_repeat_mv", s["az_mv"])
        s.setdefault("sh_floor_mv", s["sh_mv"])
        self.edges = (self.edges + abs(tick_delta(s["ticks"], self.last_ticks))) & 0xFFFFFF
        self.last_ticks = s["ticks"]
        s.setdefault("edges", self.edges)
        return s

    def tick(self, cmd="", good=True):
        c = self.c
        old = (c.mode, c.goal)
        selected = c.relay
        s = self.inputs()
        c.step(20, s, cmd, good)
        if selected and not c.relay:
            self.guard_start = c.now
        if old != (c.mode, c.goal):
            self.trace.append(
                (c.now, c.mode, c.goal, round(self.az, 2), round(self.position, 2), c.error)
            )
        if c.duty:
            assert s["safe"] and s["az_ok"] and s["sh_ok"] and s["j1_ok"]
            assert c.relay == s["proof"]
            if c.relay:
                assert s["index"]
                if not self.stuck:
                    self.position = max(0.0, min(1.0, self.position + c.direction * 0.005))
        demand = 0 if c.relay or self.freeze else c.direction * c.duty * 0.16
        self.speed += 0.4 * (demand - self.speed)
        self.az += self.speed * 0.02
        self.cycle += 1
        return c.snapshot()

    def advance(self, ms, good=True):
        for _ in range(ms // 20):
            self.tick(good=good)
        return self.c.snapshot()

    def action(self, cmd, good=True):
        answer = self.tick(cmd, good)
        if answer["reply"] != "ok":
            raise RuntimeError(str(answer))
        for _ in range(16000):
            status = self.tick(good=good)
            if status["fault"] or not status["busy"]:
                return status
        raise TimeoutError(self.trace[-5:])


class EmulatedPort:
    def __init__(self, plant):
        self.plant = plant
        self.rx = Receiver()

    def write(self, data):
        cmd, permit = self.rx.read(data)
        self.reply = frame(
            json.dumps(
                dict(self.plant.tick(cmd, permit), seq=self.rx.last, session=self.rx.session)
            )
        )
        return len(data)

    def read_until(self, size):
        return self.reply[:size]
