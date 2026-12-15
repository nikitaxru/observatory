"""F1 bridge sequencing, plate probe and azimuth decoding without GPIO dependencies."""

from math import exp, log

from firmware.sensors import tick_delta

ROT, SHUT = 0, 1
# WDI per check phase: a level holds WDI there, None runs the heartbeat.
CHECK_PHASES = (0, None, 0, None, 1, None)


def celsius(mv, cfg):
    """NTC at a BTS tab through 22 kΩ up and 1 kΩ down, B 3430 approximation from the contract."""
    low, high = cfg["ntc_mv"]
    if not low <= mv < high:
        return None
    ohms = 22000 * mv / (cfg["v33_mv"] - mv) - 1000
    return 1 / (1 / 298.15 + log(ohms / 10000) / 3430) - 273.15


class Drive:
    def __init__(self, cfg):
        self.cfg = cfg
        self.axis = None
        self.direction = self.duty = self.target = 0
        self.started = self.updated = self.coast_until = self.calm_at = 0
        self.stopping = False
        self.error = ""
        self.sampled = None
        # The heat before a restart is unknown: take both bridges as just rested and let them cool.
        rested = cfg["tj_rest_c"] - cfg["ambient_c"]
        self.tab = [rested, rested]
        self.tj = [cfg["tj_rest_c"], cfg["tj_rest_c"]]
        self.hot = [True, True]

    def start(self, now, axis, direction, duty):
        if (
            self.axis is not None
            or now < self.coast_until
            or self.error
            or axis not in (ROT, SHUT)
            or direction not in (-1, 1)
            or not 1 <= duty <= 100
        ):
            return False
        self.axis, self.direction, self.target = axis, direction, duty
        self.started = self.updated = self.calm_at = now
        return True

    def warm(self, now, currents):
        cfg = self.cfg
        elapsed = 0 if self.sampled is None else now - self.sampled
        self.sampled = now
        fade = exp(-elapsed / cfg["tab_ms"])
        for axis in (ROT, SHUT):
            watts = currents[axis] * currents[axis] * cfg["bts_mohm"] / 1e9
            rise = watts * cfg["tab_k_per_w"]
            self.tab[axis] = rise + (self.tab[axis] - rise) * fade
            self.tj[axis] = cfg["ambient_c"] + self.tab[axis] + watts * cfg["junction_k_per_w"]
            if self.tj[axis] >= cfg["tj_rest_c"]:
                self.hot[axis] = True
            elif self.tj[axis] <= cfg["tj_resume_c"]:
                self.hot[axis] = False

    def seed(self, axis, celsius):
        # The model keeps its ambient as a floor: cold air must not lend the bridge headroom.
        self.tab[axis] = max(0.0, celsius - self.cfg["ambient_c"])
        self.tj[axis] = self.cfg["ambient_c"] + self.tab[axis]
        self.hot[axis] = self.tj[axis] > self.cfg["tj_resume_c"]

    def resume_ms(self):
        # An idle bridge carries no current, so only the tab keeps the junction warm.
        span = self.cfg["tj_resume_c"] - self.cfg["ambient_c"]
        tab = max([0.0] + [tab for tab, hot in zip(self.tab, self.hot) if hot])
        return round(self.cfg["tab_ms"] * log(tab / span)) if tab > span else 0

    def stop(self):
        self.stopping = self.axis is not None

    def cut(self, now, error=""):
        if self.axis is not None:
            self.coast_until = now + self.cfg["coast_ms"]
        self.axis = None
        self.duty = self.target = 0
        self.stopping = False
        if error:
            self.error = error

    def step(self, now, currents, peaks, vm, allowed):
        if self.axis is None:
            return
        axis = self.axis
        if not allowed:
            return self.cut(now, "drive_inhibited")
        if not self.cfg["vm_min_mv"] <= vm <= self.cfg["vm_max_mv"]:
            return self.cut(now, "vm_range")
        if peaks[axis] >= self.cfg["current_trip_ma"][axis]:
            return self.cut(now, "overcurrent")
        if peaks[1 - axis] >= self.cfg["coast_ma"][1 - axis]:
            return self.cut(now, "inactive_axis_current")
        # Timed from the last sample under the threshold: the overload began somewhere after it.
        # A dip during the soft stop keeps that start, so the cut still lands by overload_cut_ms.
        if peaks[axis] < self.cfg["overload_ma"]:
            if self.error != "overload":
                self.calm_at = now
        elif now - self.calm_at >= self.cfg["overload_cut_ms"]:
            return self.cut(now, "overcurrent")
        elif now - self.calm_at >= self.cfg["overload_stop_ms"]:
            self.stopping = True
            self.error = self.error or "overload"
        if self.stopping and (
            self.duty <= 1 or currents[axis] * self.direction <= self.cfg["coast_ma"][axis]
        ):
            return self.cut(now)
        if now - self.updated < self.cfg["ramp_ms"]:
            return
        self.updated = now
        if self.stopping:
            self.duty = max(1, self.duty - self.cfg["ramp_down"])
        elif peaks[axis] < self.cfg["current_hold_ma"][axis]:
            self.duty = min(self.target, self.duty + self.cfg["ramp_up"])

    def outputs(self):
        result = [0, 0]
        if self.axis is not None:
            result[self.axis] = self.direction * self.duty
        return tuple(result)


