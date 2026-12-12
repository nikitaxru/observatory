import tempfile
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from firmware.control import Core
from firmware.restart import MARK
from firmware.sensors import delta
from host.api import Dome, server
from host.links import Alpaca, Board
from host.position import request
from host.ring import Check, Decoder, validate_ring
from host.session import Session
from sim.demo import SITE, Lab
from sim.recovery import SEARCH, RestartPlant, displaced
from sim.ring_demo import RING, view
from sim.simulator import EmulatedPort, Plant


class Origin(unittest.TestCase):
    def test_reacquire_zero_without_scale_change(self):
        for start in (50, 310):
            for error in (-12, 12):
                p = displaced(start, error)
                a = p.c.az
                self.assertEqual(p.c.snapshot()["position"]["state"], "estimated")
                self.assertAlmostEqual(delta(p.az - a), error, delta=0.2)
                state = p.action("CAL")
                self.assertFalse(state["fault"] or state["position"]["review"], p.trace)
                self.assertTrue(state["home"])
                self.assertEqual(state["shutter"], "closed")
                self.assertAlmostEqual(state["position"]["correction_deg"], error, delta=0.3)
                self.assertEqual(p.c.rev, SEARCH["ticks"])
                self.assertAlmostEqual(p.c.az % 360, p.az % 360, delta=0.3)
                self.assertFalse(p.c.permit)

    def test_passive_drift_both_directions(self):
        for start, end in [(45, 310), (315, 60)]:
            for error in (2.25, -2.25, 3.75, -3.75, 6, -6, 14, -14):
                p = displaced(start, error)
                initial = p.az
                state = p.action("AZ " + str(end))
                self.assertLess(abs(initial - p.az), 63)
                self.assertFalse(state["fault"], p.trace)
                self.assertEqual(state["shutter"], "closed")
                self.assertTrue(state["position"]["review"])
                self.assertIn(
                    state["position"]["source"], ("missed_reference", "index_disagreement")
                )
                self.assertAlmostEqual(state["position"]["correction_deg"], error, delta=0.5)
                self.assertAlmostEqual(delta(p.az - state["az"]), 0, delta=0.5)
                self.assertFalse(p.advance(5000)["permit"])
                self.assertFalse(p.memory[MARK])
                self.assertEqual(p.tick("OPEN")["reply"], "unsafe")
                self.assertEqual(p.tick("CAL")["reply"], "review_required")
                self.assertEqual(p.tick("ACK")["reply"], "ok")
                self.assertFalse(p.c.permit)
                self.assertTrue(p.advance(1300)["permit"])

    def test_unknown_cold_start_within_index_is_not_drift(self):
        for initial in (-1.18, -1, -0.75, -0.4, 0, 0.4, 0.75, 1, 1.18):
            for start, end in ((45, 310), (315, 55)):
                with self.subTest(initial=initial, start=start):
                    p = displaced(start, 0, initial)
                    s = p.action("AZ " + str(end))
                    self.assertFalse(s["fault"] or s["position"]["review"], p.trace)
                    self.assertEqual(s["shutter"], "open")

    def test_crossing_wrap_and_reversal_without_false_alarm(self):
        p = displaced(45, 0)
        for az in (3, 20, 355, 5, 344, 185, 145, 194, 310, 40):
            s = p.action("AZ " + str(az))
            self.assertFalse(s["fault"] or s["position"]["review"], p.trace)
        self.assertGreaterEqual(s["position"]["checks"], 4)

    def test_uncommissioned_and_interlocked(self):
        p = Plant()
        p.advance(2000)
        self.assertEqual(p.tick("CAL")["reply"], "cannot_calibrate")
        p = displaced(30, 4)
        p.tick("CAL")
        p.advance(1800)
        p.override["key"] = False
        self.assertEqual(p.tick()["fault"], "key_inhibit")
        self.assertFalse(p.c.duty or p.c.relay)
        p.tick("CAL")
        self.assertTrue(p.c.error)

    def test_bad_marker_width(self):
        for v in (0, -1, 8, float("nan")):
            with self.assertRaises(ValueError):
                Core(dict(SEARCH, index_half_deg=v))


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
        self.p = self.lab.plant = RestartPlant()
        self.lab.board = Board(EmulatedPort(self.p))
        self.camera = SimpleNamespace(latest=None)
        self.s = Session(
            self.lab.board,
            (self.lab,) * 4,
            dict(SITE, ring=RING, client_timeout=30, shutdown_s=150),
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
                self.p.slip_deg += 7
                self.p.az += 7
                tripped.append(self.lab.seconds())
            old()
            if self.s.exposing and "abortexposure" not in self.lab.commands:
                az = decoder.read(view(self.p.az % 360, seed=len(sampled)))
                sampled.append(self.lab.seconds())
                self.camera.latest = (self.lab.seconds(), az)

        self.lab.wait = step
        with self.assertRaisesRegex(RuntimeError, "local interlock"):
            self.s.observe([dict(name="M1", ra=5.57556, dec=22.01, frames=1, seconds=8)])
        self.assertFalse(self.s.written)
        self.assertIn("abortexposure", self.lab.commands)
        self.assertTrue(self.lab.values["atpark"])
        self.assertTrue(self.p.c.home and self.p.c.needs_review)
        self.assertEqual(self.p.c.shutter, "closed")
        self.assertEqual(self.p.c.source, "optical_drift")
        self.assertIn("position_drift", self.s.logfile.read_text())
        self.assertEqual(len(sampled), 3)
        self.assertAlmostEqual(sampled[-1] - tripped[0], 0.58, places=3)

    def test_ordinary_capture(self):
        files = self.s.observe([dict(name="M1", ra=5.57556, dec=22.01, frames=1, seconds=2)])
        self.assertEqual(len(files), 1)
        self.assertEqual(self.p.c.shutter, "closed")
        self.assertFalse(self.p.c.needs_review)

    def test_camera_lost(self):
        for _ in range(14):
            self.lab.wait()
            self.s.beat()
        self.s.beat("OPEN")
        for _ in range(38):
            self.lab.wait()
            self.s.beat()
        self.assertTrue(self.s.ready())
        for _ in range(55):
            self.p.advance(180, None)
            self.s.beat()
        self.assertEqual(self.p.c.shutter, "closed")
        self.assertFalse(self.s.ready())

    def test_http_actions(self):
        dome = Dome(self.s)
        with server(dome, 0) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                client = Alpaca(f"http://127.0.0.1:{http.server_port}/api/v1/dome/0")
                self.assertIn("PositionStatus", client.get("supportedactions"))
                client.put("connected", Connected="true")
                for _ in range(15):
                    self.lab.wait()
                    dome.refresh()
                self.assertEqual(request(http.server_port, "calibrate-close"), "started")
                for _ in range(12):
                    self.lab.wait()
                    dome.refresh()
                st = request(http.server_port, "status")
                self.assertEqual(st["position"]["source"], "manual")
                self.assertEqual(st["self_test"], "passed")
                self.assertEqual(st["optical"]["state"], "ok")
                self.assertFalse(st["busy"])
                self.p.tick("DRIFT", good=False)
                for _ in range(12):
                    self.lab.wait()
                    dome.refresh()
                self.assertTrue(self.p.c.needs_review)
                with self.assertRaises(OSError):
                    client.put("action", Action="CalibrateHomeAndClose", Parameters="")
                self.assertEqual(request(http.server_port, "acknowledge"), "acknowledged")
                self.assertFalse(self.p.c.needs_review)
                dome.slaved = True
                with self.assertRaises(OSError):
                    client.put("action", Action="CalibrateHomeAndClose", Parameters="")
            finally:
                http.shutdown()
                worker.join()
