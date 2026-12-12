"""Opt-in Meade Generic standby. Keep one instance for the driver's entire lifetime."""

import argparse
import json
import re
import time
from pathlib import Path

from .links import Alpaca, unique_fields

MODES = {"altaz": "A", "polar": "P"}


def validate_profile(profile):
    if profile is None:
        return
    if (
        not isinstance(profile, dict)
        or set(profile) != {"alignment", "standby_verified"}
        or not isinstance(profile["alignment"], str)
        or profile["alignment"] not in MODES
        or profile["standby_verified"] is not True
    ):
        raise ValueError("AudioStar requires verified standby and altaz or polar alignment")


def status(telescope):
    # Meade Generic handles GW as a special three-character response.
    # No raw handbox pass-through and no arbitrary user-supplied commands.
    return telescope.put("commandstring", Command="GW", Raw="false")


def alignment(reply):
    if not isinstance(reply, str) or not re.fullmatch("[AP][TN][123]", reply):
        raise RuntimeError("AudioStar: missing star alignment or unsupported GW status")
    return reply


class AudioStar:
    def __init__(self, telescope, profile):
        validate_profile(profile)
        self.telescope = telescope
        self.mode = MODES[profile["alignment"]]
        self.stars = None
        self.can_resume = False

    @classmethod
    def for_site(cls, telescope, cfg):
        settings = cfg.get("audiostar")
        return None if settings is None else cls(telescope, settings)

    def capabilities(self):
        t = self.telescope
        if t.get("connected") is not True or t.get("cansettracking") is not True:
            raise RuntimeError("AudioStar: tracking control required")
        if t.get("atpark") is not False:
            raise RuntimeError(
                "AudioStar: parked or park status unavailable, manual restart required"
            )

    def verify(self, tracking):
        code = alignment(status(self.telescope))
        if code[0] != self.mode or self.stars is not None and code[2] != self.stars:
            raise RuntimeError("AudioStar: alignment changed")
        if code[1] != ("T" if tracking else "N"):
            raise RuntimeError("AudioStar: inconsistent tracking state")
        if tracking:
            self.stars = code[2]

    def stop(self):
        """Remember only a confirmed, aligned tracking state stopped by this process."""
        self.can_resume = False
        self.capabilities()
        try:
            self.verify(True)
        finally:
            # Even an invalid alignment must not leave the drive tracking.
            self.telescope.put("tracking", Tracking="false")

    def resume(self):
        if not self.can_resume:
            raise RuntimeError("AudioStar: no verified standby in this process")
        self.can_resume = False
        self.capabilities()
        self.verify(False)
        self.telescope.put("tracking", Tracking="true")

    def resting(self):
        t = self.telescope
        if (
            t.get("connected") is not True
            or t.get("atpark") is not False
            or t.get("tracking") is not False
        ):
            return False
        self.verify(False)
        return True


def diagnose(telescope):
    """Collect evidence without connecting the driver or modifying mount state."""
    data = {}
    errors = {}
    if telescope.get("connected") is not True:
        raise RuntimeError("connect the telescope in ASCOM first")
    for key in (
        "name",
        "driverversion",
        "interfaceversion",
        "canpark",
        "canunpark",
        "cansettracking",
        "canslewasync",
        "equatorialsystem",
        "alignmentmode",
        "atpark",
        "slewing",
        "tracking",
        "utcdate",
        "sitelatitude",
        "sitelongitude",
        "rightascension",
        "declination",
        "azimuth",
        "altitude",
        "GW",
    ):
        try:
            if key == "GW":
                data[key] = status(telescope)
                alignment(data[key])
            else:
                data[key] = telescope.get(key)
        except (OSError, RuntimeError, ValueError) as exc:
            errors[key] = str(exc)
    return dict(readings=data, errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Read Meade Generic status, no movement or settings"
    )
    parser.add_argument("--site", type=Path, default=Path("site.json"))
    args = parser.parse_args()
    url = json.loads(args.site.read_text(), object_pairs_hook=unique_fields)["telescope"]
    start = time.monotonic()
    report = diagnose(Alpaca(url))
    report["elapsed_s"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, indent=2, allow_nan=False))
    if report["errors"]:
        raise SystemExit(1)
