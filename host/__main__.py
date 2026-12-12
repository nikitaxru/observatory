import argparse
import json
import sys
from contextlib import ExitStack
from pathlib import Path

import serial

from . import cabinet, lan, program
from .api import serve
from .audiostar import AudioStar
from .config import validate, validate_plan
from .links import Alpaca, Board, unique_fields
from .ring import Camera
from .session import Clock, Session
from .weather import Weather


def controller(stack, site):
    if "lan" in site:
        return lan.connect(stack, site)
    if "cabinet" in site:
        cabinet.verify(site, cabinet.inventory())
    usb = stack.enter_context(
        serial.Serial(
            site["usb"],
            115200,
            timeout=Board.STARTUP_S,
            write_timeout=Board.REPLY_S,
            exclusive=True,
        )
    )
    if "cabinet" in site:
        cabinet.verify(site, cabinet.inventory())
    usb.reset_input_buffer()
    return Board(usb)


def emergency_session(stack, site, root, clock):
    # Closing and stopping must work without a weather broker or a ring camera.
    try:
        board = controller(stack, site)
    except Exception as exc:
        print(f"Emergency stop without dome confirmation: {exc}", file=sys.stderr)
        board = None
    scope = Alpaca(site["telescope"])
    devices = scope, Alpaca(site["camera"]), None, None
    return Session(
        board,
        devices,
        dict(site, ring=None),
        root,
        clock,
        audiostar=AudioStar.for_site(scope, site),
    )


def main():
    parser = argparse.ArgumentParser(description="DDW observation supervisor")
    parser.add_argument("mode", choices=("night", "dome", "program", "follow"))
    parser.add_argument("--site", default="site.json", type=Path)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    site = json.loads(args.site.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    try:
        validate(site)
    except (ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    root = Path("observations")
    with program.owner(root), ExitStack() as stack:
        execute(args, parser, root, site, stack)


def execute(args, parser, root, site, stack):
    stop = None
    if args.mode == "program":
        if not args.plan:
            parser.error("program requires --plan with explicit UTC windows")
        plan = json.loads(args.plan.read_text(), object_pairs_hook=unique_fields)
        stop = program.Stop()
        stop.install(stack)
        clock = Clock()
        if not program.startup(
            plan, root, site, clock, lambda: emergency_session(stack, site, root, clock)
        ):
            print("No new observing windows")
            return
    elif args.mode == "night":
        if not args.plan:
            parser.error("night requires --plan with explicit observing targets")
        plan = validate_plan(json.loads(args.plan.read_text(), object_pairs_hook=unique_fields))
    weather = Weather(site)
    b = controller(stack, site)
    try:
        imager = Alpaca(site["camera"]) if args.mode in ("night", "program") else None
        devices = (Alpaca(site["telescope"]), imager, None, weather)
        audio = AudioStar.for_site(devices[0], site)
        camera = Camera(site["ring"]) if site.get("ring") else None

        def factory():
            return Session(b, devices, site, root, ring=camera, audiostar=audio, stop=stop)

        weather.start()
        if camera:
            camera.thread.start()
            stack.callback(camera.stop)
        if args.mode == "night":
            factory().observe(plan)
        elif args.mode == "follow":
            factory().follow_external()
        elif args.mode == "program":
            program.run(plan, root, factory, stop.sleep)
        else:
            serve(factory(), site["port"])
    finally:
        weather.stop()


if __name__ == "__main__":
    main()
