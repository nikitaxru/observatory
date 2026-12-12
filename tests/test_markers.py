import unittest

from firmware.control import Core
from firmware.sensors import Marks, delta
from sim.recovery import SEARCH, RestartPlant

MARKS = tuple(7.5 + 15 * i + (2 if i % 5 == 2 else 0) for i in range(24))
CFG = dict(SEARCH, marks_deg=MARKS, mark_window_deg=1.5)


class MagneticDome(RestartPlant):
    def __init__(self):
        super().__init__()
        self.c = Core(CFG)
        self.magnets = MARKS

    def inputs(self):
        state = super().inputs()
        if "mark" not in state:
            state["mark"] = any(abs(delta(self.az - m)) <= 0.55 for m in self.magnets)
        return state


class Hall(unittest.TestCase):
    def setUp(self):
        self.p = MagneticDome()
        self.p.advance(2000)

    def test_full_turn_forward_and_reverse(self):
        p = self.p
        p.action("OPEN")
        for angle in (91, 179, 270, 0, 270, 182, 90, 0):
            s = p.action("AZ " + str(angle))
            self.assertFalse(s["fault"] or s["position"]["review"], p.trace)
        self.assertEqual(s["position"]["magnetic"]["passes"], 48)
        self.assertEqual(s["shutter"], "open")

    def test_midsector_slip_is_not_instantaneous(self):
        p = self.p
        p.action("OPEN")
        p.action("AZ 15")
        p.az += 4
        p.slip_deg += 4
        self.assertFalse(p.advance(1000)["position"]["review"])
        s = p.action("AZ 38")
        self.assertTrue(s["home"] and s["position"]["review"])
        self.assertEqual(s["position"]["source"], "marker_unexpected")
        self.assertEqual(s["shutter"], "closed")
        self.assertFalse(p.c.relay or p.c.duty)
        self.assertAlmostEqual(s["position"]["correction_deg"], 4, delta=0.4)

    def test_cable_break_and_stuck(self):
        p = self.p
        p.action("OPEN")
        p.override["mark"] = False
        s = p.action("AZ 50")
        self.assertEqual(s["position"]["source"], "marker_missing")
        self.assertEqual(s["shutter"], "closed")
        p.override["mark"] = True
        self.assertEqual(p.tick("ACK")["reply"], "marker_stuck")
        self.assertFalse(p.c.permit)

    def test_short_noise_does_not_rehome(self):
        p = self.p
        p.override["mark"] = True
        p.tick()
        del p.override["mark"]
        self.assertTrue(p.tick()["permit"])
        self.assertFalse(p.c.recovering)

    def test_no_detection_on_identical_pitch_until_asymmetry(self):
        p = self.p
        p.action("OPEN")
        p.action("AZ 15")
        p.az += 15
        p.slip_deg += 15
        # Actual 39.5 deg checkpoint and expected 22.5 deg are 2 deg out of phase.
        s = p.action("AZ 55")
        self.assertTrue(s["position"]["review"])
        self.assertIn(s["position"]["source"], ["marker_unexpected", "marker_missing"])
        self.assertEqual(s["shutter"], "closed")

    def test_reversing_inside_window(self):
        p = self.p
        for angle in (7, 2, 8, 3, 355, 352, 2):
            s = p.action("AZ " + str(angle))
            self.assertFalse(s["fault"] or s["position"]["review"], p.trace)

    def test_invalid_installations(self):
        for angles in ((), (3, 20), (15, 16), (25, 24), (40, 359)):
            with self.assertRaises(ValueError):
                Core(dict(CFG, marks_deg=angles))
        with self.assertRaises(ValueError):
            Core(dict(CFG, recovery_verified=False))
        m = Marks(CFG)
        self.assertEqual(m.read(10, False, 0), "marker_sampling")
