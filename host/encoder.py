"""Read-only USB capture and a short, one-direction check of the DDW wheel."""

import argparse
import csv
import json
import time
from pathlib import Path

from firmware.sensors import tick_delta
from firmware.survey import FORMAT, HEADER

FIELDS = HEADER.split(",")
COUNTERS = ("ticks", "edges_a", "edges_b")
PHASES = (0, 1, 3, 2)


def _parse(raw, allow_legacy):
    legacy = not raw.keys() & {"format", "seq", "ab", "edges_a", "edges_b"}
    if legacy:
        if not allow_legacy:
            raise ValueError("new recording required with separate A/B counters")
        if not {"ms", "ticks", "bad", "proof", "opened", "closed", "probe_mv"} <= raw.keys():
            raise ValueError("invalid legacy survey format")
    elif raw.keys() != set(FIELDS) or raw.get("format") != FORMAT:
        raise ValueError("invalid survey format")
    try:
        s = {k: int(v) for k, v in raw.items() if k != "format"}
    except (TypeError, ValueError) as exc:
        raise ValueError("malformed survey row") from exc
    if (
        s["ms"] < 0
        or s.get("seq", 0) < 0
        or any(not 0 <= s.get(k, 0) <= 0xFFFFFF for k in COUNTERS)
    ):
        raise ValueError("invalid time or encoder counters")
    if s.get("ab", 0) not in PHASES or not 0 <= s["probe_mv"] <= 3300:
        raise ValueError("invalid phase or probe level")
    if any(s.get(k, 0) not in (0, 1) for k in ("bad", *FIELDS[8:-1])):
        raise ValueError("invalid digital level")
    if s.get("j1_lost"):
        raise ValueError("J1 power missing during encoder survey")
    return s


def _edges(prev, s, diff):
    if s["seq"] != prev["seq"] + 1:
        raise ValueError("lost or repeated USB row")
    a, b = (tick_delta(s[k], prev[k]) for k in ("edges_a", "edges_b"))
    if min(a, b) < 0 or max(a, b) > 100000:
        raise ValueError("encoder counter discontinuity")
    if not s["bad"]:
        phase = PHASES[(PHASES.index(prev["ab"]) + diff) % 4]
        expected = prev["ab"] ^ ((a & 1) << 1) ^ (b & 1)
        if phase != s["ab"] or expected != phase or a + b < abs(diff):
            raise ValueError("inconsistent encoder phase or count")
        if a + b == abs(diff) and abs(a - b) > 1:
            raise ValueError("inconsistent A/B counts")
    return a, b


def samples(rows, *, allow_legacy=False):
    """Validate the stream before interpreting contacts or angular scale."""
    header = getattr(rows, "fieldnames", None)
    if header and len(set(header)) != len(header):
        raise ValueError("duplicate survey columns")
    prev = None
    for raw in rows:
        s = _parse(raw, allow_legacy)
        diff = a = b = 0
        if prev is not None:
            if not 0 < s["ms"] - prev["ms"] <= 100 or ("seq" in s) != ("seq" in prev):
                raise ValueError("sample gap or format change")
            diff = tick_delta(s["ticks"], prev["ticks"])
            if "seq" in s:
                a, b = _edges(prev, s, diff)
        yield s, diff, a, b
        prev = s


def diagnose(rows, expected=None):
    a = b = net = count = 0
    invalid = False
    for s, diff, da, db in samples(rows):
        a += da
        b += db
        net += diff
        invalid |= bool(s["bad"])
        count += 1
    if count < 2:
        raise ValueError("need at least two samples")
    direction = None
    if invalid:
        result = "invalid_transition"
    elif not a and not b:
        result = "no_activity"
    elif not a or not b:
        result = "only_a" if a else "only_b"
    elif a + b != abs(net):
        result = "direction_changes"
    elif abs(net) < 8:
        result = "insufficient_travel"
    else:
        direction = "cw" if net > 0 else "ccw"
        result = "quadrature" if expected in (None, direction) else "unexpected_direction"
    return dict(result=result, direction=direction, edges_a=a, edges_b=b, ticks=net, samples=count)


def capture(port, seconds):
    """Start at any point in the USB stream. Never send a command or a reset."""
    if not 0 < seconds <= 1800:
        raise ValueError("capture duration must be in (0, 1800] seconds")
    deadline = time.monotonic() + seconds + 4
    # Discard one potentially partial line, including the one-time startup header.
    port.read_until(size=256)
    start = None
    lines = [HEADER]
    while time.monotonic() < deadline:
        data = port.read_until(size=256)
        if not data.endswith(b"\n"):
            raise ValueError("incomplete USB record or timeout")
        line = data.decode("ascii").rstrip("\r\n")
        if not line.startswith(FORMAT + ",") or len(line.split(",")) != len(FIELDS):
            raise ValueError("expected passive DDW survey firmware")
        lines.append(line)
        ms = int(line.split(",", 3)[2])
        if start is None:
            start = ms
        if ms - start >= seconds * 1000:
            return lines
    raise ValueError("survey clock stalled")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--expect", choices=("cw", "ccw"))
    args = parser.parse_args()
    if bool(args.port) != (args.seconds is not None):
        parser.error("use --port with --seconds")
    try:
        if args.port:
            import serial

            if args.csv.exists():
                raise FileExistsError(args.csv)
            with serial.Serial(args.port, 115200, timeout=2) as port:
                lines = capture(port, args.seconds)
            result = diagnose(csv.DictReader(lines), args.expect)
            with args.csv.open("x") as f:
                f.write("\n".join(lines) + "\n")
        else:
            with args.csv.open() as f:
                result = diagnose(csv.DictReader(f), args.expect)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    if result["result"] != "quadrature":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
