"""Travel before an auxiliary checkpoint contradicts the encoder. No motor commands."""

import csv
from functools import lru_cache
from pathlib import Path
from statistics import median

from firmware.sensors import Marks, delta
from sim.recovery import SEARCH

REGULAR = tuple(7.5 + 15 * i for i in range(24))
STAGGERED = tuple(v + (2 if i % 5 == 2 else 0) for i, v in enumerate(REGULAR))
# One directed cycle with 24 distinct ordered pairs of consecutive gaps.
# Device calibration still requires measuring all centres and HOME clearances.
PAIRED = (
    10,
    32.5,
    42.5,
    65,
    77.5,
    85,
    97.5,
    117.5,
    130,
    140,
    147.5,
    167.5,
    185,
    192.5,
    202.5,
    215,
    237.5,
    257.5,
    265,
    282.5,
    292.5,
    310,
    332.5,
    350,
)
STEP = 360 / SEARCH["ticks"]


@lru_cache(maxsize=4)
def field(angles):
    return frozenset(
        i * STEP
        for i in range(SEARCH["ticks"])
        if any(abs(delta(i * STEP - m)) <= 0.55 for m in angles)
    )


def distance(start, direction, slip, angles, identified=False):
    """The actual ring is ahead of the wheel by slip. Ignore all other sensors."""
    monitor = Marks(dict(SEARCH, marks_deg=angles, mark_window_deg=1.5))
    if any(v % STEP for v in (start, slip, *angles)) or direction not in (-1, 1):
        raise ValueError("samples must lie on the model encoder grid")
    active = field(angles)
    monitor.prev = start
    for i in range(SEARCH["ticks"] + 1):
        travel = i * STEP
        estimate = (start + direction * travel) % 360
        actual = (estimate + slip) % 360
        if identified:
            # Idealized successful UID read at the centre. No RF or timing model.
            if actual in angles and abs(delta(estimate - actual)) > monitor.band:
                return travel
        elif monitor.read(estimate, actual in active, i * 20):
            return travel
    return None


def sweep(slip):
    for start in range(0, 360, 15):
        for direction in (-1, 1):
            yield (
                start,
                direction,
                slip,
                distance(start, direction, slip, REGULAR),
                distance(start, direction, slip, STAGGERED),
                distance(start, direction, slip, STAGGERED, True),
                distance(start, direction, slip, PAIRED),
            )


def main():
    with Path("build/checkpoint_sweep.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "slip_deg",
                "staggered_median_deg",
                "staggered_max_deg",
                "paired_median_deg",
                "paired_max_deg",
            ]
        )
        for slip in range(-180, 180):
            if abs(slip) < 3:
                continue
            record = [slip]
            for angles in (STAGGERED, PAIRED):
                samples = [distance(s, d, slip, angles) for s in range(0, 360, 15) for d in (-1, 1)]
                if None in samples:
                    raise AssertionError((slip, angles))
                record.extend([median(samples), max(samples)])
            writer.writerow(record)
    with Path("build/checkpoints.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "wheel_start_deg",
                "direction",
                "slip_deg",
                "uniform_hall_deg",
                "staggered_hall_deg",
                "ideal_uid_deg",
                "paired_hall_deg",
            ]
        )
        for slip in (0, -4, 4, -15, 15, -30, 30):
            rows = list(sweep(slip))
            writer.writerows(rows)
            print(f"slip {slip:+}° (detections/48, median/max travel in degrees)")
            for k, name in enumerate(("uniform", "staggered", "ideal UID", "paired"), start=3):
                hits = [r[k] for r in rows if r[k] is not None]
                print(name, len(hits), (median(hits), max(hits)) if hits else "-")


if __name__ == "__main__":
    main()
