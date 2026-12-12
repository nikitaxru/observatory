import unittest

from sim.pico import replay


class WdtBoot(unittest.TestCase):
    def test_actual_main(self):
        for initial in (0, 0.5, 1):
            result = replay(lambda _: 65, initial)
            self.assertEqual(result["position"], 0)
            self.assertEqual(result["started"], bool(initial))
            self.assertTrue(result["rearmed"])

    def test_key_irq_and_resistance(self):
        for probe, lost in [(65, True), (815, False), (0, False), (929, False)]:
            result = replay(lambda _: probe, trip=lost)
            self.assertFalse(result["started"] or result["rearmed"])
            self.assertIsNone(result["relay_ms"])
            self.assertEqual(result["position"], 1)

    def test_fixture_blocks_watchdog_recovery(self):
        result = replay(lambda _: 65, fixture=True)
        self.assertFalse(result["started"] or result["rearmed"])
        self.assertEqual(result["position"], 1)
