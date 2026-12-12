"""Optional fixed camera reading an absolute scale on the moving dome itself."""

import argparse
import json
import math
import threading
import time
from pathlib import Path

from firmware.sensors import delta

from .links import number


def validate_ring(r, slit_tol, track_start):
    if not r or r.get("commissioned") is not True:
        raise ValueError("uncommissioned optical ring")
    if not (
        type(r["camera"]) is int
        and 0 <= r["camera"] < 64
        and type(r["count"]) is int
        and 12 <= r["count"] <= 250
        and r["direction"] in (-1, 1)
        and type(r["direction"]) is int
        and 0 <= number(r["zero_deg"]) < 360
        and 0 < number(r["threshold_deg"]) < slit_tol - track_start
        and 0.3 <= number(r["timeout_s"]) <= 5
        and 64 <= number(r["pitch_px"]) < number(r["center_px"])
        and r["center_px"] + r["pitch_px"] < number(r["width_px"])
    ):
        raise ValueError("invalid optical ring geometry, tolerance or timeout")


def dictionary():
    import cv2

    return cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)


class Decoder:
    def __init__(self, cfg):
        import cv2

        self.r = cfg
        self.detector = cv2.aruco.ArucoDetector(dictionary())

    def read(self, image):
        r = self.r
        if image is None or image.shape[1] != r["width_px"]:
            return None
        corners, ids, _ = self.detector.detectMarkers(image)
        if ids is None or len(ids) < 2:
            return None
        marks = []
        x0 = r["center_px"]
        pitch = r["pitch_px"]
        for quad, code in zip(corners, ids.flatten()):
            pts = quad.reshape(4, 2)
            x, y = map(float, pts.mean(axis=0))
            if abs(x - x0) > 1.25 * pitch:
                continue
            w = float(pts[1, 0] - pts[0, 0])
            h = float(pts[3, 1] - pts[0, 1])
            if (
                int(code) >= r["count"]
                or min(w, h) < 24
                or max(w, h) > 0.9 * pitch
                or not 0.75 < w / h < 1.3
                or abs(float(pts[1, 1] - pts[0, 1])) > w * 0.20
            ):
                return None
            marks.append((x, y, int(code)))
        marks.sort()
        if len(marks) < 2 or len(set(t[2] for t in marks)) != len(marks):
            return None
        result = None
        for (x, y, i), (end, y2, j) in zip(marks, marks[1:]):
            if (
                (i + 1) % r["count"] != j
                or abs(y2 - y) > 0.15 * pitch
                or not 0.85 * pitch <= end - x <= 1.15 * pitch
            ):
                return None
            if x <= x0 <= end:
                index = i + (x0 - x) / (end - x)
                result = (r["zero_deg"] + r["direction"] * index * 360 / r["count"]) % 360
        return result


class Camera:
    """One producer. Never wait for camera I/O in the controller heartbeat."""

    def __init__(self, r):
        self.cfg = r
        self.decoder = Decoder(r)
        self.stop_event = threading.Event()
        self.latest = None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        import cv2

        cam = cv2.VideoCapture(self.cfg["camera"])
        try:
            cam.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg["width_px"])
            cam.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            while not self.stop_event.is_set():
                stamp = time.monotonic()
                ok, frame = cam.read()
                if not ok:
                    self.latest = None
                    self.stop_event.wait(0.1)
                    continue
                angle = self.decoder.read(frame)
                self.latest = (stamp, angle) if angle is not None else None
        finally:
            self.latest = None
            cam.release()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=1)


class Check:
    """Compare only independently timestamped samples acquired after settling."""

    def __init__(self, cfg, source):
        self.cfg, self.source = cfg, source
        self.since = self.last = self.valid = None
        self.state = "waiting"
        self.run = 0
        self.diff = None

    def update(self, now, status):
        if status["busy"] or status["az"] is None:
            self.since = self.valid = self.diff = None
            self.run = 0
            self.state = "moving"
        else:
            if self.since is None:
                self.since = now
                self.state = "waiting"
            frame = self.source.latest
            timeout = self.cfg["timeout_s"]
            if (
                frame
                and self.since < frame[0] <= now
                and now - frame[0] <= timeout
                and (self.last is None or self.last < frame[0])
                and math.isfinite(frame[1])
                and 0 <= frame[1] < 360
            ):
                self.last = frame[0]
                self.diff = delta(frame[1] - status["az"])
                vote = (
                    1
                    if self.diff > self.cfg["threshold_deg"]
                    else -1
                    if self.diff < -self.cfg["threshold_deg"]
                    else 0
                )
                if not vote:
                    self.run = 0
                    self.state = "ok"
                    self.valid = self.last
                else:
                    self.run = self.run + vote if self.run * vote > 0 else vote
                    self.state = "drift" if abs(self.run) >= 3 else "suspect"
            if (
                self.state != "drift"
                and now - (self.valid if self.valid is not None else self.since) > timeout
            ):
                self.state = "lost"
                self.run = 0
        return dict(
            state=self.state,
            delta_deg=self.diff,
            age_s=None if self.last is None else now - self.last,
        )


def markers(count, folder):
    """Generate monochrome vector patterns for mounting, with a white border."""
    import cv2

    if not 12 <= count <= 250:
        raise ValueError("12..250 markers")
    folder.mkdir(exist_ok=True, parents=True)
    for i in range(count):
        cells = cv2.aruco.generateImageMarker(dictionary(), i, 7)
        path = "".join(
            f"M{x + 1} {y + 1}h1v1h-1z" for y in range(7) for x in range(7) if not cells[y, x]
        )
        (folder / f"ring-{i:03}.svg").write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9" shape-rendering="crispEdges"><rect width="9" height="9" fill="white"/><path d="{path}" fill="black"/></svg>\n'
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Printable scale or offline image check")
    parser.add_argument("--count", type=int, default=72)
    parser.add_argument("--out", type=Path, default=Path("build/ring"))
    parser.add_argument("--frame", type=Path)
    parser.add_argument("--site", type=Path, default=Path("site.json"))
    args = parser.parse_args()
    if args.frame:
        import cv2

        decoder = Decoder(json.loads(args.site.read_text())["ring"])
        print(decoder.read(cv2.imread(str(args.frame))))
    else:
        markers(args.count, args.out)
