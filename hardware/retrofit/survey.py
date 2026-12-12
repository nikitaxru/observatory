"""Estimate the DDW Model 4 outline from landmark readings, in mm. Never a drill file."""

from itertools import product
from pathlib import Path

import numpy as np

# Pixel coordinates in the uncropped 4032 x 3024 IMG_3713.JPG (origin at top left).
# The two partly occluded bottom corners are intersections of extrapolated edges.
CORNERS = ((1526, 756), (3202, 755), (3184, 2312), (1512, 2287))
HEADS = ((1622, 844), (3141, 841), (3122, 2253))  # TL TR BR. BL hidden.
TERMINALS = ((3059, 932), (3016, 2058))  # first and last screws of the 12-way strip
CENTRE = np.array([2016, 1512])
FOCAL_PX = 29 * np.hypot(4032, 3024) / np.hypot(36, 24)  # EXIF 35mm equivalent
ROWS = (1969, 2128)
PITCHES = (26.89, 26.64)


def measure_pitch(photo):
    """Optional reproducibility check from the private original, never export its EXIF."""
    import cv2

    grey = cv2.imread(str(photo), cv2.IMREAD_COLOR)
    if grey is None or grey.shape[:2] != (3024, 4032):
        raise ValueError("Expected uncropped, upright 4032 x 3024 JPEG")
    grey = cv2.cvtColor(grey, cv2.COLOR_BGR2GRAY)
    pitches = np.arange(25, 28.001, 0.01)
    values = []
    for x in ROWS:
        signal = grey[1200:1728, x - 2 : x + 3].mean(axis=1)

        def smooth(data, sigma):
            return cv2.GaussianBlur(data[:, None], (1, 0), sigma).ravel()

        signal -= smooth(signal, 10)
        signal /= 1 + np.sqrt(smooth(signal**2, 19))
        power = abs(signal @ np.exp(2j * np.pi * np.arange(len(signal))[:, None] / pitches))
        values.append(round(float(pitches[power.argmax()]), 2))
    return values


def rectify(corners):
    # Project the observed quadrilateral onto a unit square, recovering aspect below.
    matrix, target = [], []
    for (x, y), (u, v) in zip(corners, ((0, 0), (1, 0), (1, 1), (0, 1)), strict=True):
        matrix.extend(((x, y, 1, 0, 0, 0, -x * u, -y * u), (0, 0, 0, x, y, 1, -x * v, -y * v)))
        target.extend((u, v))
    h = np.append(np.linalg.solve(matrix, target), 1).reshape(3, 3)

    def project(points):
        p = np.c_[points, np.ones(len(points))] @ h.T
        return p[:, :2] / p[:, 2:]

    return project


def survey(pitch=np.mean(PITCHES), lead_z=6, head_z=2.5, strip_z=12, corners=CORNERS):
    project = rectify(corners)
    # Pinhole approximation. Lead shoulders sit above the laminate. Locally assume
    # similar x and y scales (near frontal view), not a calibrated lens model.
    mm_per_px = 2.54 / pitch + lead_z / FOCAL_PX
    pic = np.array([[x, 1464] for x in ROWS])
    px_to_unit = [
        np.linalg.norm(project(pic + d) - project(pic - d), axis=1).mean() / 2 for d in np.eye(2)
    ]
    size = mm_per_px / np.array(px_to_unit)

    def on_plane(points, z):
        return project(CENTRE + (points - CENTRE) * (1 - z / (FOCAL_PX * mm_per_px))) * size

    screws = on_plane(HEADS, head_z)
    spacing = np.linalg.norm(np.diff(screws, axis=0), axis=1)
    first, last = on_plane(TERMINALS, strip_z)
    return size, screws, spacing, np.linalg.norm(last - first) / 11


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photo", nargs="?", type=Path)
    args = parser.parse_args()
    measured = measure_pitch(args.photo) if args.photo else PITCHES
    print("PIC lead spacing (px)", measured)
    size, heads, span, pitch = survey(np.mean(measured))
    print("Outline", size.round(2), "visible head centres", heads.round(2))
    print("Mount spans", span.round(2), "terminal spacing", round(pitch, 2))
    samples = []
    for p, z, h, s in product(measured, (3, 10), (1, 4), (10, 16)):
        sz, _, sp, terminal = survey(p, z, h, s)
        samples.append(np.r_[sz, sp, terminal])
    print("Sensitivity only, fixed corners (W H dx dy pitch)")
    print(np.min(samples, axis=0).round(2), np.max(samples, axis=0).round(2))
