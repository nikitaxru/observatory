"""Compare bare-board resistance measurements with the KiCad schematic, before assembly."""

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

from hardware.logic import node_map

FIELDS = ["PadA", "PadB", "NetA", "NetB", "Serial", "Ohm"]


def plan(nodes):
    """A spanning tree per net plus isolation between every pair of net representatives."""
    nets = defaultdict(list)
    for (ref, pin), name in sorted(nodes.items()):
        nets[name].append(f"{ref}.{pin}")
    if len(nets) < 2:
        raise ValueError("missing netlist")
    pairs = {}
    for name, pads in nets.items():
        for pad in pads[1:]:
            pairs[pads[0], pad] = (name, name)
    for a, b in combinations(sorted(nets), 2):
        pairs[nets[a][0], nets[b][0]] = (a, b)
    return pairs


def validate(pairs, source, serial, continuity, isolation):
    if not serial.strip() or not 0 < continuity < isolation < math.inf:
        raise ValueError("require serial and finite positive limits, continuity < isolation")
    reader = csv.reader(source, strict=True)
    if next(reader, None) != FIELDS:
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
    parser.add_argument("--serial")
    parser.add_argument("--continuity-max", type=float, help="maximum resistance in ohms")
    parser.add_argument("--isolation-min", type=float, help="minimum resistance in ohms")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    xml = Path("build/station.xml").read_bytes()
    nodes = node_map(ElementTree.fromstring(xml))
    pairs = plan(nodes)
    options = [args.measurements, args.serial, args.continuity_max, args.isolation_min, args.report]
    if all(item is None for item in options):
        template = Path("build/factory/copper.csv")
        template.parent.mkdir(exist_ok=True)
        with template.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(FIELDS)
            writer.writerows([*pads, *nets, "", ""] for pads, nets in pairs.items())
        print(f"Blank bare-board plan: {len(nodes)} pads, {len(pairs)} measurements")
        return
    if any(item is None for item in options):
        parser.error("provide measurements, serial, both limits and report together")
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
            scope="bare copper only",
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
    print("Bare copper", result["result"], args.report)
    if result["result"] != "PASS":
        raise SystemExit("\n".join((result["errors"] + result["defects"])[:8]))


if __name__ == "__main__":
    main()
