"""Replay four hours of M1 tracking through the unmodified controller, under exposure."""

import csv
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import AltAz, SkyCoord
from astropy.time import Time

from firmware.sensors import delta
from host.sky import Sky, slit
from host.tracking import Tracker

from .demo import SITE
from .simulator import Plant


def replay(out):
    ts = np.arange(4 * 3600 + 1)
    start = Time(datetime(2026, 12, 12, 20, tzinfo=timezone.utc))
    obj = SkyCoord(5.57556 * u.hourangle, 22.01 * u.deg, frame="fk5", equinox="J2000")
    point = obj.transform_to(AltAz(location=Sky(SITE).location, obstime=start + ts * u.s))
    az, alt = point.az.deg, point.alt.deg
    tracker = Tracker(SITE)
    p = Plant()
    p.advance(2000)
    p.action("OPEN")
    p.action("AZ " + str(slit(float(az[0]), float(alt[0]), SITE)))
    errs = []
    moves = 0
    with Path(out).open("w") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["seconds", "mount_deg", "alt_deg", "slit_deg", "dome_deg", "error_deg", "request"]
        )
        for t, a, h in zip(ts, az, alt):
            a, h = float(a), float(h)
            target = slit(a, h, SITE)
            cmd = tracker.update(int(t), a, h, p.c.snapshot(), True)
            if cmd:
                moves += 1
            status = p.tick(cmd or "")
            if cmd and status["reply"] != "ok":
                raise RuntimeError(status)
            # Record physical angle, independently of the encoder-derived report.
            for _ in range(49):
                p.tick(good=None)
                if p.c.error or p.c.shutter != "open":
                    raise RuntimeError(p.trace[-3:])
                errs.append(abs(delta(target - p.az)))
            writer.writerow(
                [t, *[round(v, 4) for v in (a, h, target, p.az % 360, delta(target - p.az))], cmd]
            )
    p.action("CLOSE", False)
    assert p.c.home and p.c.shutter == "closed" and not p.c.error
    print(
        f"M1 {az[0]:.2f} to {az[-1]:.2f} deg; {moves} corrections, physical error max {max(errs):.3f}, p95 {np.percentile(errs, 95):.3f} deg. Closed."
    )
    assert moves > 1 and max(errs) < SITE["slit_tol"]


if __name__ == "__main__":
    replay("build/tracking.csv")
