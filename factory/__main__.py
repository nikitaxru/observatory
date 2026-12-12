"""Review assembly records for both boards and run the isolated Station E fixture."""

import argparse
import csv
import json
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

import serial

from . import service
from .copper import GUARD_REVISION, Artwork
from .inspection import InspectionFailure, inspect
from .runner import Link, check, check_cold


def preflight(args, report):
    """Re-evaluate the raw records before opening either USB port."""
    board = Artwork(guard=args.guard, all_nets=args.all_nets)
    path = args.assembly
    report["inspection"] = inspect(path, args.serial, board, unpowered=args.unpowered)
    records = report["measurements"] = {}
    for kind, continuity, isolation in (
        ("copper", args.continuity_max, args.isolation_min),
        ("joints", args.joint_max, None),
        ("bridges", None, args.bridge_min),
    ):
        source = path.with_name(f"{path.stem}-{kind}.csv")
        record = board.measure(kind, source, args.serial, continuity, isolation)
        records[kind] = record
        if record["result"] != "PASS":
            report["result"] = record["result"]
            report["errors"] = [f"{kind}: {e}" for e in record["errors"] + record["defects"]]
            return False
    return True


def run(args, report):
    if args.simulate:
        from sim.assembly import Bench

        report["scope"] = "J1 standalone and functional"
        Bench().accept(report)
        return
    if args.assembly:
        report["scope"] = "recorded inspection and resistance measurements"
        if args.all_nets:
            report["scope"] += ", all Station net pairs"
        if args.guard:
            report["scope"] += (
                ", Guard unpowered only" if args.unpowered else ", Guard switch measurements"
            )
        if not preflight(args, report):
            return
        if args.offline:
            report["result"] = "PASS"
            return
        report["scope"] += ", J1 standalone and functional"
    elif args.inspection:
        report["scope"] = "recorded inspection and functional"
        report["inspection"] = inspect(args.inspection, args.serial)

    with ExitStack() as stack:

        def connect(path, role):
            port = stack.enter_context(
                serial.Serial(path, 115200, timeout=1, write_timeout=1, exclusive=True)
            )
            port.reset_input_buffer()
            return Link(port, role)

        jig = connect(args.fixture, service.JIG)
        if args.assembly:
            if not check_cold(jig, report):
                return
            try:
                input("J1 off. Connect this board's USB, wait for the DUT port, then press Enter. ")
            except EOFError as exc:
                raise ValueError("DUT connection not confirmed") from exc
            jig = Link(jig.port, service.JIG)
        dut = connect(args.dut, service.DUT)
        check(dut, jig, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument(
        "--offline", action="store_true", help="validate assembly records without USB"
    )
    mode.add_argument("--dut", help="isolated service Pico serial port")
    parser.add_argument("--fixture")
    parser.add_argument("--guard", action="store_true", help="Guard C offline records only")
    parser.add_argument("--all-nets", action="store_true", help="require all Station net pairs")
    parser.add_argument(
        "--unpowered", action="store_true", help="Guard C before power-up, switch fields blank"
    )
    records = parser.add_mutually_exclusive_group()
    records.add_argument("--inspection", type=Path, help="inspection sheet only")
    records.add_argument(
        "--assembly", type=Path, help="inspection sheet plus -copper, -joints, -bridges CSVs"
    )
    parser.add_argument("--continuity-max", type=float, help="bare copper continuity limit in ohms")
    parser.add_argument("--isolation-min", type=float, help="bare copper isolation limit in ohms")
    parser.add_argument("--joint-max", type=float, help="assembled continuity limit in ohms")
    parser.add_argument("--bridge-min", type=float, help="assembled short test limit in ohms")
    parser.add_argument("--serial", help="assembly serial number")
    parser.add_argument("--isolated-confirmed", action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    if (args.guard and not args.offline) or (args.unpowered and not args.guard):
        parser.error("Guard requires --offline, --unpowered is only for Guard")
    if args.all_nets and (not args.assembly or args.guard):
        parser.error("--all-nets requires Station --assembly")
    limits = (args.continuity_max, args.isolation_min, args.joint_max, args.bridge_min)
    if any((value is not None) != bool(args.assembly) for value in limits):
        parser.error("provide --assembly and all four resistance limits together")
    if args.simulate:
        if (
            args.fixture
            or args.isolated_confirmed
            or args.serial
            or args.inspection
            or args.assembly
        ):
            parser.error("simulated reports cannot identify physical devices")
    elif args.offline:
        if not args.assembly or not args.serial or args.fixture or args.isolated_confirmed:
            parser.error("offline checks require --assembly, --serial and no hardware")
    elif not (
        args.fixture and args.fixture != args.dut and args.serial and args.isolated_confirmed
    ):
        parser.error("two distinct ports, serial and --isolated-confirmed required")
    report = dict(
        mode="SIMULATION" if args.simulate else "OFFLINE" if args.offline else "BENCH",
        serial=args.serial,
        scope="functional",
        inspection=None,
        revision=GUARD_REVISION if args.guard else service.REVISION,
        procedure="guard-c1" if args.guard else service.PROCEDURE,
        started=datetime.now(UTC).isoformat(),
        result="INCOMPLETE",
        errors=[],
        rows=[],
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    if args.report.exists():
        if not args.simulate:
            parser.error("use a new report path for each physical run")
        previous = json.loads(args.report.read_text())
        if previous.get("mode") != "SIMULATION":
            parser.error("the simulator cannot replace a physical report")
    with args.report.open("w" if args.simulate else "x") as file:
        try:
            run(args, report)
        except InspectionFailure as exc:
            report.update(result="FAIL", errors=str(exc).splitlines())
        except (OSError, ValueError, csv.Error) as exc:
            report.update(result="INCOMPLETE", errors=[str(exc)])
        finally:
            report["finished"] = datetime.now(UTC).isoformat()
            json.dump(report, file, indent=2, allow_nan=False)
            file.write("\n")
    print(
        report["mode"],
        report["scope"],
        report["result"],
        len(report["rows"]),
        "vectors",
        args.report,
    )
    if report["result"] != "PASS":
        if report["rows"]:
            print("Last vector:", report["rows"][-1]["vector"]["name"])
        raise SystemExit(", ".join(report["errors"]))


if __name__ == "__main__":
    main()
