"""Entire virtual night on the real board firmware, including its LAN protocol and FITS files."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from host.links import Board, secured
from host.session import Session
from host.sky import Sky
from host.weather import Weather

from .f1 import Dome

BOARD_ID = "f100246f28010203"
SITE = dict(
    lat=55.0,
    lon=37.0,
    height=150,
    radius=2.5,
    offset=[0.12, -0.08, 0.1],
    slit_tol=4.0,
    track_start=2.5,
    lead_s=20,
    cloud_max=30,
    point_tol=0.5,
    alt_min=20,
    alt_max=83,
    sun_max=-12,
    wind_max=8,
    humidity_max=85,
    age_max=45,
    clear_s=0,
    max_session_s=600,
    wait_s=30,
    slew_timeout=80,
    shutdown_s=75,
    simulate=True,
)


class DomePort:
    """The PC end of the dome socket. Waiting for a reply runs the firmware."""

    def __init__(self, dome):
        self.dome = dome
        self.wiz = dome.plant.wiz
        self.timeout = Board.REPLY_S
        self.open()

    def open(self):
        self.wait(lambda: self.wiz.connect(0), Board.STARTUP_S)

    def close(self):
        self.wiz.hang_up(0)

    def wait(self, test, seconds):
        end = self.dome.plant.us + seconds * 1e6
        while not test():
            if self.dome.plant.us >= end:
                raise TimeoutError("LAN frame deadline")
            self.dome.cycle()

    def write(self, data):
        if not self.wiz.established(0):
            raise ConnectionError("station disconnected")
        self.wiz.send(0, data)
        return len(data)

    def read_until(self, size):
        self.wait(lambda: b"\n" in self.wiz.sockets[0]["out"], self.timeout)
        socket = self.wiz.sockets[0]
        line, _, socket["out"] = socket["out"].partition(b"\n")
        self.dome.server.heard = self.dome.plant.us // 1000
        return line + b"\n"


class Lab:
    def __init__(self, dome=None):
        self.dome = dome or Dome()
        self.dome.server.online = False
        self.dome.start()
        self.plant = self.dome.plant
        self.sky = Sky(SITE)
        self.origin = datetime(2026, 12, 12, 20, tzinfo=timezone.utc)
        self.origin -= timedelta(seconds=self.seconds())
        self.commands = []
        self.values = dict(
            connected=True,
            canabortexposure=True,
            numx=3,
            numy=2,
            camerastate=0,
            cansettracking=True,
            rainrate=0,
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
        self.weather = Weather(SITE, self.seconds, self.utc)
        self.board = self.connect()

    def connect(self):
        return Board(DomePort(self.dome), board_id=BOARD_ID)

    def seconds(self):
        return self.plant.us / 1e6

    def wait(self):
        self.dome.run(180)
        self.publish()

    def publish(self):
        self.weather.receive(
            json.dumps(
                dict(
                    utc=self.utc().isoformat(),
                    rain_mm_h=self.values["rainrate"],
                    gust_m_s=3,
                    humidity_pct=60,
                    cloud_pct=5,
                )
            )
        )

    def action(self, command):
        """Move the dome past the host, as an earlier session would have left it."""
        while not self.board.exchange(True)["permit"]:
            self.dome.run(180)
        state = self.board.exchange(True, command)
        while state["busy"]:
            self.dome.run(180)
            state = self.board.exchange(True)
        return state

    def secured(self):
        return secured(self.dome.site.snapshot())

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
        return Session(self.board, (self, self, self.weather), SITE, out, self)


if __name__ == "__main__":
    lab = Lab()
    session = lab.session("build/demo")
    with open(Path("examples/plan.json")) as f:
        files = session.observe(json.load(f))
    print(session.logfile.read_text())
    print("Simulated frames:", len(files))
