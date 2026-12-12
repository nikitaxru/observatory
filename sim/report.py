"""Offline, self-contained playback of one-second samples. No control endpoints."""

import csv
import json
from pathlib import Path

from .demo import SITE


def samples(name):
    with Path(f"build/{name}.csv").open() as f:
        rows = [
            [
                float(row[key])
                for key in ["mount_deg", "alt_deg", "slit_deg", "dome_deg", "error_deg"]
            ]
            + [int(bool(row["request"])), float(row["beam_radius_m"])]
            for row in csv.DictReader(f)
        ]
    assert len(rows) == 14401
    return rows


def render():
    template = Path(__file__).with_name("tracking.html").read_text()
    runs = dict(
        m1=samples("tracking"), north=samples("north"), radius=SITE["radius"], offset=SITE["offset"]
    )
    Path("build/tracking.html").write_text(
        template.replace("/*SAMPLES*/", json.dumps(runs, separators=(",", ":"), allow_nan=False))
    )


if __name__ == "__main__":
    render()
