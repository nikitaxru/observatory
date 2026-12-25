import argparse
import sys
from contextlib import ExitStack
from pathlib import Path

import serial

from . import lan, program
from .api import serve
from .audiostar import AudioStar
from .config import validate, validate_closing, validate_plan
from .links import Alpaca, Board, read_json
from .ring import Camera
from .session import Clock, Session
from .standby import DomeStop
from .weather import Weather


def controller(stack, site):
    if "lan" in site:
        return lan.connect(stack, site)
    usb = stack.enter_context(
        serial.Serial(
            site["usb"],
            115200,
            timeout=Board.STARTUP_S,
            write_timeout=Board.REPLY_S,
            exclusive=True,
        )
    )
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
    devices = scope, Alpaca(site["camera"]), None
    return Session(
        board,
        devices,
        dict(site, ring=None),
        root,
        clock,
        audiostar=AudioStar.for_site(scope, site),
    )


def close_dome(stack, site):
    """Close without a telescope, a camera or weather. A latched fault gets one restart."""
    clock = Clock()
    try:
        closing = DomeStop(controller(stack, site))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Dome not confirmed closed: {exc}") from exc
    closing.wait(clock, clock.seconds() + site["shutdown_s"])
    if not closing.closed:
        raise SystemExit(f"Dome not confirmed closed: {closing.error or 'time is up'}")
    print("Dome closed")


def main():
    parser = argparse.ArgumentParser(description="DDW observation supervisor")
    parser.add_argument("mode", choices=("night", "dome", "program", "follow", "close"))
    parser.add_argument("--site", default="site.json", type=Path)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    site = read_json(args.site)
    try:
        (validate_closing if args.mode == "close" else validate)(site)
    except (ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    root = Path("observations")
    with program.owner(root), ExitStack() as stack:
        if args.mode == "close":
            close_dome(stack, site)
        else:
            execute(args, parser, root, site, stack)


def execute(args, parser, root, site, stack):
    stop = program.Stop()
    stop.install(stack)
    if args.mode == "program":
        if not args.plan:
            parser.error("program requires --plan with explicit UTC windows")
        plan = read_json(args.plan)
        clock = Clock()
        if not program.startup(
            plan, root, site, clock, lambda: emergency_session(stack, site, root, clock)
        ):
            print("No new observing windows")
            return
    elif args.mode == "night":
        if not args.plan:
            parser.error("night requires --plan with explicit observing targets")
        plan = validate_plan(read_json(args.plan))
    weather = Weather(site)
    b = controller(stack, site)
    try:
        imager = Alpaca(site["camera"]) if args.mode in ("night", "program") else None
        devices = (Alpaca(site["telescope"]), imager, weather)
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
