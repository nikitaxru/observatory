"""Entire virtual night, including the board wire protocol and FITS writer."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from host.links import Board
from host.session import Session
from host.sky import Sky

from .simulator import EmulatedPort, Plant

SITE = dict(
    lat=55.0,
    lon=37.0,
    height=150,
    radius=2.5,
    offset=[0.12, -0.08, 0.1],
    slit_tol=2.0,
    track_start=1.25,
    lead_s=20,
    cloud_max=30,
    point_tol=0.5,
    alt_min=20,
    alt_max=83,
    sun_max=-12,
    wind_max=8,
    humidity_max=85,
    age_max=45,
    max_session_s=600,
    wait_s=30,
    slew_timeout=80,
    shutdown_s=75,
    simulate=True,
)


class Lab:
    def __init__(self):
        self.plant = Plant()
        self.sky = Sky(SITE)
        self.origin = datetime(2026, 12, 12, 20, tzinfo=timezone.utc)
        self.commands = []
        self.values = dict(
            connected=True,
            canabortexposure=True,
            numx=3,
            numy=2,
            camerastate=0,
            cansettracking=True,
            issafe=True,
            humidity=50,
            windgust=4,
            rainrate=0,
            timesincelastupdate=1,
            alignmentmode=1,
            canpark=True,
            canunpark=True,
            canslewasync=True,
            sitelatitude=SITE["lat"],
            sitelongitude=SITE["lon"],
            atpark=True,
            tracking=True,
            equatorialsystem=2,
            imagearray=[[12, 15], [23, 20], [16, 71]],
        )
        self.arrive = self.ready = 0
        self.target = dict(ra=5, dec=20)
        self.board = Board(EmulatedPort(self.plant))

    def seconds(self):
        return self.plant.c.now / 1000

    def wait(self):
        self.plant.advance(180, None)

    def utc(self):
        return self.origin + timedelta(seconds=self.seconds())

    def get(self, name, **params):
        if name == "utcdate":
            return self.utc().isoformat()
        if name == "slewing":
            return self.arrive > self.seconds()
        if name == "imageready":
            return self.ready > 0 and self.seconds() >= self.ready
        if name == "camerastate" and self.ready > self.seconds():
            return 2
        if name in ("altitude", "azimuth"):
            return self.sky.coordinates(self.target, self.utc(), 2)[2 if name == "altitude" else 3]
        return self.values[name]

    def put(self, name, **params):
        self.commands.append(name)
        if name in ("park", "unpark"):
            self.values["atpark"] = name == "park"
        elif name == "slewtocoordinatesasync":
            self.target = dict(ra=params["RightAscension"], dec=params["Declination"])
            self.arrive = self.seconds() + 2
        elif name == "startexposure":
            self.ready = self.seconds() + params["Duration"]
            self.values["lastexposurestarttime"] = self.utc().isoformat()
        elif name == "abortexposure":
            self.ready = 0
        elif name == "tracking":
            self.values["tracking"] = params["Tracking"] == "true"
        elif name == "abortslew":
            self.arrive = 0
        else:
            raise ValueError(name)

    def session(self, out):
        return Session(self.board, (self,) * 4, SITE, out, self)


if __name__ == "__main__":
    lab = Lab()
    session = lab.session("build/demo")
    with open(Path("examples/plan.json")) as f:
        files = session.observe(json.load(f))
    print(session.logfile.read_text())
    print("Simulated frames:", len(files))
