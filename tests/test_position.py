import json
import tempfile
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from firmware.sensors import delta
from host.api import Dome, server
from host.links import Alpaca
from host.ring import Check, Decoder, validate_ring
from host.session import Session
from sim.demo import SITE, Lab
from sim.ring_demo import RING, view


class Optical(unittest.TestCase):
    def test_absolute_wrap_and_invalid_marks(self):
        for r in (RING, dict(RING, direction=-1, zero_deg=61)):
            d = Decoder(r)
            for az in [0, 0.2, 23, 188.7, 359.9]:
                self.assertAlmostEqual(delta(d.read(view(az, r)) - az), 0, delta=0.06)
            self.assertIsNone(d.read(np.zeros((240, 640), np.uint8)))
            self.assertIsNone(d.read(view(1)[:, :500]))
        self.assertIsNone(Decoder(RING).read(view(2, skip=0)))
        self.assertIsNone(Decoder(dict(RING, pitch_px=115)).read(view(1)))

    def test_config(self):
        validate_ring(RING, 2, 1.25)
        for field, value in [
            ("threshold_deg", 1),
            ("timeout_s", 0),
            ("camera", "0"),
            ("commissioned", False),
        ]:
            with self.assertRaises(ValueError):
                validate_ring(dict(RING, **{field: value}), 2, 1.25)

    def test_fresh_votes_and_settling(self):
        source = SimpleNamespace(latest=None)
        check = Check(RING, source)
        st = dict(az=359.9, busy=False)
        self.assertEqual(check.update(1, st)["state"], "waiting")

        def sample(t, a):
            source.latest = (t, a)
            return check.update(t, st)["state"]

        self.assertEqual(sample(1.1, 0.1), "ok")
        self.assertEqual(sample(1.2, 14), "suspect")
        self.assertEqual(check.update(1.3, st)["state"], "suspect")
        self.assertEqual(sample(1.4, 14), "suspect")
        self.assertEqual(sample(1.5, 0.1), "ok")
        self.assertEqual(check.update(3.1, st)["state"], "lost")
        st["busy"] = True
        self.assertEqual(sample(4, 32), "moving")
        st["busy"] = False
        self.assertEqual(sample(5, 32), "waiting")
        self.assertEqual(sample(5.1, 32), "suspect")
        self.assertEqual(sample(5.2, 32), "suspect")
        self.assertEqual(sample(5.3, 32), "drift")


class Station(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.lab = Lab()
        self.p = self.lab.plant
        self.camera = SimpleNamespace(latest=None)
        self.s = Session(
            self.lab.board,
            (self.lab, self.lab, self.lab.weather),
            dict(SITE, ring=RING, client_timeout=30, shutdown_s=300),
            self.dir.name,
            self.lab,
            ring=self.camera,
        )
        old = self.lab.wait

        def wait():
            old()
            self.camera.latest = (self.lab.seconds(), self.p.az % 360)

        self.lab.wait = wait

    def test_normal_and_drift_mid_exposure(self):
        old = self.lab.wait
        tripped = []
        decoder = Decoder(RING)
        sampled = []

        def step():
            if self.s.exposing and not tripped:
                self.p.az += 7
                tripped.append(self.lab.seconds())
            old()
            if self.s.exposing and "abortexposure" not in self.lab.commands:
                az = decoder.read(view(self.p.az % 360, seed=len(sampled)))
                sampled.append(self.lab.seconds())
                self.camera.latest = (self.lab.seconds(), az)

        self.lab.wait = step
        with self.assertRaises(RuntimeError):
            self.s.observe([dict(name="M1", ra=5.57556, dec=22.01, frames=1, seconds=8)])
        self.assertFalse(self.s.written)
        self.assertIn("abortexposure", self.lab.commands)
        self.assertTrue(self.lab.values["atpark"])
        self.assertTrue(self.lab.secured() and self.p.at_home())
        self.assertIn("position_drift", self.s.logfile.read_text())
        self.assertEqual(len(sampled), 3)
        self.assertAlmostEqual(sampled[-1] - tripped[0], 0.58, delta=0.05)

    def test_ordinary_capture(self):
        files = self.s.observe([dict(name="M1", ra=5.57556, dec=22.01, frames=1, seconds=2)])
        self.assertEqual(len(files), 1)
        self.assertTrue(self.lab.secured())

    def test_camera_lost(self):
        self.s.wait_conditions()
        self.s.active = False
        self.s.open_shutter()
        self.s.until(self.s.ready, 5)
        for _ in range(100):
            self.lab.dome.run(180)
            self.lab.publish()
            self.s.beat()
        self.assertTrue(self.lab.secured())
        self.assertFalse(self.s.ready())

    def test_position_status_is_the_only_action(self):
        dome = Dome(self.s)
        with server(dome, 0) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                client = Alpaca(f"http://127.0.0.1:{http.server_port}/api/v1/dome/0")
                self.assertEqual(client.get("supportedactions"), ["PositionStatus"])
                client.put("connected", Connected="true")
                for _ in range(15):
                    self.lab.wait()
                    dome.refresh()
                st = json.loads(client.put("action", Action="PositionStatus", Parameters=""))
                self.assertEqual(st["position"]["source"], "plates")
                self.assertEqual(st["self_test"], "ok")
                self.assertEqual(st["optical"]["state"], "ok")
                self.assertFalse(st["busy"])
                with self.assertRaises(OSError):
                    client.put("action", Action="CalibrateHomeAndClose", Parameters="")
            finally:
                http.shutdown()
                worker.join()
