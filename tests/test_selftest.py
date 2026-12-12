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

    def test_first_lock_never_credits_the_previous_loop_interval(self):
        for gap in range(1, 201):
            p = Plant()
            p.position = 0.4
            p.override.update(index=False, probe_mv=926)
            p.advance(300)
            p.c.step(200 - gap, p.inputs())
            p.override.update(index=True, probe_mv=78)
            p.c.step(gap, p.inputs())
            p.c.step(149, p.inputs())
            self.assertFalse(p.c.home or p.c.relay or p.c.duty)
            self.assertEqual(p.c.self_test, "pending")
            p.c.step(1, p.inputs())
            self.assertTrue(p.c.home)
            self.assertEqual(p.c.self_test, "passed")
            self.assertFalse(p.c.relay)
            self.assertEqual(p.tick()["mode"], "engage")

    def test_dock_and_limit_require_fresh_proof_after_between_poll_gap(self):
        for edge in ("index_gap", "selector_edge"):
            p = Plant()
            p.advance(480)
            p.override[edge] = True
            self.assertFalse(p.tick()["home"])
            del p.override[edge]
            self.assertEqual(p.advance(160)["self_test"], "pending")
            self.assertTrue(p.tick()["shutter_confirmed"])
            p.override[edge] = True
            result = p.tick("OPEN")
            self.assertEqual(result["fault"], "dock_lost" if edge == "index_gap" else "selector")
            self.assertFalse(p.c.relay or p.c.duty or result["shutter_confirmed"])

    def test_startup_transition_can_only_resolve_once_into_a_locked_dock(self):
        for loss in (
            {"probe_mv": 926},
            {"probe_mv": 12},
            {"probe_mv": 3000},
            {"proof": True},
            {"index": False},
            {"index_gap": True},
            {"selector_edge": True},
            {"ticks": 1},
        ):
            p = Plant()
            p.override["probe_mv"] = 805
            self.assertEqual(p.tick()["self_test"], "pending")
            p.override.update(loss)
            self.assertEqual(p.tick()["fault"], "dsr_or_probe", loss)
            self.assertFalse(p.c.relay or p.c.duty)
        for gap in (10, 50, 51, 170):
            p = Plant()
            p.override["probe_mv"] = 755
            p.tick()
            p.override["probe_mv"] = 78
            p.c.step(gap, p.inputs())
            self.assertEqual(p.c.error, "" if gap <= 50 else "dsr_or_probe")
            p.override["probe_mv"] = 765
            self.assertEqual(p.tick()["fault"], "dsr_or_probe")
            self.assertFalse(p.c.relay or p.c.duty)

    def test_short_or_saturation_on_first_poll_is_not_a_guard_transition(self):
        for mv in (0, 38, 981, 3300):
            p = Plant()
            p.override["probe_mv"] = mv
            self.assertEqual(p.tick()["fault"], "dsr_or_probe")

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
