"""Compare bare PCB or unpowered component lead measurements against the KiCad schematic."""

import argparse
import csv
import hashlib
import io
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from xml.etree import ElementTree

from hardware.logic import node_map, unpopulated

FIELDS = ["PadA", "PadB", "NetA", "NetB", "Serial", "Ohm"]


def plan(nodes, *, omitted=None):
    """On a populated PCB the parts themselves create paths between nets."""
    nets = defaultdict(list)
    for (ref, pin), name in sorted(nodes.items()):
        if omitted is None or ref not in omitted:
            nets[name].append(f"{ref}.{pin}")
    if len(nets) < 2:
        raise ValueError("missing netlist")
    pairs = {}
    for name, pads in nets.items():
        for pad in pads[1:]:
            pairs[pads[0], pad] = (name, name)
    if omitted is None:
        for a, b in combinations(sorted(nets), 2):
            pairs[nets[a][0], nets[b][0]] = (a, b)
    if not pairs:
        raise ValueError("empty test plan")
    return pairs


def columns(assembled):
    return ["LeadA", "LeadB", *FIELDS[2:]] if assembled else FIELDS


def validate(pairs, source, serial, continuity, isolation):
    assembled = all(a == b for a, b in pairs.values())
    if not pairs or not serial.strip() or not 0 < continuity < math.inf:
        raise ValueError("require test plan, serial and finite positive continuity limit")
    if assembled != (isolation is None) or not assembled and not continuity < isolation < math.inf:
        raise ValueError("require isolation > continuity on the bare PCB only")
    reader = csv.reader(source, strict=True)
    if next(reader, None) != columns(assembled):
        raise ValueError("wrong measurement columns")
    remaining = pairs.copy()
    errors, defects = [], []
    for row in reader:
        if len(row) != len(FIELDS):
            errors.append(f"line {reader.line_num}: invalid fields")
            continue
        a, b, net_a, net_b, board, raw = row
        if board != serial or remaining.pop((a, b), None) != (net_a, net_b):
            errors.append(
                f"line {reader.line_num}: wrong board, duplicate or unexpected pair {a} {b}"
            )
            continue
        try:
            ohm = float(raw)
        except ValueError:
            ohm = math.nan
        if not 0 <= ohm < math.inf:
            errors.append(f"{a} {b}: require a finite resistance in ohms")
        elif net_a == net_b and ohm > continuity:
            defects.append(f"{net_a}: open or high resistance {a} to {b} ({ohm:g} ohm)")
        elif net_a != net_b and ohm < isolation:
            defects.append(f"{net_a} / {net_b}: low isolation {a} to {b} ({ohm:g} ohm)")
    if remaining:
        errors.append(
            f"{len(remaining)} missing pairs, starting with {' '.join(next(iter(remaining)))}"
        )
    return dict(
        result="INCOMPLETE" if errors else "FAIL" if defects else "PASS",
        errors=errors,
        defects=defects,
        expected_pairs=len(pairs),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path, nargs="?")
    parser.add_argument(
        "--assembled", action="store_true", help="unpowered board, probe component leads"
    )
    parser.add_argument("--serial")
    parser.add_argument("--continuity-max", type=float, help="maximum resistance in ohms")
    parser.add_argument("--isolation-min", type=float, help="minimum resistance in ohms")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    xml = Path("build/station.xml").read_bytes()
    root = ElementTree.fromstring(xml)
    omitted = unpopulated(root) if args.assembled else None
    pairs = plan(node_map(root), omitted=omitted)
    scope = "assembled lead continuity" if args.assembled else "bare copper only"
    if args.assembled and args.isolation_min is not None:
        parser.error("no inter-net isolation tests on an assembled board")
    options = [args.measurements, args.serial, args.continuity_max, args.report]
    if not args.assembled:
        options.append(args.isolation_min)
    if all(item is None for item in options):
        template = Path("build/factory") / ("joints.csv" if args.assembled else "copper.csv")
        template.parent.mkdir(exist_ok=True)
        with template.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(columns(args.assembled))
            writer.writerows([*pads, *nets, "", ""] for pads, nets in pairs.items())
        points = {point for pair in pairs for point in pair}
        print(f"Blank plan, {scope}: {len(points)} points, {len(pairs)} measurements")
        return
    if any(item is None for item in options):
        parser.error("provide measurements, serial, applicable limits and report together")
    try:
        raw = args.measurements.read_bytes()
        result = validate(
            pairs,
            io.StringIO(raw.decode("utf-8-sig")),
            args.serial,
            args.continuity_max,
            args.isolation_min,
        )
        result.update(
            scope=scope,
            serial=args.serial,
            utc=datetime.now(UTC).isoformat(),
            continuity_max_ohm=args.continuity_max,
            isolation_min_ohm=args.isolation_min,
            measurements_sha256=hashlib.sha256(raw).hexdigest(),
            netlist_sha256=hashlib.sha256(xml).hexdigest(),
        )
        with args.report.open("x") as file:
            json.dump(result, file, indent=2, allow_nan=False)
            file.write("\n")
    except (OSError, ValueError, csv.Error) as exc:
        raise SystemExit(f"INCOMPLETE: {exc}") from exc
    print(scope, result["result"], args.report)
    if result["result"] != "PASS":
        raise SystemExit("\n".join((result["errors"] + result["defects"])[:8]))


if __name__ == "__main__":
    main()
