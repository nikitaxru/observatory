import unittest

from sim.marker_compare import PAIRED, REGULAR, STAGGERED, distance, sweep
from tests.test_markers import MARKS


class MarkerComparison(unittest.TestCase):
    def test_maps_match_real_test_fixture(self):
        self.assertEqual(STAGGERED, MARKS)
        for direction in (-1, 1):
            for angles in (REGULAR, STAGGERED, PAIRED):
                for identified in (False, True):
                    self.assertIsNone(distance(0, direction, 0, angles, identified))

    def test_one_interval_aliases_only_the_uniform_map(self):
        for slip in (-15, 15):
            rows = list(sweep(slip))
            self.assertEqual(len(rows), 48)
            for _, _, _, uniform, staggered, uid, paired in rows:
                self.assertIsNone(uniform)
                self.assertGreater(staggered, 0)
                self.assertLessEqual(staggered, 55)
                self.assertLessEqual(paired, 15)
                self.assertGreater(uid, 0)
                self.assertLessEqual(uid, 9.5)

    def test_identified_checkpoint_across_north(self):
        self.assertEqual(distance(0, -1, -15, STAGGERED, True), 5.5)
        self.assertEqual(distance(0, 1, 15, STAGGERED, True), 7.5)
        self.assertEqual(distance(345, 1, 15, STAGGERED, True), 7.5)

    def test_small_slip_is_visible_without_a_uid(self):
        for slip in (-4, 4):
            for _, _, _, uniform, staggered, _, paired in sweep(slip):
                self.assertLess(uniform, 15)
                self.assertLess(staggered, 15)
                self.assertLess(paired, 20)

    def test_unique_ordered_gaps_including_wrap(self):
        for angles in (PAIRED, PAIRED[::-1]):
            gaps = [(b - a) % 360 for a, b in zip(angles, angles[1:] + angles[:1])]
            self.assertEqual(len(set(zip(gaps, gaps[1:] + gaps[:1]))), 24)
            self.assertTrue(all(7.5 <= min(g, 360 - g) <= 22.5 for g in gaps))

    def test_paired_layout_in_motion(self):
        from firmware.control import Core
        from tests.test_markers import CFG, MagneticDome

        plant = MagneticDome()
        plant.magnets = PAIRED
        plant.c = Core(dict(CFG, marks_deg=PAIRED))
        plant.advance(2000)
        plant.action("OPEN")
        for az in (91, 179, 270, 0, 270, 182, 90, 0):
            result = plant.action(f"AZ {az}")
            self.assertFalse(result["fault"] or result["position"]["review"], plant.trace)
        self.assertEqual(result["position"]["magnetic"]["passes"], 48)
        plant.action("AZ 30")
        plant.az += 15
        plant.slip_deg += 15
        result = plant.action("AZ 70")
        self.assertIn(result["position"]["source"], ("marker_unexpected", "marker_missing"))
        self.assertTrue(result["position"]["review"])
        self.assertEqual(result["shutter"], "closed")
