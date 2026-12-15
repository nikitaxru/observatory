"""Dome model behind the server tests. It speaks the same frames as the board, not its logic."""

from firmware.sensors import Dwell, delta, tick_delta

LOCKED = (39, 100, "locked")
AWAY = (890, 980, "away")
PROBE_BANDS = (LOCKED, (760, 865, "unlocked"), AWAY)


def probe(mv):
    for lo, hi, value in PROBE_BANDS:
        if lo <= mv <= hi:
            return value
    return "invalid"


class Marks:
    """Single fixed Hall input. Relative check only; never grants HOME or drive."""

    def __init__(self, cfg):
        self.angles = cfg["marks_deg"]
        self.band = cfg["mark_window_deg"]
        guard = cfg["dock_width"] + self.band
        if not (2 <= len(self.angles) <= 90 and 360 / cfg["ticks"] <= self.band < 10):
            raise ValueError("invalid magnetic checkpoints")
        last = None
        for value in self.angles:
            if not guard < value < 360 - guard or (
                last is not None and value - last <= 2 * self.band
            ):
                raise ValueError("overlap or checkpoint inside dock")
            last = value
        self.passes = 0
        self.last_ms = None
        self.reset()

    def reset(self):
        self.prev = 0
        self.visit = None
        self.entered = 0
        self.proved = False
        self.samples = 0
        self.outside = 0

    def read(self, angle, signal, now):
        if signal is None:
            return "marker_input"
        # No mark window includes 0. Keep signed previous offset across 359/0.
        step = delta(angle - self.prev)
        if abs(step) > 2 * self.band:
            return "marker_sampling"
        self.prev = angle
        if self.visit is not None:
            side = angle - self.visit
            if abs(side) > self.band:
                if not self.proved and self.entered * side < 0:
                    return "marker_missing"
                self.visit = None
                self.samples = 0
        if self.visit is None:
            for mark in self.angles:
                if abs(angle - mark) <= self.band:
                    self.visit = mark
                    self.entered = angle - step - mark
                    self.proved = False
                    break
        if self.visit is None:
            self.outside = self.outside + 1 if signal else 0
            if self.outside >= 2:
                return "marker_unexpected"
        else:
            self.outside = 0
            self.samples = self.samples + 1 if signal else 0
            if self.samples >= 2 and not self.proved:
                self.proved = True
                self.last_ms = now
                self.passes += 1
        return ""


