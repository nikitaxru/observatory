"""Power-on diagnostics use the real controller and never move the plant."""

import unittest

from firmware.control import Core
from host.links import Board
from sim.simulator import SIM, EmulatedPort, Plant


class Startup(unittest.TestCase):
    def test_observe_before_accepting_commands(self):
        plant = Plant()
        for _ in range(24):
            status = plant.tick("OPEN")
            self.assertEqual(status["self_test"], "pending")
            self.assertFalse(plant.c.relay or plant.c.duty or plant.c.permit)
        self.assertEqual(plant.tick()["self_test"], "passed")
        self.assertFalse(plant.c.goal or plant.c.permit)
        self.assertEqual(Board(EmulatedPort(plant)).exchange(False)["self_test"], "passed")

    def test_boot_faults_are_latched(self):
        for override, expected in [
            ({"az_mv": 21}, "current_while_off"),
            ({"sh_mv": 21}, "current_while_off"),
            ({"opened": True}, "contradictory_limits"),
            ({"safe": False}, "inhibit"),
            ({"j1_ok": False}, "j1_power"),
            ({"sh_ok": False}, "inhibit"),
            ({"az_ok": False}, "inhibit"),
            ({"bad_encoder": True}, "quadrature"),
            ({"proof": True}, "selector"),
            ({"probe_mv": 0}, "dsr_or_probe"),
            ({"probe_mv": 930}, "manual_home_required"),
        ]:
            with self.subTest(inputs=override):
                plant = Plant()
                plant.override.update(override)
                plant.advance(3000)
                plant.override.clear()
                status = plant.tick("OPEN")
                self.assertEqual(status["fault"], expected)
                self.assertEqual(status["self_test"], "failed")
                self.assertFalse(plant.c.duty or plant.c.relay or plant.c.permit)

    def test_usb_does_not_mask_a_dead_encoder_supply(self):
        plant = Plant()
        plant.advance(2000)
        plant.action("OPEN")
        plant.override.update(j1_ok=False, ticks=0)
        status = plant.tick("AZ 60")
        self.assertEqual(status["fault"], "j1_power")
        plant.override.clear()
        self.assertFalse(plant.advance(2000)["permit"])
        self.assertEqual(plant.az, 0)
        self.assertFalse(plant.c.duty or plant.c.relay)

    def test_reject_invalid_limit(self):
        for mv in [0, SIM["sh_idle_min_mv"], SIM["az_max_mv"]]:
            with self.assertRaises(ValueError):
                Core(dict(SIM, off_max_mv=mv))
        for mv in [0, SIM["off_max_mv"], SIM["az_max_mv"], float("nan")]:
            with self.assertRaises(ValueError):
                Core(dict(SIM, az_drive_min_mv=mv))

    def test_stable_samples_and_elapsed_time_are_both_required(self):
        plant = Plant()
        for _ in range(4):
            plant.c.step(150, plant.inputs())
            self.assertEqual(plant.c.self_test, "pending")
        self.assertEqual(plant.tick()["self_test"], "passed")
        plant.override["safe"] = False
        status = plant.tick()
        self.assertEqual(status["self_test"], "passed")
        self.assertEqual(status["fault"], "inhibit")
        self.assertFalse(status["permit"])

    def test_idle_current_fault_before_next_command(self):
        for channel in ("az_mv", "sh_mv"):
            with self.subTest(channel=channel):
                plant = Plant()
                self.assertTrue(plant.advance(2000)["permit"])
                plant.override[channel] = SIM["off_max_mv"]
                self.assertTrue(plant.tick()["permit"])
                plant.override[channel] += 1
                status = plant.tick("OPEN")
                self.assertEqual(status["self_test"], "passed")
                self.assertEqual(status["fault"], "current_while_off")
                self.assertFalse(plant.c.duty or plant.c.relay or plant.c.permit)
                plant.override.clear()
                self.assertEqual(plant.tick()["fault"], "current_while_off")
