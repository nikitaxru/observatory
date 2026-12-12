"""Identify the two USB peripherals without probing or writing to either COM port."""

import argparse
import json
import re
from pathlib import Path

from serial.tools import list_ports

from .links import unique_fields

ROLES = ("station", "audiostar")


def inventory():
    return [
        {
            "port": p.device,
            "id": f"{p.vid:04X}:{p.pid:04X}" if None not in (p.vid, p.pid) else None,
            "serial": p.serial_number,
        }
        for p in list_ports.comports()
    ]


def validate_cabinet(site):
    cfg = site["cabinet"]
    if not isinstance(cfg, dict) or set(cfg) != {"mode", *ROLES}:
        raise ValueError("expected cabinet mode and two USB identities")
    if cfg["mode"] not in ("ethernet", "usb"):
        raise ValueError("unknown host mode")
    for role in ROLES:
        part = cfg[role]
        if not isinstance(part, dict) or set(part) != {"port", "id", "serial"}:
            raise ValueError("incomplete port profile: " + role)
        if not isinstance(part["port"], str) or not re.fullmatch(r"COM[1-9]\d*", part["port"]):
            raise ValueError("assign the Windows COM port for " + role)
        if not isinstance(part["id"], str) or not re.fullmatch(
            "[0-9A-F]{4}:[0-9A-F]{4}", part["id"]
        ):
            raise ValueError("read the actual USB VID:PID for " + role)
        sn = part["serial"]
        if not isinstance(sn, str) or not sn.strip() or sn != sn.strip():
            raise ValueError("unique USB serial number required for " + role)
    station, audio = cfg["station"], cfg["audiostar"]
    if station["port"] != site["usb"] or audio["port"] == station["port"]:
        raise ValueError("Station port mismatch or shared COM port")
    if station["id"] != "2E8A:0005" or audio["id"] == station["id"]:
        raise ValueError("expected Pico MicroPython CDC and a distinct RS-232 adapter")
    if site["telescope"] != "http://127.0.0.1:11111/api/v1/telescope/0":
        raise ValueError("the selected PC must own the local Meade driver")


def verify(site, ports):
    validate_cabinet(site)
    cfg = site["cabinet"]
    for role in ROLES:
        wanted = cfg[role]
        matches = [p for p in ports if (p["id"], p["serial"]) == (wanted["id"], wanted["serial"])]
        if len(matches) != 1 or matches[0]["port"] != wanted["port"]:
            raise ValueError(role + ": missing, ambiguous or renumbered USB device")
        if sum(p["port"] == wanted["port"] for p in ports) != 1:
            raise ValueError(role + ": ambiguous COM assignment")
    return {"mode": cfg["mode"], "usb_pair_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, help="verify device identities for this PC")
    args = parser.parse_args()
    ports = inventory()
    if not args.site:
        print(json.dumps(ports, indent=2))
        return
    try:
        site = json.loads(
            args.site.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields
        )
        print(json.dumps(verify(site, ports)))
    except (KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
