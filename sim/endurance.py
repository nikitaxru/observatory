"""Replay four-hour tracking runs through the production controller under exposure."""

import csv
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time

from firmware.sensors import delta
from host.sky import Sky, beam, catalog
from host.tracking import Tracker

from .demo import SITE
from .simulator import Plant


def replay(name, point, out):
    az, alt = point.az.deg, point.alt.deg
    assert SITE["alt_min"] <= min(alt) <= max(alt) <= SITE["alt_max"]
    positions = [beam(float(a), float(h), SITE) for a, h in zip(az, alt, strict=True)]
    tracker = Tracker(SITE)
    p = Plant()
    p.advance(2000)
    p.action("OPEN")
    p.action("AZ " + str(positions[0][0]))
    start = p.az
    errs = []
    moves = 0
    with Path(out).open("w") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "seconds",
                "mount_deg",
                "alt_deg",
                "slit_deg",
                "dome_deg",
                "error_deg",
                "request",
                "beam_radius_m",
            ]
        )
        for t, (target, radius) in enumerate(positions):
            a, h = float(az[t]), float(alt[t])
            # Record the physical dome angle at the same instant as the sky.
            error = delta(target - p.az)
            errs.append(abs(error))
            final = t == len(positions) - 1
            cmd = None if final else tracker.update(t, a, h, p.c.snapshot(), True)
            writer.writerow(
                [
                    t,
                    *[round(v, 4) for v in (a, h, target, p.az % 360, error)],
                    cmd,
                    round(radius, 5),
                ]
            )
            if final:
                break
            moves += bool(cmd)
            # Sky samples are one second apart. Interpolate along the short arc
            # while stepping the mechanical plant at 20 ms, including PWM coast.
            change = delta(positions[t + 1][0] - target)
            for step in range(1, 51):
                status = p.tick(cmd or "") if step == 1 else p.tick(good=None)
                if step == 1 and cmd and status["reply"] != "ok":
                    raise RuntimeError(status)
                if p.c.error or p.c.shutter != "open":
                    raise RuntimeError(p.trace[-3:])
                if step < 50:
                    errs.append(abs(delta(target + change * step / 50 - p.az)))
    if name == "North":
        assert az[0] < 90 and az[-1] > 270 and max(alt) > 82
        assert -180 < p.az - start < 0 and p.c.checks > 0, p.trace[-3:]
        assert any(b[0] - a[0] > 180 for a, b in zip(positions, positions[1:]))
    state = p.action("CLOSE", False)
    assert state["shutter_confirmed"] and p.c.home and p.c.shutter == "closed" and not p.c.error
    print(
        f"{name} {az[0]:.2f} to {az[-1]:.2f} deg; {moves} corrections, physical error max {max(errs):.3f}, p95 {np.percentile(errs, 95):.3f} deg. Closed."
    )
    assert moves > 1 and max(errs) < SITE["slit_tol"]


def main():
    sky = Sky(SITE)
    start = Time(datetime(2026, 12, 12, 20, tzinfo=timezone.utc))
    frame = sky.horizontal(start + np.arange(4 * 3600 + 1) * u.s)
    m1 = catalog(dict(ra=5.57556, dec=22.01))
    replay("M1", m1.transform_to(frame), "build/tracking.csv")
    # A fixed synthetic star culminating north of the zenith halfway through the run.
    north = SkyCoord(az=0 * u.deg, alt=82.5 * u.deg, frame=sky.horizontal(start + 2 * u.hour))
    replay("North", north.transform_to("fk5").transform_to(frame), "build/north.csv")


if __name__ == "__main__":
    main()
