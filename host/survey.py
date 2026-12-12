"""Measure the stock DDW plate centre or an independent INDEX. No drive output."""

import argparse
import csv
import json
from pathlib import Path
from statistics import median

from firmware.sensors import delta, probe


def analyze(rows, *, plates=False):
    prev = last_ms = None
    total = 0
    centers = []
    windows = []
    entry = None
    direction = 0
    n = 0
    inside = False
    samples = 0
    edge_step = 0
    for raw in rows:
        s = {k: int(v) for k, v in raw.items()}
        if not 0 <= s["ticks"] <= 0xFFFFFF:
            raise ValueError("not a 24-bit encoder count")
        if s["bad"] or s["proof"] or s["opened"] and s["closed"]:
            raise ValueError("encoder, selector or endpoint conflict")
        diff = 0
        if last_ms is not None:
            if not 0 < s["ms"] - last_ms <= 100:
                raise ValueError("sample gap")
            diff = (s["ticks"] - prev + 0x800000) % 0x1000000 - 0x800000
            if diff:
                if direction * diff < 0:
                    raise ValueError("one direction per survey")
                direction = 1 if diff > 0 else -1
                total += abs(diff)
        prev, last_ms = s["ticks"], s["ms"]
        status = probe(s["probe_mv"])
        if plates and status not in ("locked", "away"):
            raise ValueError("ambiguous plate reading or DSR not locked")
        signal = status == "locked" if plates else s["index"]
        # An edge lies between two observations. Use the interval centre in
        # both directions, retaining its span as an uncertainty diagnostic.
        edge = total - abs(diff) / 2
        if signal:
            if status != "locked":
                raise ValueError("HOME outside locked contact")
            # Ignore an initial partial pass.
            if not inside and n:
                entry = edge
                edge_step = max(edge_step, abs(diff))
            samples += 1
            inside = True
        else:
            if inside and entry is not None:
                width = edge - entry
                if width <= 0 or (plates and samples < 3):
                    raise ValueError("empty or intermittent reference")
                edge_step = max(edge_step, abs(diff))
                centers.append((entry + edge) / 2)
                windows.append(width)
            entry = None
            samples = 0
            inside = False
        n += 1
    if len(centers) < 3:
        raise ValueError("need three complete passes")
    intervals = [b - a for a, b in zip(centers, centers[1:])]
    ticks = median(intervals)
    if not 180 <= ticks <= 100000 or max(windows) >= ticks / 10:
        raise ValueError("implausible marker spacing")
    return dict(
        source="plates" if plates else "index",
        center_ticks=centers,
        max_edge_step_ticks=edge_step,
        direction=direction,
        complete_passes=len(centers),
        ticks_per_turn=intervals,
        estimated_ticks=round(ticks),
        spread_deg=360 * (max(intervals) - min(intervals)) / ticks,
        marker_width_deg=[360 * w / ticks for w in windows],
    )


def compare(forward, reverse, limit, *, plates=False, from_north=False):
    if not 0 < limit < 10:
        raise ValueError("set a measured tolerance in degrees")
    a, b = (analyze(rows, plates=plates) for rows in (forward, reverse))
    if a["direction"] != 1 or b["direction"] != -1:
        raise ValueError("first pass must be CW, second CCW")
    turns = a["ticks_per_turn"] + b["ticks_per_turn"]
    widths = a["marker_width_deg"] + b["marker_width_deg"]
    ticks = round(median(turns))
    error = max(abs(t - ticks) * 360 / ticks for t in turns)
    if error > limit or max(widths) - min(widths) > limit or min(widths) < 360 / ticks:
        raise ValueError("unstable encoder scale or marker width")
    result = dict(
        candidate=dict(ticks=ticks),
        degrees_per_tick=360 / ticks,
        worst_turn_error_deg=error,
        cw=a,
        ccw=b,
    )
    if plates:
        # Plate width can never stand in for the narrower power interlock.
        span = max(a["max_edge_step_ticks"], b["max_edge_step_ticks"], 1) * 360 / ticks
        if span / 2 > limit:
            raise ValueError("edge sampling too coarse for requested tolerance")
        result.update(plate_width_deg=median(widths), max_edge_span_deg=span)
    else:
        result["candidate"]["index_half_deg"] = median(widths) / 2
    if from_north:
        az = [r["direction"] * v * 360 / ticks % 360 for r in (a, b) for v in r["center_ticks"]]
        offsets = [delta(x - az[0]) for x in az]
        spread = max(offsets) - min(offsets)
        if spread > limit:
            raise ValueError("inconsistent centres relative to true north")
        result.update(
            reference_azimuth_deg=(az[0] + median(offsets)) % 360, reference_spread_deg=spread
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path)
    parser.add_argument("--ccw", type=Path)
    parser.add_argument("--max-error-deg", type=float)
    parser.add_argument(
        "--plates", action="store_true", help="use stock plate resistance instead of INDEX"
    )
    parser.add_argument(
        "--from-north", action="store_true", help="both recordings start at true north"
    )
    args = parser.parse_args()
    if args.from_north and not args.ccw:
        parser.error("--from-north requires both directions")
    with args.csv.open() as f:
        if args.ccw:
            if args.max_error_deg is None:
                parser.error("--ccw requires --max-error-deg")
            with args.ccw.open() as g:
                result = compare(
                    csv.DictReader(f),
                    csv.DictReader(g),
                    args.max_error_deg,
                    plates=args.plates,
                    from_north=args.from_north,
                )
        else:
            result = analyze(csv.DictReader(f), plates=args.plates)
        print(json.dumps(result, indent=2))
