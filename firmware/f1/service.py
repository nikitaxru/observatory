"""Local USB diagnostics. Movement is explicit, timed and uses the site drive limits."""

from firmware.f1.motion import ROT, SHUT, Azimuth, Drive, Heartbeat, Plates

AXES = {"rot": ROT, "shut": SHUT}
DIRECTIONS = {"cw": (ROT, 1), "ccw": (ROT, -1), "open": (SHUT, 1), "close": (SHUT, -1)}
INPUTS = (
    "cw",
    "ccw",
    "open",
    "close",
    "uni",
    "close_input",
    "driver_fault",
    "driver_captured",
    "rot_connected",
)
OUTPUTS = ("user1", "user2", "user3", "user4", "pilot", "buzzer")
# The four direction keys and B5: any of them held stops the bench as it stops the dome.
HELD = 0x1F


class Service:
    def __init__(self, cfg):
        self.cfg = cfg
        self.drive, self.wdi, self.plates = Drive(cfg), Heartbeat(cfg), Plates(cfg)
        self.az = Azimuth(dict(cfg))
        self.clock_on = self.diagnostics = self.probing = self.frozen = False
        self.off_level = self.relays = 0
        self.timeout = self.last = None
        self.readings = None
        self.buttons = None
        self.diag_mv = [None] * 4
        self.pwm_sync = self.inhibited = False

    def stop(self, now, cut=False):
        if cut or self.diagnostics:
            self.drive.cut(now)
        else:
            self.drive.stop()
        self.diagnostics = self.frozen = False

    def command(self, line, now):
        fields = line.strip().lower().split()
        if not fields or fields == ["status"]:
            return self.snapshot()
        if fields == ["help"]:
            return (
                "status, wdi on|off|low|high, drive|signals cw|ccw|open|close PERCENT MS, "
                "freeze low|high, hold, stop, off, clear, plates, inputs, out NAME 0|1, "
                "az quad|single [cw|ccw|idle]"
            )
        if len(fields) == 2 and fields[0] == "wdi" and fields[1] in ("on", "off", "low", "high"):
            if self.frozen and fields[1] == "on":
                return "off_first"
            self.clock_on = fields[1] == "on"
            self.off_level = int(fields[1] == "high")
            if not self.clock_on:
                self.stop(now, cut=True)
            return "ok"
        if fields == ["stop"] or fields == ["off"]:
            self.stop(now, cut=fields[0] == "off")
            return "ok"
        if fields in (["freeze", "low"], ["freeze", "high"]):
            if not self.diagnostics or not self.drive.duty or now >= self.timeout:
                return "signals_required"
            self.clock_on = False
            self.frozen = True
            self.off_level = int(fields[1] == "high")
            return "ok"
        if fields == ["hold"]:
            if (
                self.drive.axis is None
                or self.drive.stopping
                or self.diagnostics
                or now >= self.timeout
            ):
                return "idle_or_stopping"
            self.timeout = now + self.cfg["bench_drive_max_ms"]
            return "ok"
        if fields == ["clear"] and self.drive.axis is None:
            self.drive.error = ""
            return "ok"
        if fields == ["inputs"]:
            return self.input_view()
        if fields == ["plates"]:
            if (
                self.drive.axis is not None
                or now < self.drive.coast_until
                or self.buttons is None
                or self.buttons & HELD
            ):
                return "busy"
            # Without VM the output diodes pull the probe down, and the plates read false.
            if not self.vm_ok():
                return "vm_range"
            self.plates.cancel()
            self.probing = True
            return "pending; read status after two phases"
        if (
            len(fields) == 3
            and fields[0] == "out"
            and fields[1] in OUTPUTS
            and fields[2] in ("0", "1")
        ):
            if self.buttons is None:
                return "mcp_unavailable"
            bit = 1 << OUTPUTS.index(fields[1])
            self.relays = self.relays | bit if fields[2] == "1" else self.relays & ~bit
            return "ok"
        if (
            len(fields) in (2, 3)
            and fields[0] == "az"
            and fields[1] in ("single", "quad")
            and (len(fields) == 2 or fields[2] in ("cw", "ccw", "idle"))
        ):
            if self.drive.axis is not None or now < self.drive.coast_until:
                return "busy"
            self.az.cfg["az_mode"] = fields[1]
            self.az.previous = self.az.edges_a if fields[1] == "single" else self.az.total
            self.az.zero, self.az.count = None, 0
            self.az.direction(
                {"cw": 1, "ccw": -1, "idle": 0}[fields[2] if len(fields) == 3 else "idle"]
            )
            return "ok"
        if len(fields) == 4 and fields[0] in ("drive", "signals") and fields[1] in DIRECTIONS:
            if not self.clock_on or not self.wdi.ready(now) or self.readings is None:
                return "wdi_not_ready"
            axis, direction = DIRECTIONS[fields[1]]
            try:
                duty, duration = int(fields[2]), int(fields[3])
            except ValueError:
                return "invalid"
            vm = self.readings[0]
            diagnostic = fields[0] == "signals"
            if diagnostic and vm >= 2000:
                return "open_all_stop"
            if not diagnostic and (
                not self.vm_ok()
                or self.buttons is None
                or self.buttons & HELD
                or not self.readings[4]
            ):
                return "supply_or_pendant"
            if not 1 <= duration <= self.cfg["bench_drive_max_ms"]:
                return "invalid_duration"
            if not diagnostic and self.drive.hot[axis]:
                return "thermal"
            if not self.drive.start(now, axis, direction, duty):
                return "busy_or_fault"
            self.diagnostics = diagnostic
            self.probing = False
            self.plates.cancel()
            self.timeout = now + duration
            if axis == ROT:
                self.az.direction(direction)
            return "ok"
        return "invalid_command"

    def step(self, now, readings, buttons, encoder, plate_mv, inhibited, diagnostic):
        self.readings, self.buttons, self.inhibited = readings, buttons, inhibited
        if diagnostic is not None:
            channel, mv = diagnostic
            self.diag_mv[channel] = mv
        vm, current, peak, _, valid = readings
        self.az.update(now, *encoder)
        if self.last is not None and now - self.last > self.cfg["loop_limit_ms"]:
            self.stop(now, cut=True)
            self.drive.error = "loop_delay"
            self.clock_on, self.relays = False, 0
            self.plates.cancel()
            self.probing = False
        self.last = now
        self.drive.warm(now, current)
        if self.drive.axis is not None:
            # Signals run with VM removed, so only a powered drive heats its bridge.
            if now >= self.timeout or not self.diagnostics and self.drive.hot[self.drive.axis]:
                self.stop(now, cut=self.diagnostics)
            if self.diagnostics and vm >= 2000:
                self.stop(now, cut=True)
                self.drive.error = "unexpected_vm"
            elif self.diagnostics and not self.frozen:
                self.drive.step(now, (0, 0), (0, 0), self.cfg["vm_min_mv"], self.clock_on)
            elif not self.diagnostics:
                self.drive.step(
                    now,
                    current,
                    peak,
                    vm,
                    self.clock_on
                    and valid
                    and buttons is not None
                    and not buttons & HELD
                    and not inhibited,
                )
        if self.probing:
            if buttons is None or buttons & HELD or self.drive.axis is not None or not self.vm_ok():
                self.plates.cancel()
                self.probing = False
            elif self.plates.update(now, plate_mv):
                self.probing = False
        return self.drive.outputs()

    def vm_ok(self):
        return (
            self.readings is not None
            and self.cfg["vm_min_mv"] <= self.readings[0] <= self.cfg["vm_max_mv"]
        )

    def input_view(self):
        if self.buttons is None:
            return None
        return dict((name, bool(self.buttons & (1 << index))) for index, name in enumerate(INPUTS))

    def snapshot(self):
        vm, currents, peaks, raw, valid = self.readings or (None, None, None, None, False)
        return dict(
            vm_mv=vm,
            current_ma=currents,
            peak_ma=peaks,
            current_uv=raw,
            adc_ok=valid,
            pwm_sync=self.pwm_sync,
            inhibit=self.inhibited,
            wdi_frozen=self.frozen,
            switches=self.input_view(),
            outputs=self.relays,
            drive=self.drive.outputs(),
            fault=self.drive.error,
            tj_c=[round(tj) for tj in self.drive.tj],
            resume_ms=self.drive.resume_ms(),
            wdi=self.clock_on,
            az=self.az.count,
            az_mode=self.az.cfg["az_mode"],
            edges_a=self.az.edges_a,
            edges_b=self.az.edges_b,
            plates=dict(low_mv=self.plates.low, high_mv=self.plates.high, state=self.plates.state),
            diag_mv=dict(zip(("ntc_rot", "ntc_shut", "wd1", "wd2"), self.diag_mv)),
        )