class Core:
    """Sole owner of movement state. No I/O. One sample per step, all time in ms."""

    def __init__(self, cfg, hint=None, watchdog=False):
        self.c = cfg
        self.rev = cfg["ticks"]
        if not (
            180 <= self.rev <= 100000
            and 0 <= cfg["north"] < 360
            and 180 / self.rev <= cfg["tol"] < cfg["dock_width"] < 30
            and 0 < cfg["off_max_mv"] < cfg["az_drive_min_mv"] < cfg["az_max_mv"] < 3000
            and cfg["off_max_mv"]
            < cfg["sh_idle_min_mv"]
            < cfg["sh_idle_max_mv"]
            < cfg["load_mv"]
            < cfg["sh_max_mv"]
            < 3000
            and 0 < cfg["min_travel"] < cfg["travel_timeout"] <= 250000
            and 1000 <= cfg["dry_ms"] <= 3600000
            and 250 <= cfg["brake_ms"] < 5000
            and 100 <= cfg["stall_ms"] <= 3000
            and cfg["stall_ms"] < cfg["az_timeout"] <= 250000
        ):
            raise ValueError("invalid calibration")
        self.enabled = cfg.get("recovery_verified") is True
        if self.enabled and not (
            type(self.rev) is int
            and type(cfg["seek_pwm"]) is int
            and 0 < cfg["seek_pwm"] <= 45
            and cfg["stall_ms"] < cfg["seek_timeout"] <= 240000
            and 0 < cfg["seek_max_dps"] <= 20
        ):
            raise ValueError("invalid search calibration")
        half = cfg.get("index_half_deg")
        if half is not None and not 180 / self.rev <= half < cfg["dock_width"]:
            raise ValueError("invalid measured INDEX half width")
        self.half_ticks = half * self.rev / 360 if half is not None else None
        self.index_level = False
        self.approach = 0
        self.edge_zero = None
        self.edge_margin = self.origin_margin = 0
        self.marks = Marks(cfg) if cfg.get("marks_deg") is not None else None
        self.mark_active = False
        if self.marks and not self.enabled:
            raise ValueError("checkpoints require independent guard and verified recovery")
        self.hint = hint
        self.recovering = self.enabled and watchdog and type(hint) is int and 0 <= hint < self.rev
        self.watchdog = watchdog
        self.qualified = False
        self.confirmed = False
        self.dock_hold = Dwell(150)
        self.closed_hold = Dwell(350)
        self.outside_hold = Dwell(150)
        self.dry_hold = Dwell(cfg["dry_ms"])
        self.probe_acquired = False
        self.startup_deadline = None
        self.attempts = 0
        self.mode, self.error, self.shutter = "boot", "", "unknown"
        self.finishing_shutter = False
        self.self_test = "pending"
        self.boot_samples = 0
        self.isolated_since = None
        self.isolated_samples = 0
        self.now = self.since = self.last_tick = self.still = self.relay_since = 0
        self.zero = self.prev = self.prev_edges = None
        self.count = self.lease = 0
        self.goal = self.target = None
        self.closing = self.home = self.relay = False
        self.duty = self.direction = self.motion = self.low = 0
        self.answer = ""
        self.az = None
        self.permit = False
        self.needs_review = False
        self.source = "watchdog" if self.recovering else "startup"
        self.correction = self.prior_zero = None
        self.checks = self.cross_side = 0
        self.last_reference = self.previous_offset = None
        self.saw_index = False
        self.endpoint = None
        self.endpoint_since = 0
        self.endpoint_stable = False

    def dock_proven(self, s, reading):
        return (
            not self.relay
            and not s["proof"]
            and s["index"]
            and reading == "locked"
            and not s.get("selector_edge")
            and not s.get("index_gap")
        )

    def sample_endpoint(self, s, reading):
        # A powered motor and its sensor cannot prove a passive dock. Start
        # the dwell again after K1 has physically returned to measurement.
        end = None
        if self.dock_proven(s, reading):
            end = "closed" if s["closed"] else "open" if s["opened"] else None
        if end != self.endpoint:
            self.endpoint = end
            self.endpoint_since = self.now
        self.endpoint_stable = end is not None and self.now - self.endpoint_since >= 150

    def sample_index(self, s, reading, change, edges):
        """Latch the actual leading edge once, including during the coast to rest."""
        if self.duty and not self.relay:
            self.approach = self.direction
        elif self.relay or self.now - self.still >= self.c["brake_ms"]:
            self.approach = 0
        if not s["index"] or s.get("index_gap"):
            self.edge_zero = None
        elif (
            not self.index_level
            and self.half_ticks is not None
            and self.approach
            and self.approach * change == edges
            and reading == "locked"
            and not s["proof"]
        ):
            # As in host.survey, the transition lies between the two polls.
            # Round only the final centre to preserve integer watchdog ticks.
            self.edge_zero = self.count + self.approach * round(self.half_ticks - edges / 2)
            self.edge_margin = (edges + 1) * 180 / self.rev
        self.index_level = bool(s["index"])

    def anchor(self):
        """Only a verified physical dock may establish the origin."""
        origin = self.count if self.edge_zero is None else self.edge_zero
        self.origin_margin = (
            self.edge_margin if self.edge_zero is not None else self.c.get("index_half_deg") or 0
        )
        if self.prior_zero is not None:
            self.correction = delta((self.prior_zero - origin) * 360 / self.rev)
            self.prior_zero = None
        if self.marks:
            self.marks.reset()
        self.zero = origin
        self.az = (self.c["north"] + (self.count - origin) * 360 / self.rev) % 360
        self.cross_side = 0
        self.previous_offset = 0
        self.last_reference = self.now

    def calibrate(self, reason):
        # The previous count is a direction hint, never proof of position.
        if (
            not self.enabled
            or not self.qualified
            or self.zero is None
            or self.recovering
            or self.relay
        ):
            return False
        self.prior_zero = self.zero
        self.hint = (self.count - self.zero) % self.rev
        if reason in ("missed_reference", "missed_home") and self.direction:
            # Just passed the nominal azimuth without a marker. Keep approaching
            # in the measured direction instead of reversing for a near-full turn.
            self.hint = self.rev - 1 if self.direction > 0 else 1
        self.zero = self.az = self.correction = None
        self.goal, self.shutter = "close", "unknown"
        self.source = reason
        self.recovering = self.closing = True
        self.needs_review = True
        self._reset_weather()
        self.home = self.qualified = False
        self.boot_samples = 0
        self.dock_hold.update(self.now, False)
        self.outside_hold.update(self.now, False)
        self.confirmed = self.closed_hold.update(self.now, False)
        self.still = self.now
        self.state("boot")
        return True

    def reference_check(self, s, reading):
        # The marker can be shorter than the 150 ms dock qualification.
        # Detect a complete traversal separately from permission to use K1.
        offset = delta(self.az - self.c["north"])
        width = self.c["dock_width"]
        seen = bool(s["index"] and reading == "locked")
        if seen:
            if abs(offset) > width:
                return "index_disagreement"
            if not self.saw_index:
                if self.edge_zero is not None:
                    correction = delta((self.zero - self.edge_zero) * 360 / self.rev)
                    limit = self.origin_margin + max(self.edge_margin, self.c["tol"])
                    if abs(correction) > limit:
                        return "index_disagreement"
                self.checks += 1
            self.last_reference = self.now
            self.cross_side = 0
        elif abs(offset) <= width:
            if self.previous_offset is not None and abs(self.previous_offset) > width:
                self.cross_side = 1 if self.previous_offset > 0 else -1
        else:
            if self.cross_side * offset < 0 or (
                self.previous_offset is not None
                and abs(self.previous_offset) > width
                and self.previous_offset * offset < 0
                and abs(offset - self.previous_offset) < 180
            ):
                return "missed_reference"
            self.cross_side = 0
        self.previous_offset = offset
        self.saw_index = seen
        return ""

    def state(self, mode):
        self.finishing_shutter = self.mode == "verify" and mode == "settle"
        self.mode = mode
        self.since = self.now
        self.duty = 0

    def fail(self, why):
        if self.self_test == "pending":
            self.self_test = "failed"
        if not self.error:
            self.error = why
        self.goal = None
        self.relay = False
        self.permit = False
        self.state("fault")

    def stop(self):
        self.goal = None
        # An idle STOP must not create motion or restart the settling timer.
        if self.mode not in ("idle", "settle"):
            self.state("brake" if self.relay else "settle")

    def command(self, cmd):
        if cmd == "DRIFT":
            if self.needs_review or self.closing or self.mode != "idle":
                return "busy"
            if self.calibrate("optical_drift"):
                return "ok"
            return "cannot_calibrate"
        if cmd == "STOP":
            if self.closing:
                return "protecting"
            self.stop()
            return "ok"
        if cmd == "CLOSE":
            if not self.closing:
                self.protect()
            return "ok"
        if self.closing or self.mode != "idle" or self.goal:
            return "busy"
        if cmd == "ACK":
            if self.marks and self.mark_active:
                return "marker_stuck"
            if (
                not self.needs_review
                or not self.home
                or self.shutter != "closed"
                or not self.confirmed
            ):
                return "local_check_required"
            self.needs_review = False
            self._reset_weather()
            return "ok"
        if cmd == "CAL":
            if self.needs_review:
                return "review_required"
            return "ok" if self.calibrate("manual") else "cannot_calibrate"
        if not self.permit and cmd != "HOME":
            return "unsafe"
        self.attempts = 0
        if cmd == "OPEN":
            if self.shutter == "open":
                return "ok"
            if not self.home or self.shutter != "closed":
                return "dock_first"
            self.goal = "open"
        elif cmd == "HOME":
            self.goal = "home"
        elif cmd.startswith("AZ "):
            try:
                value = float(cmd[3:])
            except ValueError:
                return "invalid"
            if not 0 <= value < 360:
                return "invalid"
            if self.shutter not in ("closed", "open"):
                return "unknown_shutter"
            self.target = value
            self.goal = "rotate"
        else:
            return "invalid"
        return "ok"

    def protect(self):
        self.attempts = 0
        self.closing = True
        if self.mode not in ("idle", "boot", "verify", "brake", "settle"):
            self.stop()
        self.goal = "close"

    def snapshot(self):
        busy = bool(self.goal or self.mode != "idle" or self.recovering)
        confirmed = bool(
            not busy
            and not self.error
            and self.home
            and self.endpoint_stable
            and self.endpoint == self.shutter
            and not self.duty
            and not self.relay
        )
        reported = "unknown" if self.error else self.shutter
        if self.finishing_shutter and reported in ("open", "closed"):
            reported = "opening" if reported == "open" else "closing"
        if reported == "closed" and not confirmed:
            reported = "closing" if self.closing or self.recovering else "unknown"
        return dict(
            mode=self.mode,
            self_test=self.self_test,
            fault=self.error,
            shutter=reported,
            shutter_confirmed=confirmed,
            az=self.az,
            home=self.home,
            protect=self.closing or self.recovering,
            permit=self.permit,
            busy=busy,
            reply=self.answer,
            recovering=self.recovering,
            position=dict(
                available=self.enabled,
                source=self.source,
                review=self.needs_review,
                correction_deg=self.correction,
                checks=self.checks,
                magnetic=None
                if not self.marks
                else dict(
                    active=self.mark_active,
                    passes=self.marks.passes,
                    last_ms=self.marks.last_ms,
                    age_ms=None if self.marks.last_ms is None else self.now - self.marks.last_ms,
                ),
                age_ms=None if self.last_reference is None else self.now - self.last_reference,
                state="fault"
                if self.error
                else "search"
                if self.recovering
                else "unknown"
                if self.az is None
                else "home"
                if self.home
                else "estimated",
            ),
        )

    def step(self, ms, s, cmd="", weather=None):
        self.now += ms
        now = self.now
        age = now - self.since
        self.answer = ""
        if self.error:
            return
        if self.mode == "boot" and cmd == "CLOSE":
            self.answer = "ok"
            cmd = ""
        if self.recovering and cmd:
            self.answer = "ok" if cmd == "CLOSE" else "protecting"
            cmd = ""
        reading = self._check_inputs(ms, s)
        if reading is None:
            return
        if self.mode in ("seek", "seek_stop"):
            return self.seek(s, reading)
        if not self._update_reference(s, reading, age):
            return
        if self.mode == "boot":
            return self._boot(s, reading, age)
        if self.recovering and not self.closing and not self._finish_recovery(s, age):
            return
        if cmd == "DRIFT":
            self.answer = self.command(cmd)
            if self.mode == "boot":
                return
            cmd = ""
        self._update_weather(s, weather)
        if cmd:
            self.answer = self.command(cmd)
            if self.mode == "boot":
                return
        # Commands, including STOP, can change mode before the next physical sample.
        age = now - self.since
        if self.mode == "settle":
            if age > 5000:
                return self.fail("coasting")
            if age >= self.c["brake_ms"] and now - self.still >= self.c["brake_ms"]:
                self.state("idle")
            return
        if self.mode == "rotate":
            return self._rotate(s, reading, age)
        if self.mode in ("engage", "travel", "brake", "verify"):
            return self._shutter(ms, s, reading, age)
        if self.mode == "idle":
            return self._start_goal(s, reading)
        self.fail("invalid_mode")

    def _check_inputs(self, ms, s):
        """Validate the previous output cycle before processing a new command."""
        now = self.now
        if not 0 <= ms <= 200:
            return self.fail("loop_timeout")
        if not s.get("j1_ok"):
            return self.fail("j1_power")
        if not s["safe"] or not s["az_ok"] or not s["sh_ok"]:
            return self.fail("inhibit")
        if self.enabled and not s.get("key"):
            return self.fail("key_inhibit")
        if s["bad_encoder"]:
            return self.fail("quadrature")
        if s["opened"] and s["closed"]:
            return self.fail("contradictory_limits")
        if s["az_mv"] >= self.c["az_max_mv"] or s["sh_mv"] >= self.c["sh_max_mv"]:
            return self.fail("overcurrent")
        # An enabled bridge must never mask activity on its inactive peer.
        if self.duty:
            inactive = s["az_mv"] if self.relay else s["sh_mv"]
            if inactive > self.c["off_max_mv"]:
                return self.fail("inactive_bridge_current")
            if not self.relay and s["az_repeat_mv"] < self.c["az_drive_min_mv"]:
                return self.fail("lost_az_current")
        elif max(s["az_mv"], s["sh_mv"]) > self.c["off_max_mv"]:
            return self.fail("current_while_off")
        change = edges = 0
        if self.prev is not None:
            change = tick_delta(s["ticks"], self.prev)
            edges = tick_delta(s["edges"], self.prev_edges)
            if edges < abs(change) or (edges - change) & 1:
                return self.fail("quadrature")
            if edges:
                self.still = self.last_tick = now
                if self.relay or self.mode in ("engage", "verify"):
                    return self.fail("rotation_during_shutter")
                if (
                    self.mode in ("rotate", "seek", "seek_stop")
                    and change * self.direction != edges
                ):
                    return self.fail("wrong_direction")
                if self.mode == "idle":
                    return self.fail("uncommanded_motion")
                self.count += change
        self.prev = s["ticks"]
        self.prev_edges = s["edges"]
        if self.zero is not None:
            self.az = (self.c["north"] + (self.count - self.zero) * 360 / self.rev) % 360

        if self.relay != s["proof"]:
            if now - self.relay_since > 500 or self.duty:
                return self.fail("selector")
        else:
            self.relay_since = now
        reading = probe(s["probe_mv"])
        if self.mode == "travel" and reading != "away":
            return self.fail("probe_coupling")
        self.sample_index(s, reading, change, edges)
        self.sample_endpoint(s, reading)
        # Check the sample taken while PWM was still high. A brake or a CLOSE
        # command must not erase evidence of a false terminal indication.
        if self.mode == "travel" and (s["opened"] if self.direction > 0 else s["closed"]):
            if s["sh_mv"] >= self.c["load_mv"]:
                return self.fail("endpoint_under_load")
            if not (
                self.c["sh_idle_min_mv"]
                <= s["sh_floor_mv"]
                <= s["sh_mv"]
                <= self.c["sh_idle_max_mv"]
            ):
                return self.fail("endpoint_current_invalid")
        return reading

    def _update_reference(self, s, reading, age):
        """A rejected sample owns the cycle, including during a recovery transition."""
        now = self.now
        sensing = not self.relay and not s["proof"] and self.mode not in ("brake", "verify")
        if self.mode == "boot" and (self.duty or self.relay or self.permit):
            return self.fail("unexpected_output")
        if self.home and self.mode == "idle":
            if s["proof"] or s.get("selector_edge"):
                return self.fail("selector")
            if not self.dock_proven(s, reading):
                return self.fail("dock_lost")
        if (
            self.self_test == "pending"
            and not self.probe_acquired
            and not self._startup_probe(s, reading, sensing)
        ):
            return
        if sensing and reading in ("unlocked", "invalid"):
            # A slider edge crosses the invalid voltages for ~2 ms. Remove drive
            # immediately. Interlock is re-evaluated at rest before any restart.
            if self.mode == "rotate":
                self.state("settle")
                self.home = self.dock_hold.update(now, False)
                # Skip position inference for this edge. Still consume STOP,
                # CLOSE and any revocation in this very sample. In settle no
                # new drive is allowed and the brake timer starts at zero.
                return True
            if self.mode != "settle" or age >= 50:
                return self.fail("dsr_or_probe")
        self.home = self.dock_hold.update(now, sensing and self.dock_proven(s, reading))
        if self.marks:
            self.mark_active = s.get("mark")
        if self.az is not None and sensing and not self.recovering:
            issue = self.reference_check(s, reading)
            if not issue and self.marks and not self.needs_review:
                issue = self.marks.read((self.az - self.c["north"]) % 360, self.mark_active, now)
            if issue:
                if self.calibrate(issue):
                    return
                return self.fail(issue)
        self.confirmed = self.closed_hold.update(now, self.home and s["closed"] and not self.duty)
        if self.confirmed and now - self.still >= self.c["brake_ms"]:
            self.qualified = True
        return True

    def _startup_probe(self, s, reading, sensing):
        # With K1 off, Guard can reconnect a docked J8 during POST. The RC
        # crosses the unlocked band on the way down. Accept only one brief
        # transition ending in a locked dock, with no motion or lost proof.
        if self.startup_deadline is None:
            if not sensing or reading == "away":
                return True
            if reading == "locked":
                self.probe_acquired = True
                return True
            self.startup_deadline = self.now + 50
        if (
            self.now > self.startup_deadline
            or (self.still and self.now == self.still)
            or not sensing
            or not s["index"]
            or s.get("index_gap")
            or s.get("selector_edge")
        ):
            return self.fail("dsr_or_probe")
        if reading == "locked":
            self.probe_acquired = True
            return True
        if not LOCKED[1] < s["probe_mv"] < AWAY[0]:
            return self.fail("dsr_or_probe")
        self.boot_samples = 0
        self.outside_hold.update(self.now, False)
        return False

    def _boot(self, s, reading, age):
        now = self.now
        # Only observe. Never pulse a motor or K1 to diagnose an installed board.
        quiet = not s["proof"] and not s.get("selector_edge") and not s.get("index_gap")
        self.boot_samples = self.boot_samples + 1 if quiet else 0
        outside = self.outside_hold.update(now, quiet and not s["index"])
        if age > max(2000, self.c["brake_ms"] + 1500):
            return self.fail("manual_home_required")
        if now - self.still < max(500, self.c["brake_ms"]) or s["proof"] or self.boot_samples < 5:
            return
        if self.enabled and self.watchdog and not self.recovering and not self.qualified:
            # A closed dock can obtain fresh proof without moving. Wait for
            # the full post-dock dwell; an absent ticket never permits search.
            if s["index"] and s["closed"]:
                return
            return self.fail("no_ticket")
        if self.home:
            if self.endpoint and not self.endpoint_stable:
                return
            self.self_test = "passed"
            self.anchor()
            self.shutter = "closed" if s["closed"] else "open" if s["opened"] else "unknown"
            self.state("idle")
            if self.shutter != "closed" or self.recovering:
                self.protect()
        elif self.recovering and outside:
            self.edge_zero = None
            if s["opened"] or s["closed"]:
                return self.fail("endpoint_away")
            self.self_test = "passed"
            self.closing = True
            self.goal = "close"
            self.direction = 1 if self.hint > self.rev // 2 else -1
            self.search_start = self.speed_start = self.now
            self.speed_count = self.count
            self.start_count = self.count
            self.last_tick = self.now
            self.contact = self.count if reading == "locked" else None
            self.pauses = 0
            self.found = False
            self.state("seek")
        return

    def _finish_recovery(self, s, age):
        now = self.now
        if self.mode == "idle" and self.qualified and self.confirmed and self.home and s["closed"]:
            self.recovering = False
            if self.source == "manual":
                self.needs_review = False
            self._reset_weather()
        elif self.mode == "idle" and now - self.since > 2000:
            return self.fail("endpoint_unconfirmed")
        else:
            if (
                self.mode == "settle"
                and age >= self.c["brake_ms"]
                and now - self.still >= self.c["brake_ms"]
            ):
                self.state("idle")
            return
        return True

    def _reset_weather(self):
        self.lease = 0
        self.permit = self.dry_hold.update(self.now, False)

    def _update_weather(self, s, weather):
        now = self.now
        # A late heartbeat cannot erase a lapse between two controller samples.
        expired = self.lease != 0 and now >= self.lease
        if weather is not None:
            self.lease = now + 2500 if weather is True else 0
        good = bool(
            not expired
            and now < self.lease
            and not s.get("weather_edge")
            and s["dry"]
            and s["mains"]
            and not self.recovering
            and not self.needs_review
            and (not self.enabled or self.qualified)
        )
        self.permit = self.dry_hold.update(now, good) and not self.closing
        if (
            not good
            and not self.closing
            and (self.shutter != "closed" or not self.home or self.goal)
        ):
            self.protect()

    def _rotate(self, s, reading, age):
        now = self.now
        if s["index"] and reading == "away":
            return self.fail("no_contact")
        if age > self.c["az_timeout"] or abs(self.count - self.start_count) > self.rev + 5:
            return self.fail("az_timeout")
        if now - self.last_tick > self.c["stall_ms"]:
            return self.fail("no_ticks")
        distance = self.remaining - abs(self.count - self.start_count) * 360 / self.rev
        docking = self.goal != "rotate"
        if docking and distance < -self.c["dock_width"]:
            if self.calibrate("missed_home"):
                return
            return self.fail("missed_home")
        if (docking and s["index"] and reading == "locked") or (
            not docking and distance <= self.c["tol"]
        ):
            self.state("settle")
            return
        self.duty = min(100 if distance > 12 else 45, 30 + age // 20)
        return

    def _shutter(self, ms, s, reading, age):
        now = self.now
        if self.mode == "engage":
            if not s["index"]:
                return self.fail("dock_lost")
            if age > 500:
                return self.fail(
                    "probe_coupling" if s["proof"] and reading != "away" else "selector"
                )
            # A single late or bouncing AUX edge is insufficient. The J8
            # divider must also return to its independent unloaded voltage.
            if not s["proof"] or reading != "away" or s.get("selector_edge"):
                self.isolated_since = None
                self.isolated_samples = 0
                return
            if self.isolated_since is None:
                self.isolated_since = now
            self.isolated_samples += 1
            if age >= 250 and self.isolated_samples >= 3 and now - self.isolated_since >= 100:
                self.low = self.motion = 0
                self.state("travel")
                self.duty = 100
            return
        if self.mode == "travel":
            if not s["index"] or not s["proof"]:
                return self.fail("dock_lost")
            if age > self.c["travel_timeout"]:
                return self.fail("shutter_timeout")
            if s["sh_floor_mv"] >= self.c["load_mv"]:
                self.motion += ms
                self.low = 0
            else:
                self.low += ms
            done = s["opened"] if self.direction > 0 else s["closed"]
            if done:
                self.state("brake")
            elif self.low >= (500 if self.motion == 0 else 150):
                return self.fail("lost_shutter_current")
            return
        if self.mode == "brake":
            if age >= 300:
                self.relay = False
                self.relay_since = now
                self.state("verify")
            return
        if self.mode == "verify":
            if age > 1000:
                return self.fail("endpoint_unconfirmed")
            if age >= 300 and not s["proof"] and s["index"] and reading == "locked":
                if (self.goal == "close" and self.direction > 0) or self.goal is None:
                    self.shutter = "open" if s["opened"] else "closed" if s["closed"] else "unknown"
                else:
                    wanted = "open" if self.direction > 0 else "closed"
                    if not self.endpoint_stable or self.endpoint != wanted:
                        return
                    if self.motion < self.required_motion:
                        return self.fail("early_limit")
                    self.shutter = wanted
                    self.goal = None
                    self.closing = False
                self.state("settle")
            return

    def _start_goal(self, s, reading):
        now = self.now
        if self.home:
            if (
                self.shutter == "closed"
                and not s["closed"]
                or self.shutter == "open"
                and not s["opened"]
            ):
                return self.fail("endpoint_disagreement")
        if not self.goal:
            return
        if self.goal == "rotate" or not self.home:
            if self.goal == "open":
                return self.fail("not_home")
            target = self.target if self.goal == "rotate" else self.c["north"]
            diff = delta(target - self.az)
            if self.goal == "rotate" and abs(diff) <= self.c["tol"]:
                self.goal = None
                return
            if s["index"] and reading != "locked":
                return self.fail("no_contact")
            if s["proof"]:
                return self.fail("selector")
            if self.goal != "rotate" and abs(diff) < self.c["tol"]:
                if self.calibrate("missing_index"):
                    return
                return self.fail("missing_index")
            self.attempts += 1
            if self.attempts > 3:
                return self.fail("az_not_converging")
            self.direction = 1 if diff >= 0 else -1
            self.remaining, self.start_count = abs(diff), self.count
            self.last_tick = now
            self.state("rotate")
            return
        self.anchor()
        if self.goal == "home" or self.goal == "close" and s["closed"]:
            self.shutter = "closed" if s["closed"] else "open" if s["opened"] else "unknown"
            self.goal = None
            self.closing = False
            return
        if self.goal == "close" and self.shutter == "closed":
            return self.fail("missing_closed")
        self.required_motion = self.c["min_travel"] if self.shutter != "unknown" else 0
        self.direction = 1 if self.goal == "open" else -1
        self.shutter = "opening" if self.direction > 0 else "closing"
        self.relay = True
        self.relay_since = now
        self.isolated_since = None
        self.isolated_samples = 0
        self.state("engage")

    def seek(self, s, reading):
        """One bounded approach, with K1 on its measurement throws throughout."""
        elapsed = self.now - self.search_start
        moved = abs(self.count - self.start_count)
        if self.relay or s["proof"]:
            return self.fail("selector")
        if elapsed >= self.c["seek_timeout"] or moved >= self.rev:
            return self.fail("search_limit")
        window = self.now - self.speed_start
        if (
            abs(self.count - self.speed_count)
            > 1 + self.rev * self.c["seek_max_dps"] * window / 360000
        ):
            return self.fail("search_speed")
        if window >= 250:
            self.speed_start, self.speed_count = self.now, self.count
        if s["index"] and reading == "away":
            return self.fail("no_contact")
        if not s["index"] and (s["opened"] or s["closed"]):
            return self.fail("endpoint_away")
        if reading == "locked" and self.contact is None:
            self.contact = self.count
        if self.contact is not None:
            if reading == "away":
                return self.fail("contact_lost")
            if abs(self.count - self.contact) * 360 > 2 * self.rev * self.c["dock_width"]:
                return self.fail("missing_index")
        if self.mode == "seek":
            if self.now - self.last_tick > self.c["stall_ms"]:
                return self.fail("no_ticks")
            if s["index"] or reading in ("invalid", "unlocked"):
                self.found = bool(s["index"])
                self.state("seek_stop")
                self.dock_hold.update(self.now, False)
                return
            self.duty = self.c["seek_pwm"]
            return

        # Cut drive immediately on the first suspect sample. A crossing of
        # the RC transition band must resolve at rest and cannot reset the budget.
        stationary = self.now - self.still >= self.c["brake_ms"]
        age = self.now - self.since
        if reading not in ("away", "locked") and age >= 50:
            return self.fail("dsr_or_probe")
        contact = self.dock_proven(s, reading)
        stable = self.dock_hold.update(self.now, contact)
        if contact:
            self.found = True
        if age < self.c["brake_ms"] or not stationary:
            return
        if self.found:
            if not contact:
                return self.fail("dock_lost")
            if not stable:
                return
            self.home = True
            self.anchor()
            self.state("idle")
            return
        if reading != "locked" or self.pauses:
            return self.fail("unstable_contact")
        self.pauses += 1
        self.last_tick = self.now
        self.state("seek")
