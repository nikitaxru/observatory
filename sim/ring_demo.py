"""Closed-loop samples and an independent optical benchmark. No camera access."""

import csv
import math
from pathlib import Path

import cv2
import numpy as np

from firmware.sensors import delta
from host.ring import Decoder, dictionary

RING = dict(
    commissioned=True,
    camera=0,
    count=72,
    width_px=640,
    center_px=319.5,
    pitch_px=168,
    direction=1,
    zero_deg=0,
    threshold_deg=0.45,
    timeout_s=1.5,
)


def view(az, r=RING, seed=0, skip=None):
    # Render a shallow cylindrical scale with perspective, quantisation and noise.
    im = np.full((240, 640), 246, dtype=np.uint8)
    n = r["count"]
    q = (az - r["zero_deg"]) * r["direction"] * n / 360
    for i in range(math.floor(q) - 2, math.floor(q) + 4):
        if i % n == skip:
            continue
        angle = (i - q) * math.tau / n
        perspective = 1 / (1 + 2 * (1 - math.cos(angle)))
        x = round(319.5 + 168 * math.sin(angle) * n / math.tau * perspective - 41.5)
        if x < 0 or x + 84 > 640:
            continue
        y = 78 + int(2 * math.sin(angle))
        im[y : y + 84, x : x + 84] = cv2.aruco.generateImageMarker(dictionary(), i % n, 84)
    noise = np.random.default_rng(seed).normal(0, 4, im.shape)
    return cv2.GaussianBlur(np.clip(im + noise, 0, 255).astype(np.uint8), (3, 3), 0.7)


def sweep():
    cv2.setNumThreads(1)
    reader = Decoder(RING)
    errors = []
    with Path("build/optical.csv").open("w") as f:
        writer = csv.writer(f)
        writer.writerow(["physical_deg", "optical_deg", "error_deg"])
        for i in range(720):
            az = i / 2
            measured = reader.read(view(az, seed=i))
            assert measured is not None, az
            err = delta(measured - az)
            errors.append(abs(err))
            writer.writerow([az, round(measured, 5), round(err, 5)])
    print(
        f"Optical synthetic: {len(errors)} angles, worst {max(errors):.4f} deg, p95 {np.percentile(errors, 95):.4f} deg"
    )
    assert max(errors) < 0.1


if __name__ == "__main__":
    sweep()
