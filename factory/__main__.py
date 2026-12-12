"""Run the isolated Rev D assembly check and save a traceable record."""

import argparse
import json
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

import serial

from . import service
from .inspection import inspect
from .runner import Link, check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--dut", help="isolated service Pico serial port")
    parser.add_argument("--fixture")
    parser.add_argument("--inspection", type=Path, help="completed offline inspection sheet")
    parser.add_argument("--serial", help="assembly serial number")
    parser.add_argument("--isolated-confirmed", action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    if args.simulate:
        if args.fixture or args.isolated_confirmed or args.serial or args.inspection:
            parser.error("simulated reports cannot identify physical devices")
    elif not (
        args.fixture and args.fixture != args.dut and args.serial and args.isolated_confirmed
    ):
        parser.error("two distinct ports, serial and --isolated-confirmed required")
    report = dict(
        mode="SIMULATION" if args.simulate else "BENCH",
        serial=args.serial,
        scope="functional",
        inspection=None,
        revision=service.REVISION,
        procedure=service.PROCEDURE,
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
            with ExitStack() as stack:
                if args.simulate:
                    from sim.assembly import Bench

                    dut, jig = Bench().links()
                else:
                    if args.inspection:
                        report["inspection"] = inspect(args.inspection, args.serial)
                        report["scope"] = "recorded inspection and functional"

                    def connect(path, role):
                        port = stack.enter_context(
                            serial.Serial(path, 115200, timeout=1, write_timeout=1, exclusive=True)
                        )
                        port.reset_input_buffer()
                        return Link(port, role)

                    dut = connect(args.dut, service.DUT)
                    jig = connect(args.fixture, service.JIG)
                check(dut, jig, report)
        except (OSError, ValueError) as exc:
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
