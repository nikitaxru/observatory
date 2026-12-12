import argparse
import json
import time
from pathlib import Path

import serial

from . import program
from .api import serve
from .audiostar import AudioStar
from .config import validate, validate_plan
from .links import Alpaca, Board, unique_fields
from .ring import Camera
from .session import Session
from .weather import Weather


def main():
    parser = argparse.ArgumentParser(description="DDW observation supervisor")
    parser.add_argument("mode", choices=("night", "dome", "program", "follow"))
    parser.add_argument("--site", default="site.json", type=Path)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    site = json.loads(args.site.read_text(), object_pairs_hook=unique_fields)
    try:
        validate(site)
    except (ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    if args.mode == "program":
        if not args.plan:
            parser.error("program requires --plan with explicit UTC windows")
        plan = json.loads(args.plan.read_text(), object_pairs_hook=unique_fields)
        if not program.pending(plan, "observations"):
            print("No new observing windows")
            return
    elif args.mode == "night":
        if not args.plan:
            parser.error("night requires --plan with explicit observing targets")
        plan = validate_plan(json.loads(args.plan.read_text(), object_pairs_hook=unique_fields))
    weather = Weather(site)
    with serial.Serial(
        site["usb"], 115200, timeout=Board.STARTUP_S, write_timeout=Board.REPLY_S, exclusive=True
    ) as usb:
        usb.reset_input_buffer()
        b = Board(usb)
        imager = Alpaca(site["camera"]) if args.mode in ("night", "program") else None
        devices = (Alpaca(site["telescope"]), imager, None, weather)
        audio = AudioStar.for_site(devices[0], site)
        camera = Camera(site["ring"]) if site.get("ring") else None

        def factory():
            return Session(b, devices, site, "observations", ring=camera, audiostar=audio)

        weather.start()
        try:
            if camera:
                camera.thread.start()
            if args.mode == "night":
                factory().observe(plan)
            elif args.mode == "follow":
                factory().follow_external()
            elif args.mode == "program":
                program.run(plan, "observations", factory, time.sleep)
            else:
                serve(factory(), site["port"])
        finally:
            weather.stop()
            if camera:
                camera.stop()


if __name__ == "__main__":
    main()