class Heartbeat:
    """Advance only after successful sampling, decisions and application of safe outputs."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.started = self.changed = None
        self.level = 0

    def step(self, now, enabled, off_level=0):
        if not enabled:
            self.started = self.changed = None
            self.level = off_level
        elif self.changed is None or now - self.changed >= self.cfg["wdi_half_ms"]:
            if self.started is None:
                self.started = now
            self.changed = now
            self.level ^= 1
        return self.level

    def ready(self, now):
        return self.started is not None and now - self.started >= self.cfg["wdi_prime_ms"]


class Guard:
    """Per-channel watchdog check: with EN low, stop WDI low, then high, and see each WD drop.

    GPIO6 alone would hide a channel stuck permissive, because the other one still cuts.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.wd = [(0, -1), (0, -1)]
        self.fault = ""
        self.passed_at = None
        self.begin(0, 0)

    def begin(self, now, phase):
        self.phase, self.since = phase, now
        self.reached = [None, None]

    def level(self):
        return None if self.phase is None else CHECK_PHASES[self.phase]

    def sample(self, now, channel, mv):
        self.wd[channel] = (mv, now)

    def step(self, now, inhibited):
        if self.phase is None or self.fault:
            return
        hold = self.level() is not None
        early, late = self.cfg["wd_window_ms"]
        for channel, (mv, at) in enumerate(self.wd):
            target = mv <= self.cfg["wd_low_mv"] if hold else mv >= self.cfg["wd_high_mv"]
            if at > self.since and target and self.reached[channel] is None:
                self.reached[channel] = at - self.since
        if hold and self.phase and not inhibited and self.reached.count(None) == 1:
            # GPIO6 must be high from the first WD seen low, or that channel's switch is shorted.
            # The later channel cannot be checked so: the first one has already cut.
            self.fault = "watchdog_switch%d" % (2 - self.reached.index(None))
            return
        if None not in self.reached and inhibited == hold:
            # A drop after a running heartbeat is timed. The boot check only reads the rest level.
            if hold and self.phase and min(self.reached) < early:
                return self.failed(self.reached.index(min(self.reached)))
            # The channel that completes the pair may land past the window.
            if max(self.reached) > late:
                return self.failed(self.reached.index(max(self.reached)))
            if self.phase == len(CHECK_PHASES) - 1:
                self.phase, self.passed_at = None, now
            else:
                self.begin(now, self.phase + 1)
        elif now - self.since > late:
            self.failed(self.reached.index(None) if None in self.reached else None)

    def failed(self, channel):
        self.fault = "watchdog_oe" if channel is None else "watchdog_wd%d" % (channel + 1)


class Plates:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cancel()

    def cancel(self):
        self.phase = 0
        self.started = None
        self.low = self.high = None
        self.state = "invalid"

    def update(self, now, mv):
        if self.started is None:
            self.started = now
        if now - self.started < self.cfg["probe_ms"]:
            return False
        self.started = now
        self.phase ^= 1
        if self.phase:
            self.low = mv
            return False
        self.high = mv
        self.state = "invalid"
        if 0 <= self.low <= self.cfg["probe_max_mv"] and 0 <= self.high <= self.cfg["probe_max_mv"]:
            change = self.high - self.low
            for low, high, result in self.cfg["plate_bands"]:
                if low <= change <= high:
                    self.state = result
                    break
        return True


class Azimuth:
    def __init__(self, cfg):
        self.cfg = cfg
        self.count = self.previous = self.last_edge = self.previous_edges = 0
        self.total = self.edges_a = self.edges_b = 0
        self.zero = None
        self.seek_sign = 0

    def direction(self, sign):
        self.seek_sign = sign

    def update(self, now, total, edges_a, edges_b):
        self.total, self.edges_a, self.edges_b = total, edges_a, edges_b
        single = self.cfg["az_mode"] == "single"
        activity = edges_a if single else (edges_a + edges_b) & 0xFFFFFF
        if activity != self.previous_edges:
            self.last_edge = now
            self.previous_edges = activity
        raw = edges_a if single else total
        moved = tick_delta(raw, self.previous)
        self.previous = raw
        if not moved:
            return
        if single and not self.seek_sign:
            self.zero = None
            return
        self.count += moved * (self.seek_sign if single else self.cfg["az_sign"])

    def anchor(self):
        self.zero = self.count

    def angle(self):
        rev = self.cfg["ticks_per_turn"]
        if self.zero is None or not rev:
            return None
        return ((self.count - self.zero) * 360 / rev + self.cfg["home_az"]) % 360
