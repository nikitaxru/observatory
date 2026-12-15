"""The observing program drives the real board firmware over the modelled LAN."""

import json
import tempfile
import unittest
from pathlib import Path

from host.links import Board
from host.session import Session
from sim.demo import SITE, Lab
from sim.f1 import Dome

BOARD_ID = "f100246f28010203"
PLAN = json.loads(Path("examples/plan.json").read_text())


class DomePort:
    """The PC end of the socket. Waiting for a reply runs the firmware."""

    def __init__(self, dome):
        self.dome = dome
        dome.until(lambda: dome.plant.wiz.connect(0), 5000)

    def write(self, data):
        self.dome.plant.wiz.send(0, data)
        return len(data)

    def read_until(self, size):
        socket = self.dome.plant.wiz.sockets[0]
        self.dome.until(lambda: b"\n" in socket["out"], int(self.timeout * 1000))
        line, _, socket["out"] = socket["out"].partition(b"\n")
        self.dome.server.heard = self.dome.plant.us // 1000
        return line + b"\n"


class NightLab(Lab):
    def __init__(self, dome):
        self.dome = dome
        super().__init__()
        dome.server.online = False
        dome.start()
        self.board = Board(DomePort(dome), board_id=BOARD_ID)

    def seconds(self):
        return self.dome.plant.us / 1e6

    def wait(self):
        self.dome.run(180)


class NightTests(unittest.TestCase):
    def setUp(self):
        self.lab = NightLab(Dome())
        out = self.enterContext(tempfile.TemporaryDirectory())
        self.session = Session(self.lab.board, (self.lab,) * 4, SITE, out, self.lab)

    def test_plan_is_observed_and_the_dome_closes(self):
        self.assertEqual(len(self.session.observe(PLAN)), 3)
        self.assertTrue(self.session.shutdown_ok)
        self.assertEqual(self.lab.dome.plant.shutter, 0)

    def test_dome_closes_itself_when_the_server_dies_during_an_exposure(self):
        dome = self.lab.dome

        def dies(*_):
            raise SystemExit

        self.session.exposure_ready = self.session.shutdown = dies
        with self.assertRaises(SystemExit):
            self.session.observe(PLAN)
        self.assertEqual(dome.plant.shutter, 1)
        dome.run(120000)
        self.assertEqual(dome.plant.shutter, 0)
        self.assertTrue(dome.site.snapshot()["shutter_confirmed"])


if __name__ == "__main__":
    unittest.main()
