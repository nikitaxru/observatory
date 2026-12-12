"""Local Meade Generic behaviour model. No hardware access or copied driver code."""

import json
import math
import tempfile
from datetime import timedelta
from pathlib import Path

from astropy.io import fits
from astropy.time import Time

from firmware.sensors import delta
from host.audiostar import diagnose
from host.links import secured
from host.program import run
from host.sky import slit

from .demo import SITE
from .network_demo import Observatory, loopback

PROFILE = {"alignment": "polar", "standby_verified": True}


class AudioStarLab(Observatory):
    """Model the Meade driver's early AtPark, absence of Unpark, and cached mode."""

    def __init__(self, mode="P"):
        super().__init__()
        self.mode = mode
        self.saved_mode = "A"
        self.stars = "1"
        self.values.update(
            name="Simulated Meade Generic",
            driverversion="simulation",
            interfaceversion=3,
            alignmentmode=int(mode == "P"),
            equatorialsystem=1,
            atpark=False,
            canunpark=False,
            tracking=True,
        )
        self.idle_since = None
        self.track_commands = []
        self.park_complete = None
        self.frame_errors = []

    def sidereal(self):
        return float(
            Time(self.utc()).sidereal_time("apparent", longitude=self.values["sitelongitude"]).hour
        )

    def ra(self):
        # While the drives are stopped hour angle stays fixed, RA changes.
        return (
            self.target["ra"]
            + (self.sidereal() - self.idle_since if self.idle_since is not None else 0)
        ) % 24

    def horizontal(self):
        # Independent spherical trig cross-check against the host TETE -> AltAz transform.
        hour = math.radians(15 * (self.sidereal() - self.ra()))
        lat, dec = map(math.radians, (self.values["sitelatitude"], self.target["dec"]))
        east = -math.cos(dec) * math.sin(hour)
        north = math.cos(lat) * math.sin(dec) - math.sin(lat) * math.cos(dec) * math.cos(hour)
        up = math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(hour)
        return math.degrees(math.atan2(east, north)) % 360, math.degrees(math.asin(up))

    def get(self, name, **params):
        if name in self.metadata:
            return self.metadata[name]
        if name == "rightascension":
            return self.ra()
        if name == "declination":
            return self.target["dec"]
        if name in ("azimuth", "altitude"):
            return self.horizontal()[int(name == "altitude")]
        if name == "alignmentmode":
            return int(self.mode == "P")
        return super().get(name, **params)

    def dispatch(self, kind, name, fields, write):
        if kind == "telescope":
            if name == "commandstring":
                if not write or fields.get("command") != "GW" or fields.get("raw") != "false":
                    raise ValueError("only the GW status query is modeled")
                code = self.mode + ("T" if self.values["tracking"] else "N") + self.stars
                return self.metadata.get("GW", code)
            if not write and name in (
                "name",
                "driverversion",
                "interfaceversion",
                "rightascension",
                "declination",
            ):
                return self.get(name)
        return super().dispatch(kind, name, fields, write)

    def put(self, name, **params):
        if name == "unpark":
            raise ValueError("AudioStar cannot unpark via Meade Generic")
        if name == "park":
            self.commands.append(name)
            self.values.update(atpark=True, tracking=False)
            self.park_complete = self.seconds() + 15
            return
        if name == "tracking":
            if self.get("atpark") or self.get("slewing") or not self.get("cansettracking"):
                raise ValueError("tracking control unavailable")
            desired = params["Tracking"] == "true"
            if desired:
                self.mode = self.saved_mode
                self.target["ra"] = self.ra()
                self.idle_since = None
            else:
                self.saved_mode = self.mode
                self.idle_since = self.sidereal()
            self.track_commands.append(desired)
        if name == "startexposure":
            if not self.get("tracking") or self.get("atpark"):
                raise ValueError("not tracking")
            self.frame_errors.append(abs(delta(slit(*self.horizontal(), SITE) - self.plant.az)))
        super().put(name, **params)

    def sleep_closed(self, seconds):
        assert secured(self.plant.c.snapshot())
        assert not self.values["tracking"] and not self.values["atpark"] and not self.get("slewing")
        self.origin += timedelta(seconds=seconds)


def demo():
    program = json.loads(Path("examples/program.example.json").read_text())
    lab = AudioStarLab()
    with (
        tempfile.TemporaryDirectory() as root,
        loopback(lab, root, {"audiostar": PROFILE}) as factory,
    ):
        status = diagnose(factory().telescope)
        assert not status["errors"] and status["readings"]["GW"] == "PT1"
        assert not lab.commands
        rows = run(program, root, factory, lab.sleep_closed)
        assert [r["state"] for r in rows] == ["complete", "complete"]
        assert all(r["shutdown_ok"] for r in rows)
        assert not lab.requests["park"] and not lab.requests["unpark"]
        assert lab.track_commands == [False, True, False, True, False]
        assert secured(lab.plant.c.snapshot())
        for row in rows:
            for frame in row["files"]:
                with fits.open(Path(root) / frame, checksum=True) as hdus:
                    assert hdus[0].header["SIMULATE"] and hdus[0].verify_checksum() == 1
        frames = sum(len(r["files"]) for r in rows)
        assert frames == len(lab.frame_errors) == 3
        assert max(lab.frame_errors) <= SITE["slit_tol"]
        result = dict(
            simulation=True,
            model="Meade Generic / AudioStar",
            initial=status["readings"],
            windows=[row["id"] for row in rows],
            verified_fits=frames,
            frame_errors_deg=lab.frame_errors,
            slit_tolerance_deg=SITE["slit_tol"],
            tracking=lab.track_commands,
            requests=lab.requests,
            parked=lab.get("atpark"),
            closed=secured(lab.plant.c.snapshot()),
        )
        Path("build/audiostar.json").write_text(json.dumps(result, indent=2) + "\n")
        print(
            f"AudioStar model: {len(rows)} windows, {frames} FITS, no Park/Unpark, tracking off, closed"
        )


if __name__ == "__main__":
    demo()
