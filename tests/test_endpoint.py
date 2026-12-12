"""Test terminal proof against electrical failures independently of the mechanics."""

import unittest
from types import SimpleNamespace

from firmware.control import Core
from host.api import Dome
from host.links import secured
from sim.simulator import SIM, Plant


def moving(closing):
    plant = Plant()
    plant.advance(2000)
    if closing:
        plant.action("OPEN")
    plant.tick("CLOSE" if closing else "OPEN")
    plant.advance(3000)
    assert plant.c.motion > SIM["min_travel"] and 0 < plant.position < 1
    return plant


class EndpointProof(unittest.TestCase):
    def test_guard_must_return_and_then_hold_before_confirming_close(self):
        for delay in (140, 284, 590, 1100):
            p = moving(True)
            p.guard_ms = delay
            for _ in range(120):
                if p.c.mode == "verify":
                    break
                p.tick()
            self.assertEqual(p.c.mode, "verify")
            for _ in range(min(1000, delay + 140) // 20):
                state = p.tick()
                self.assertFalse(secured(state) or p.c.duty or p.c.relay)
                self.assertNotEqual(state["shutter"], "closed")
            result = p.advance(1200)
            if delay <= 590:
                self.assertTrue(secured(result), result)
            else:
                self.assertEqual(result["fault"], "endpoint_unconfirmed")
                self.assertFalse(secured(result))

    def test_aux_alone_never_proves_isolation(self):
        for mv in (0, 65, 690, 820, 3300):
            p = Plant()
            p.advance(2000)
            self.assertEqual(p.tick("OPEN")["mode"], "engage")
            p.override["probe_mv"] = mv
            self.assertEqual(p.advance(600)["fault"], "probe_coupling")
            self.assertFalse(p.position or p.c.duty or p.c.relay)

    def test_isolation_must_persist_after_last_bad_sample(self):
        for glitch in (dict(proof=False), dict(probe_mv=65), dict(selector_edge=True)):
            p = Plant()
            p.advance(2000)
            p.tick("OPEN")
            p.advance(220)
            p.override.update(glitch)
            p.tick()
            p.override.clear()
            self.assertEqual(p.advance(100)["mode"], "engage")
            self.assertEqual(p.position, 0)
            self.assertEqual(p.tick()["mode"], "travel")

    def test_selector_chatter_cannot_extend_engagement(self):
        p = Plant()
        p.advance(2000)
        p.tick("OPEN")
        for n in range(30):
            p.override.update(proof=n % 2)
            p.tick()
        self.assertEqual(p.c.error, "selector")
        self.assertFalse(p.position or p.c.duty or p.c.relay)

    def test_probe_reconnection_preempts_motion_and_commands(self):
        for cmd in ("", "CLOSE", "STOP"):
            p = moving(False)
            p.override.update(probe_mv=65)
            self.assertEqual(p.tick(cmd)["fault"], "probe_coupling")
            self.assertFalse(p.c.duty or p.c.relay or p.c.permit)

    def test_false_terminal_while_drawing_current(self):
        for closing in (False, True):
            for command in ("", "CLOSE", "STOP"):
                p = moving(closing)
                p.override["closed" if closing else "opened"] = True
                before = p.position
                s = p.tick(command)
                self.assertEqual(s["fault"], "endpoint_under_load")
                self.assertFalse(p.c.relay or p.c.duty or s["shutter_confirmed"])
                self.assertEqual(p.advance(3000)["shutter"], "unknown")
                self.assertFalse(secured(s))
                self.assertEqual(before, p.position)

    def test_stop_cannot_make_disconnected_cs_look_like_eot(self):
        for mv in (0, SIM["sh_idle_min_mv"] - 1, SIM["sh_idle_max_mv"] + 1, SIM["load_mv"] - 1):
            p = moving(True)
            p.override.update(sh_mv=mv, closed=True)
            self.assertEqual(p.tick()["fault"], "endpoint_current_invalid")
            self.assertFalse(p.c.relay or p.c.duty)

    def test_limit_that_chatters_after_release_is_not_a_proof(self):
        p = moving(True)
        while p.c.mode == "travel":
            p.tick()
        self.assertEqual(p.c.mode, "brake")
        for i in range(80):
            p.override["closed"] = i % 5 != 0
            s = p.tick()
            self.assertNotEqual(s["shutter"], "closed")
            self.assertFalse(secured(s))
        self.assertEqual(s["fault"], "endpoint_unconfirmed")

    def test_too_early_even_with_plausible_idle_current(self):
        p = Plant()
        p.advance(2000)
        p.action("OPEN")
        p.tick("CLOSE")
        p.advance(850)
        p.override.update(closed=True, sh_mv=50)
        self.assertEqual(p.tick()["mode"], "brake")
        del p.override["sh_mv"]  # CS becomes inactive when the bridge brakes.
        self.assertEqual(p.advance(1500)["fault"], "early_limit")

    def test_single_good_conversion_does_not_prove_shutter_motion_or_limit(self):
        p = moving(True)
        p.override.update(closed=True, sh_mv=50, sh_floor_mv=0)
        self.assertEqual(p.tick()["fault"], "endpoint_current_invalid")
        self.assertFalse(secured(p.c.snapshot()))
        p = moving(False)
        p.override.update(sh_mv=115, sh_floor_mv=0)
        before = p.c.motion
        self.assertEqual(p.advance(160)["fault"], "lost_shutter_current")
        self.assertEqual(p.c.motion, before)

    def test_rotation_current_during_shutter_and_feedback_after_braking(self):
        p = moving(True)
        p.override.update(az_mv=SIM["off_max_mv"] + 1)
        self.assertEqual(p.tick()["fault"], "inactive_bridge_current")
        p = moving(False)
        self.assertEqual(p.tick("STOP")["mode"], "brake")
        p.override.update(sh_mv=50)
        self.assertEqual(p.tick()["fault"], "current_while_off")

    def test_power_up_pulse_does_not_authorize_opening(self):
        p = Plant()
        p.position = 0.62
        p.advance(480)
        p.override["closed"] = True
        s = p.tick("OPEN")
        self.assertFalse(s["shutter_confirmed"] or s["permit"] or p.c.duty)
        self.assertEqual(s["mode"], "boot")
        p.override.clear()
        self.assertTrue(secured(p.advance(7000)))
        self.assertEqual(p.position, 0)

    def test_drop_any_dock_proof(self):
        for loss in (dict(index=False), dict(closed=False), dict(probe_mv=930)):
            p = Plant()
            self.assertTrue(secured(p.advance(2000)))
            p.override.update(loss)
            s = p.tick()
            self.assertTrue(s["fault"])
            self.assertFalse(s["shutter_confirmed"] or s["permit"] or secured(s))
            self.assertEqual(s["shutter"], "unknown")

    def test_active_current_window_disjoint(self):
        for opts in (
            dict(sh_idle_min_mv=0),
            dict(sh_idle_max_mv=SIM["load_mv"]),
            dict(sh_idle_min_mv=60, sh_idle_max_mv=60),
        ):
            with self.assertRaises(ValueError):
                Core(dict(SIM, **opts))

    def test_alpaca_closed_needs_new_proof(self):
        p = Plant()
        valid = p.advance(2000)
        dome = Dome(SimpleNamespace(status=valid, cfg={"client_timeout": 20}))
        dome.connected = True
        dome.s.clock = SimpleNamespace(seconds=lambda: 0)
        self.assertEqual(dome.command("GET", "shutterstatus", {}), 1)
        for key in ("shutter_confirmed", "home", "busy", "fault"):
            dome.s.status = valid.copy()
            del dome.s.status[key]
            self.assertFalse(secured(dome.s.status))
            self.assertEqual(dome.command("GET", "shutterstatus", {}), 4)
        dome.s.status = p.action("AZ 40")
        self.assertFalse(secured(dome.s.status))
        self.assertEqual(dome.command("GET", "shutterstatus", {}), 4)
        self.assertTrue(secured(p.action("CLOSE")))
