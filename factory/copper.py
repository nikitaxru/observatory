"""Compare bare PCB or unpowered component lead measurements against the KiCad schematic."""

import argparse
import csv
import hashlib
import io
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from functools import cached_property
from itertools import combinations
from pathlib import Path

from hardware.logic import node_map, schematic, unpopulated

from .bridges import short_plan
from .service import REVISION

FIELDS = ["PadA", "PadB", "NetA", "NetB", "Serial", "Ohm"]
GUARD_REVISION = "C"


def plan(nodes, *, omitted=None):
    """On a populated PCB the parts themselves create paths between nets."""
    nets = defaultdict(list)
    spare = {}
    for (ref, pin), name in sorted(nodes.items()):
        if omitted is None or ref not in omitted:
            nets[name].append(f"{ref}.{pin}")
        else:
            spare.setdefault(name, f"pad:{ref}.{pin}")
    if len(nets) < 2:
        raise ValueError("missing netlist")
    pairs = {}
    for name, pads in nets.items():
        if len(pads) == 1 and name in spare:
            pads.append(spare[name])
        for pad in pads[1:]:
            pairs[pads[0], pad] = (name, name)
    if omitted is None:
        for a, b in combinations(sorted(nets), 2):
            pairs[nets[a][0], nets[b][0]] = (a, b)
    if not pairs:
        raise ValueError("empty test plan")
    return pairs


def columns(assembled, bridges=False):
    if bridges:
        return ["NeighborA", "NeighborB", *FIELDS[2:]]
    return ["LeadA", "LeadB", *FIELDS[2:]] if assembled else FIELDS


def validate(pairs, source, serial, continuity, isolation, *, bridges=False):
    assembled = all(a == b for a, b in pairs.values())
    if not pairs or not serial.strip():
        raise ValueError("require test plan and serial")
    if bridges:
        if continuity is not None or any(a == b for a, b in pairs.values()):
            raise ValueError("short test requires distinct nets only")
        if isolation is None or not 0 < isolation < math.inf:
            raise ValueError("require a finite positive short detection threshold")
    else:
        if continuity is None or not 0 < continuity < math.inf:
            raise ValueError("require finite positive continuity limit")
        if (
            assembled != (isolation is None)
            or not assembled
            and not continuity < isolation < math.inf
        ):
            raise ValueError("require isolation > continuity on the bare PCB only")
    reader = csv.reader(source, strict=True)
    if next(reader, None) != columns(assembled, bridges):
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
        lower_bound = bridges and raw.startswith(">")
        try:
            ohm = float(raw[1:] if lower_bound else raw)
        except ValueError:
            ohm = math.nan
        if not 0 <= ohm < math.inf:
            errors.append(f"{a} {b}: require a finite resistance in ohms")
        elif lower_bound and ohm < isolation:
            errors.append(f"{a} {b}: insufficient lower bound")
        elif net_a == net_b and ohm > continuity:
            defects.append(f"{net_a}: open or high resistance {a} to {b} ({ohm:g} ohm)")
        elif net_a != net_b and ohm < isolation:
            fault = "possible solder bridge" if bridges else "low isolation"
            defects.append(f"{net_a} / {net_b}: {fault} {a} to {b} ({ohm:g} ohm)")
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


SCOPES = {
    "copper": "bare copper only",
    "joints": "assembled lead continuity",
    "bridges": "assembled adjacent pad and power rail shorts",
}


