"""Follow actual mount pointing, with deadband and bounded forward compensation."""

from firmware.sensors import delta

from .sky import slit


class Tracker:
    def __init__(self, cfg):
        self.cfg = cfg
        self.prev = None
        self.rate = 0.0
        if not 0 < cfg["track_start"] < cfg["slit_tol"] < 90:
            raise ValueError("invalid tracking limits")
        if not 0 <= cfg["lead_s"] <= 60:
            raise ValueError("invalid lead time")

    def update(self, t, az, alt, dome, exposing=False):
        desired = slit(az, alt, self.cfg)
        diff = delta(desired - dome["az"])
        if exposing and abs(diff) > self.cfg["slit_tol"]:
            raise RuntimeError("slit lost")
        if self.prev:
            dt = t - self.prev[0]
            if dt >= 1:
                measured = delta(desired - self.prev[1]) / dt
                self.rate = measured if dt <= 5 and abs(measured) < 0.2 else 0
                self.prev = None
        if self.prev is None:
            self.prev = (t, desired)
        if not dome["busy"] and abs(diff) >= self.cfg["track_start"]:
            limit = self.cfg["track_start"] * 0.6
            ahead = max(-limit, min(limit, self.cfg["lead_s"] * self.rate))
            if ahead * diff < 0:
                ahead = 0
            return "AZ %.5f" % (round(desired + ahead, 5) % 360)
        return None
