"""Offline, self-contained playback of one-second samples. No control endpoints."""

import csv
import json
from pathlib import Path


def render():
    with Path("build/tracking.csv").open() as f:
        rows = [
            [
                float(row[key])
                for key in ["mount_deg", "alt_deg", "slit_deg", "dome_deg", "error_deg"]
            ]
            + [int(bool(row["request"]))]
            for row in csv.DictReader(f)
        ]
    template = Path(__file__).with_name("tracking.html").read_text()
    assert len(rows) == 14401
    Path("build/tracking.html").write_text(
        template.replace("/*SAMPLES*/", json.dumps(rows, separators=(",", ":"), allow_nan=False))
    )


if __name__ == "__main__":
    render()
