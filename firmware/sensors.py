"""Angle and counter arithmetic and a dwell timer. No GPIO reads, time source or drive authority."""


def delta(angle):
    return (angle + 180) % 360 - 180


def tick_delta(current, previous):
    """Signed displacement of a wrapping 24-bit encoder counter."""
    return ((current - previous + 0x800000) & 0xFFFFFF) - 0x800000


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