class Artwork:
    """Use a single snapshot of the exported schematic for all measurements."""

    def __init__(self, *, guard=False, all_nets=False):
        self.guard = guard
        self.all_nets = guard or all_nets
        self.revision = GUARD_REVISION if guard else REVISION
        self.folder = Path("build/guard" if guard else "build/factory")
        self.xml = Path("build/guard/guard.xml" if guard else "build/station.xml").read_bytes()
        self.root = schematic(self.xml, self.revision)
        self.nodes = node_map(self.root)

    @cached_property
    def layout(self):
        return Path("build/guard/guard.d356" if self.guard else "build/station.d356").read_bytes()

    def scope(self, kind):
        if self.all_nets and kind == "bridges":
            name = "Guard" if self.guard else "Station"
            return f"assembled shorts between every pair of {name} nets"
        return SCOPES[kind]

    def template(self, kind):
        if kind == "bridges" and self.all_nets and not self.guard:
            return self.folder / "bridges-all.csv"
        return self.folder / f"{kind}.csv"

    def pairs(self, kind):
        if kind == "bridges":
            pairs = {} if self.guard else short_plan(self.nodes, self.layout)
            if self.all_nets:
                # Keep the short form's exact pads and probe polarity. Only add
                # representatives for net pairs it does not already cover.
                covered = {frozenset(names) for names in pairs.values()}
                for pads, names in plan(self.nodes).items():
                    if names[0] != names[1] and frozenset(names) not in covered:
                        pairs[pads] = names
            return pairs
        if kind == "joints":
            return plan(self.nodes, omitted=unpopulated(self.root))
        if kind == "copper":
            return plan(self.nodes)
        raise ValueError("unknown measurement plan")

    def measure(self, kind, path, serial, continuity, isolation):
        raw = path.read_bytes()
        pairs = self.pairs(kind)
        result = validate(
            pairs,
            io.StringIO(raw.decode("utf-8-sig")),
            serial,
            continuity,
            isolation,
            bridges=kind == "bridges",
        )
        result.update(
            scope=self.scope(kind),
            serial=serial,
            revision=self.revision,
            utc=datetime.now(UTC).isoformat(),
            continuity_max_ohm=continuity,
            isolation_min_ohm=None if kind == "bridges" else isolation,
            measurements_sha256=hashlib.sha256(raw).hexdigest(),
            netlist_sha256=hashlib.sha256(self.xml).hexdigest(),
        )
        if kind == "bridges":
            result["bridge_min_ohm"] = isolation
            result["expected_net_pairs"] = len({frozenset(names) for names in pairs.values()})
            nets = len(set(self.nodes.values()))
            result["total_net_pairs"] = nets * (nets - 1) // 2
            if not self.guard:
                result["layout_sha256"] = hashlib.sha256(self.layout).hexdigest()
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path, nargs="?")
    parser.add_argument("--guard", action="store_true", help="Guard C instead of Station E")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--assembled", action="store_true", help="unpowered board, probe component leads"
    )
    modes.add_argument("--bridges", action="store_true", help="unpowered pad and supply short test")
    parser.add_argument("--all-nets", action="store_true", help="extend Station shorts to all nets")
    parser.add_argument("--bridge-min", type=float, help="minimum approved pad resistance in ohms")
    parser.add_argument("--serial")
    parser.add_argument("--continuity-max", type=float, help="maximum resistance in ohms")
    parser.add_argument("--isolation-min", type=float, help="minimum resistance in ohms")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.all_nets and (not args.bridges or args.guard):
        parser.error("--all-nets extends Station --bridges only")
    board = Artwork(guard=args.guard, all_nets=args.all_nets)
    options = [args.measurements, args.serial, args.report]
    if args.bridges:
        if args.continuity_max is not None or args.isolation_min is not None:
            parser.error("use --bridge-min only for assembled pad shorts")
        kind = "bridges"
        options.append(args.bridge_min)
    else:
        if args.bridge_min is not None or args.assembled and args.isolation_min is not None:
            parser.error("wrong limits for the selected test")
        options.append(args.continuity_max)
        if args.assembled:
            kind = "joints"
        else:
            kind = "copper"
            options.append(args.isolation_min)
    if all(item is None for item in options):
        pairs = board.pairs(kind)
        template = board.template(kind)
        template.parent.mkdir(exist_ok=True)
        with template.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(columns(args.assembled, args.bridges))
            writer.writerows([*pads, *nets, "", ""] for pads, nets in pairs.items())
        points = {point for pair in pairs for point in pair}
        print(f"Blank plan, {board.scope(kind)}: {len(points)} points, {len(pairs)} measurements")
        return
    if any(item is None for item in options):
        parser.error("provide measurements, serial, applicable limits and report together")
    try:
        result = board.measure(
            kind,
            args.measurements,
            args.serial,
            args.continuity_max,
            args.bridge_min if args.bridges else args.isolation_min,
        )
        with args.report.open("x") as file:
            json.dump(result, file, indent=2, allow_nan=False)
            file.write("\n")
    except (OSError, ValueError, csv.Error) as exc:
        raise SystemExit(f"INCOMPLETE: {exc}") from exc
    print(board.scope(kind), result["result"], args.report)
    if result["result"] != "PASS":
        raise SystemExit("\n".join((result["errors"] + result["defects"])[:8]))


if __name__ == "__main__":
    main()
