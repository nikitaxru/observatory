"""Pure DDW sensor decoding. No GPIO reads, time source or drive authority."""


def delta(angle):
    return (angle + 180) % 360 - 180


def tick_delta(current, previous):
    """Signed displacement of a wrapping 24-bit encoder counter."""
    return ((current - previous + 0x800000) & 0xFFFFFF) - 0x800000


LOCKED = (39, 100, "locked")
AWAY = (890, 980, "away")
PROBE_BANDS = (LOCKED, (760, 865, "unlocked"), AWAY)


def probe(mv):
    for lo, hi, value in PROBE_BANDS:
        if lo <= mv <= hi:
            return value
    return "invalid"


class Dwell:
    """Time starts at the first positive observation, never before it."""

    def __init__(self, required):
        self.required = required
        self.since = None

    def update(self, now, valid):
        if not valid:
            self.since = None
        elif self.since is None:
            self.since = now
        return self.since is not None and now - self.since >= self.required


class Quadrature:
    table = (0, 1, -1, 2, -1, 0, 2, 1, 1, 2, 0, -1, 2, -1, 1, 0)

    def __init__(self, initial):
        self.prev = initial
        self.count = 0
        self.edges_a = self.edges_b = 0
        self.error = False

    def edge(self, state):
        # Monotonic counters retain activity even when +1 and -1 cancel
        # before the next poll. Keep hard IRQ arithmetic within small ints.
        changed = self.prev ^ state
        if changed & 2:
            self.edges_a = (self.edges_a + 1) & 0xFFFFFF
        if changed & 1:
            self.edges_b = (self.edges_b + 1) & 0xFFFFFF
        change = self.table[self.prev * 4 + state]
        self.prev = state
        if change == 2:
            self.error = True
        else:
            self.count = (self.count + change) & 0xFFFFFF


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
