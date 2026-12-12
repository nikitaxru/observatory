"""Offline review of measured parts, polarity and solder inspection against the CAD BOM."""

import argparse
import csv
import math
from itertools import combinations
from pathlib import Path

from hardware.logic import bom, schematic

from .copper import Artwork

FIELDS = ("Reference", "Expected", "Unit", "Min", "Max", "Serial", "Observed", "Measured", "Visual")


def limits(ref, value):
    """Provisional procurement tolerances. Values are measured out of circuit."""
    if ref.startswith("C") and value.endswith("n"):
        return "nF", float(value[:-1]), 0.1
    if ref.startswith("R"):
        code = value.split()[0]
        number = (
            float(code.replace("k", ".")) * 1000 if "k" in code else float(code.removesuffix("R"))
        )
        return "ohm", number, 0.01
    return "", None, None


def checklist(parts):
    seen = set()
    for part in parts:
        ref = part["Reference"]
        if not ref or ref in seen:
            raise ValueError(f"invalid BOM reference {ref}")
        seen.add(ref)
        value = "DNP" if part["DNP"] else part["Value"]
        entry = dict(Reference=ref, Expected=value, Unit="", Min="", Max="")
        if value != "DNP":
            unit, nominal, tol = limits(ref, value)
            if unit:
                entry.update(
                    Unit=unit, Min=f"{nominal * (1 - tol):g}", Max=f"{nominal * (1 + tol):g}"
                )
        yield entry
    if not seen:
        raise ValueError("empty BOM")


def guard_probes():
    """Isolated, floating 1 V source through 1k. Read voltage across each pair."""
    paths = (("J2.1", "J3.1"), ("J2.2", "J3.2"))
    for state in ("off", "00", "01", "10", "11"):
        for a, b in combinations(("J2.1", "J2.2", "J3.1", "J3.2"), 2):
            on = state == "01" and (a, b) in paths
            yield dict(
                Reference=f"{state}/{a}/{b}",
                Expected="conduct" if on else "isolate",
                Unit="mV",
                Min="12" if on else "980",
                Max="23" if on else "1020",
            )


def manifest(board=None, *, guard=False):
    if guard:
        root = schematic(Path("build/guard/guard.xml").read_bytes(), "A")
        return [*checklist(bom(root)), *guard_probes()]
    return list(checklist(bom((board or Artwork()).root)))


def validate(expected, rows, serial):
    pending = {row["Reference"]: row for row in expected}
    errors = []
    for row in rows:
        ref = row.get("Reference")
        item = pending.pop(ref, None)
        if item is None:
            errors.append(f"{ref}: unexpected or duplicate")
            continue
        if set(row) != set(FIELDS) or any(row.get(k) != v for k, v in item.items()):
            errors.append(f"{ref}: template differs from BOM")
            continue
        if row["Serial"] != serial or not serial or row["Visual"] != "OK":
            errors.append(f"{ref}: serial or visual check")
        if row["Observed"] != item["Expected"]:
            errors.append(f"{ref}: expected {item['Expected']}")
        if item["Unit"]:
            try:
                value = float(row["Measured"])
            except (ValueError, TypeError):
                value = math.nan
            if not float(item["Min"]) <= value <= float(item["Max"]):
                errors.append(f"{ref}: require {item['Min']}..{item['Max']} {item['Unit']}")
        elif row["Measured"]:
            errors.append(f"{ref}: unexpected reading")
    errors.extend(f"{ref}: missing" for ref in pending)
    return errors


def inspect(path, serial, board=None, *, guard=False):
    with path.open(encoding="utf-8-sig", newline="") as file:
        scanner = csv.DictReader(file, strict=True)
        if scanner.fieldnames != list(FIELDS):
            raise ValueError("unexpected inspection columns")
        rows = list(scanner)
    errors = validate(manifest(board, guard=guard), rows, serial)
    if errors:
        raise ValueError("\n".join(errors))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial")
    parser.add_argument(
        "--guard", action="store_true", help="Guard A inspection and isolated paths"
    )
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args()
    if args.file and args.serial:
        try:
            rows = inspect(args.file, args.serial, guard=args.guard)
            print("Recorded inspection OK:", len(rows), "rows")
        except (ValueError, OSError, csv.Error) as exc:
            raise SystemExit(str(exc)) from exc
    elif args.file or args.serial:
        parser.error("provide both serial and file")
    else:
        template = Path("build/guard" if args.guard else "build/factory") / "inspection.csv"
        template.parent.mkdir(exist_ok=True)
        with template.open("w", newline="") as output:
            table = csv.DictWriter(output, fieldnames=FIELDS)
            table.writeheader()
            table.writerows(manifest(guard=args.guard))
        print("Blank checklist:", template)
