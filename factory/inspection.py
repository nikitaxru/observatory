"""Offline review of measured parts, polarity and solder inspection against the CAD BOM."""

import argparse
import csv
import math
from itertools import combinations
from pathlib import Path

from hardware.logic import bom, resistance

from .copper import Artwork

FIELDS = ("Reference", "Expected", "Unit", "Min", "Max", "Serial", "Observed", "Measured", "Visual")


class InspectionFailure(ValueError):
    """Complete inspection records with a confirmed mismatch."""


def limits(ref, value):
    """Provisional procurement tolerances. Values are measured out of circuit."""
    if ref.startswith("C") and value.endswith("n"):
        return "nF", float(value[:-1]), 0.1
    if ref.startswith("R"):
        return "ohm", resistance(value), 0.001 if value.endswith(" 0.1%") else 0.01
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
    """Contact pairs, bias, inhibit thresholds, recovery delay and actual LED drive."""
    # U4 inhibits both packages on a drive command. Check each contact
    # directly as well, or an individual short can hide behind the other IC.
    for package in ("U1", "U2"):
        for a, b in ((8, 7), (6, 5)):
            yield dict(
                Reference=f"off/{package}.{a}/{package}.{b}",
                Expected="isolate",
                Unit="mV",
                Min="980",
                Max="1020",
            )
    paths = (("J2.1", "J3.1"), ("J2.2", "J3.2"))
    # Test the A/sense side positive relative to the B/return side.
    # Reversing J3.1 and J2.2 can repeatedly reset U4 in state 01.
    for state in ("off", "00", "01", "10", "11"):
        for a, b in combinations(("J2.1", "J3.1", "J2.2", "J3.2"), 2):
            on = state == "01" and (a, b) in paths
            yield dict(
                Reference=f"{state}/{a}/{b}",
                Expected="conduct" if on else "isolate",
                Unit="mV",
                Min="12" if on else "980",
                Max="23" if on else "1020",
            )
    for pin, low, high in (("J2.1", "410", "495"), ("J2.2", "34", "51")):
        yield dict(Reference=f"bias/{pin}", Expected="bias", Unit="mV", Min=low, Max=high)
    trips = {
        "positive": (1050, 1600),
        "negative": (-420, -40),
        "common_high": (155, 540),
        "common_low": (-500, -115),
    }
    for sign, (minimum, maximum) in trips.items():
        yield dict(
            Reference=f"trip/{sign}",
            Expected="inhibit",
            Unit="mV",
            Min=str(minimum),
            Max=str(maximum),
        )
    for cause in (*trips, "command"):
        yield dict(Reference=f"delay/{cause}", Expected="release", Unit="ms", Min="140", Max="280")
    # READY on the IC alone would miss a short across the LED return FET.
    for stimulus in ("zero", *trips):
        on = stimulus == "zero"
        for ref in ("R3", "R4", "R5", "R6"):
            yield dict(
                Reference=f"led/{stimulus}/{ref}",
                Expected="on" if on else "off",
                Unit="mV",
                Min="1370" if on else "-10",
                Max="2450" if on else "90",
            )


def manifest(board):
    items = list(checklist(bom(board.root)))
    if board.guard:
        items.extend(guard_probes())
    return items


def validate(expected, rows, serial, *, unpowered=False):
    pending = {row["Reference"]: row for row in expected}
    errors, defects = [], []
    for row in rows:
        ref = row.get("Reference")
        item = pending.pop(ref, None)
        if item is None:
            errors.append(f"{ref}: unexpected or duplicate")
            continue
        if set(row) != set(FIELDS) or any(row.get(k) != v for k, v in item.items()):
            errors.append(f"{ref}: template differs from BOM")
            continue
        if unpowered and item["Unit"] in ("mV", "ms"):
            if any(row[k] != "" for k in FIELDS[5:]):
                errors.append(f"{ref}: switch readings must be blank before power-up")
            continue
        if row["Serial"] != serial or not serial.strip() or row["Visual"] not in ("OK", "FAIL"):
            errors.append(f"{ref}: serial or visual check")
        elif row["Visual"] == "FAIL":
            defects.append(f"{ref}: failed visual inspection")
        if not (row["Observed"] or "").strip():
            errors.append(f"{ref}: missing observation")
        elif row["Observed"] != item["Expected"]:
            defects.append(f"{ref}: expected {item['Expected']}, observed {row['Observed']}")
        # A confirmed missing edge has no numerical threshold or time. It
        # remains a defect via the Expected mismatch above. Blanks alone
        # still mean incomplete records, never an implied measurement.
        if ref.startswith(("trip/", "delay/")) and row["Observed"] == "no_edge":
            if row["Measured"] != "":
                errors.append(f"{ref}: no_edge conflicts with measurement")
            continue
        if item["Unit"]:
            try:
                value = float(row["Measured"])
            except (ValueError, TypeError):
                value = math.nan
            if not math.isfinite(value):
                errors.append(f"{ref}: missing or invalid measurement")
            elif not float(item["Min"]) <= value <= float(item["Max"]):
                defects.append(
                    f"{ref}: require {item['Min']}..{item['Max']} {item['Unit']}, got {value:g}"
                )
        elif row["Measured"]:
            errors.append(f"{ref}: unexpected reading")
    errors.extend(f"{ref}: missing" for ref in pending)
    return errors, defects


def inspect(path, serial, board=None, *, unpowered=False):
    with path.open(encoding="utf-8-sig", newline="") as file:
        scanner = csv.DictReader(file, strict=True)
        if scanner.fieldnames != list(FIELDS):
            raise ValueError("unexpected inspection columns")
        rows = list(scanner)
    errors, defects = validate(manifest(board or Artwork()), rows, serial, unpowered=unpowered)
    if errors:
        raise ValueError("\n".join(errors + defects))
    if defects:
        raise InspectionFailure("\n".join(defects))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial")
    parser.add_argument(
        "--guard", action="store_true", help="Guard C inspection and isolated paths"
    )
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args()
    board = Artwork(guard=args.guard)
    if args.file and args.serial:
        try:
            rows = inspect(args.file, args.serial, board)
            print("Recorded inspection OK:", len(rows), "rows")
        except (ValueError, OSError, csv.Error) as exc:
            raise SystemExit(str(exc)) from exc
    elif args.file or args.serial:
        parser.error("provide both serial and file")
    else:
        template = board.folder / "inspection.csv"
        template.parent.mkdir(exist_ok=True)
        with template.open("w", newline="") as output:
            table = csv.DictWriter(output, fieldnames=FIELDS)
            table.writeheader()
            table.writerows(manifest(board))
        print("Blank checklist:", template)
