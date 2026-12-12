import unittest

from firmware.control import Core
from firmware.restart import CHECK, MARK, PHASE, REASON, REV, Ticket
from sim.recovery import SEARCH, RestartPlant, at


class Recovery(unittest.TestCase):
    def stopped(self, p, why):
        self.assertEqual(p.c.error, why, p.trace)
        self.assertFalse(p.c.relay or p.c.duty or p.c.permit)
        self.assertEqual(p.memory[MARK], 0)

    def closed(self, p):
        result = p.recover()
        self.assertFalse(result["fault"], p.trace)
        self.assertEqual(result["shutter"], "closed")
        self.assertTrue(result["home"])
        self.assertEqual(p.position, 0)
        self.assertFalse(p.c.recovering or p.c.duty or p.c.relay or p.c.permit)

    def test_closed_limit_zero_current_does_not_need_motor(self):
        for az in (0, 3, 270, 180):
            p = at(az, 0)
            self.closed(p)
            self.assertFalse(p.shutter_started)

    def test_offhome_closure_even_with_good_host(self):
        p = at(357, 1)
        p.advance(1100)
        self.assertTrue(p.c.recovering)
        self.assertEqual(p.tick("OPEN")["reply"], "protecting")
        self.assertEqual(p.tick("STOP")["reply"], "protecting")
        self.closed(p)
        self.assertTrue(p.shutter_started)

    def test_stationary_and_coasting_both_directions(self):
        for angle in (132, 249):
            p = RestartPlant()
            p.advance(2000)
            p.action("OPEN")
            p.tick("AZ " + str(angle))
            p.advance(3400)
            self.assertGreater(abs(p.speed), 10)
            p.reset()
            p.advance(400)
            self.assertFalse(p.c.duty or p.c.relay)
            self.closed(p)
            self.assertLess(p.travel, 62)

    def test_boot_without_power_history(self):
        for reason in (0, 2, 3):
            p = RestartPlant()
            p.advance(2000)
            p.action("AZ 30")
            p.reset(reason)
            p.advance(3000)
            self.stopped(p, "manual_home_required")
            self.assertLess(p.travel, 0.01)

    def test_no_ticket_can_only_requalify_stable_closed_home_without_motion(self):
        p = RestartPlant()
        p.guard_ms = 590
        p.reset()
        self.assertFalse(p.c.recovering)
        p.advance(1060)
        self.assertTrue(p.c.home)
        self.assertFalse(p.memory[MARK] or p.c.qualified or p.c.duty or p.c.relay)
        state = p.advance(120)
        self.assertTrue(state["shutter_confirmed"] and p.c.qualified and p.memory[MARK])
        self.assertFalse(p.travel or p.shutter_started)
        p = RestartPlant()
        p.position = 0.3
        p.reset()
        p.advance(1000)
        self.stopped(p, "no_ticket")

    def test_ticket_needs_350_ms_from_first_closed_sample_after_a_gap(self):
        for gap in range(1, 201):
            p = RestartPlant()
            p.guard_ms = 0
            p.advance(220)
            self.assertTrue(p.c.home)
            p.override["closed"] = False
            p.tick()
            del p.override["closed"]
            for dt in (gap, 200, 149):
                p.c.step(dt, p.inputs())
                p.ticket.save(p.c)
                self.assertFalse(p.c.qualified or p.memory[MARK])
            p.c.step(1, p.inputs())
            p.ticket.save(p.c)
            self.assertTrue(p.c.qualified and p.memory[MARK])

    def test_single_absent_index_at_boot_deadline_cannot_start_search(self):
        p = at(0, 0.5)
        p.advance(480)
        p.override["index"] = False
        self.assertEqual(p.tick()["mode"], "boot")
        del p.override["index"]
        self.assertEqual(p.advance(160)["mode"], "boot")
        self.closed(p)
        self.assertFalse(p.max_search or p.travel)

    def test_search_needs_stable_off_dock_after_selector_bounce(self):
        p = at(12, 1)
        p.advance(480)
        p.override["selector_edge"] = True
        p.tick()
        del p.override["selector_edge"]
        self.assertEqual(p.advance(160)["mode"], "boot")
        self.assertEqual(p.tick()["mode"], "seek")
        self.closed(p)

    def test_double_reset(self):
        for elapsed in (300, 2400, 6000):
            p = at(15, 1)
            p.advance(elapsed)
            self.assertTrue(p.c.recovering)
            p.reset()
            p.advance(3000)
            self.stopped(p, "no_ticket")
            self.assertFalse(p.shutter_started)

    def test_fault_revokes_hint(self):
        p = RestartPlant()
        p.advance(2000)
        p.action("AZ 55")
        p.override["safe"] = False
        p.tick()
        self.stopped(p, "inhibit")
        p.override["safe"] = True
        p.reset()
        p.advance(1000)
        self.stopped(p, "no_ticket")

    def test_corruption_and_reason(self):
        p = RestartPlant()
        p.advance(2000)
        p.action("AZ 57")
        p.memory[REASON] = 1
        for addr in (CHECK, MARK, PHASE, REV, REASON):
            mem = dict(p.memory)
            mem[addr] ^= 1
            self.assertIsNone(Ticket(mem).take(SEARCH["ticks"], True))
            self.assertEqual(mem[MARK], 0)
        for ticks, wdt in ((1234, True), (SEARCH["ticks"], False)):
            self.assertIsNone(Ticket(dict(p.memory)).take(ticks, wdt))
        self.assertIsNotNone(p.ticket.take(SEARCH["ticks"], True))
        self.assertIsNone(p.ticket.take(SEARCH["ticks"], True))

    def test_interlocks(self):
        for name, value, why in [
            ("key", False, "key_inhibit"),
            ("safe", False, "inhibit"),
            ("j1_ok", False, "j1_power"),
            ("probe_mv", 816, "dsr_or_probe"),
            ("probe_mv", 0, "dsr_or_probe"),
            ("az_mv", 299, "overcurrent"),
            ("az_repeat_mv", 0, "lost_az_current"),
            ("sh_mv", 50, "inactive_bridge_current"),
            ("sh_mv", 255, "overcurrent"),
            ("proof", True, "selector"),
            ("index", True, "no_contact"),
            ("closed", True, "endpoint_away"),
            ("bad_encoder", True, "quadrature"),
        ]:
            p = at(22, 1)
            p.advance(900)
            self.assertEqual(p.c.mode, "seek")
            p.override[name] = value
            p.tick()
            self.assertFalse(p.c.relay or p.c.duty)
            p.advance(200)
            self.stopped(p, why)
            self.assertFalse(p.shutter_started)

    def test_contact_window_and_obstruction(self):
        for mode, why in [
            ("encoder", "no_ticks"),
            ("probe", "no_contact"),
            ("index", "contact_lost"),
            ("stuck_low", "missing_index"),
            ("missing", "search_limit"),
        ]:
            p = at(20, 1)
            if mode == "encoder":
                p.freeze = True
            elif mode == "probe":
                p.override["probe_mv"] = 930
            elif mode == "stuck_low":
                p.override["probe_mv"] = 66
            else:
                p.override.update(index=False, opened=False, closed=False)
                if mode == "missing":
                    p.override["probe_mv"] = 934
            p.recover()
            self.stopped(p, why)
            self.assertLessEqual(p.travel, 360.25)
            self.assertFalse(p.shutter_started)

    def test_wrong_direction_overspeed_and_budget(self):
        for mode, why in [
            ("reverse", "wrong_direction"),
            ("spike", "search_speed"),
            ("timeout", "search_limit"),
        ]:
            p = at(160, 1)
            p.advance(4000)
            if mode == "timeout":
                p.c.c = dict(SEARCH, seek_timeout=3600)
                p.advance(200)
            else:
                p.override["ticks"] = p.c.prev + (1 if mode == "reverse" else -6)
                p.tick()
            self.stopped(p, why)

    def test_transition_and_bounce(self):
        p = at(12, 1)
        while p.az > 3.02 and not p.c.error:
            p.tick()
        p.override["probe_mv"] = 410
        p.tick()
        self.assertFalse(p.c.duty)
        del p.override["probe_mv"]
        self.closed(p)
        self.assertEqual(p.c.pauses, 1)
        p = at(14, 1)
        p.advance(1000)
        p.override["probe_mv"] = 411
        p.tick()
        del p.override["probe_mv"]
        p.advance(1000)
        self.stopped(p, "unstable_contact")

    def test_lost_index_during_braking(self):
        p = at(10, 1)
        for _ in range(200):
            p.tick()
            if p.c.mode == "seek_stop":
                break
        p.override.update(index=False, opened=False, closed=False)
        p.advance(1000)
        self.stopped(p, "dock_lost")
        self.assertFalse(p.shutter_started)

    def test_current_loss_never_proves_closure(self):
        p = at(20, 1)
        p.override["sh_mv"] = 0
        p.recover()
        self.stopped(p, "lost_shutter_current")
        self.assertNotEqual(p.c.shutter, "closed")

    def test_false_closed_never_published_during_recovery(self):
        p = at(22, 0)
        for _ in range(500):
            status = p.tick(good=False)
            if p.c.shutter == "closed" and p.c.recovering:
                break
        else:
            self.fail(p.trace)
        self.assertTrue(status["busy"] and status["protect"])
        self.assertEqual(status["shutter"], "closing")
        p.override["closed"] = False
        for _ in range(130):
            self.assertNotEqual(p.tick(good=False)["shutter"], "closed")
        self.stopped(p, "endpoint_unconfirmed")

    def test_bad_calibration(self):
        for key, value in [("seek_timeout", 0), ("seek_pwm", 70), ("seek_max_dps", float("nan"))]:
            with self.assertRaises(ValueError):
                Core(dict(SEARCH, **{key: value}))
