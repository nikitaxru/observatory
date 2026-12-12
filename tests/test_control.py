import unittest

from firmware.sensors import Quadrature, delta, probe
from firmware.wire import Receiver, crc, frame
from sim.simulator import SIM, Plant


class Motion(unittest.TestCase):
    def setUp(self):
        self.p = Plant()
        self.p.advance(2000)

    def secure(self, p):
        self.assertEqual(p.c.error, "", p.trace)
        self.assertTrue(p.c.home)
        self.assertFalse(p.c.duty or p.c.relay or p.c.closing)
        self.assertEqual(p.c.shutter, "closed")
        self.assertEqual(p.position, 0.0)

    def test_full_ring(self):
        p = self.p
        p.action("OPEN")
        for angle in (359, 355, 1, 42, 181, 270, 180, 0, 90, 280, 123, 1, 45, 350):
            old = p.az
            s = p.action("AZ " + str(angle))
            self.assertFalse(s["fault"], p.trace)
            self.assertLessEqual(abs(delta(s["az"] - angle)), 0.75)
            self.assertLessEqual(abs(p.az - old), 181)
        p.action("CLOSE")
        self.secure(p)

    def test_bad_targets(self):
        for value in ["nan", "inf", "-1", "360", "1e30", "x"]:
            self.assertEqual(self.p.tick("AZ " + value)["reply"], "invalid")
            self.assertFalse(self.p.c.duty)

    def test_dry_soak(self):
        self.p.override["dry"] = False
        self.assertEqual(self.p.tick("OPEN")["reply"], "unsafe")
        self.p.override.clear()
        self.p.advance(500)
        self.assertEqual(self.p.tick("OPEN")["reply"], "unsafe")
        self.p.advance(500)
        self.assertEqual(self.p.tick("OPEN")["reply"], "ok")

    def test_dry_soak_starts_at_the_first_restored_sample(self):
        for cause in ("dry", "mains", "weather_edge", "host"):
            with self.subTest(cause=cause):
                p = Plant()
                p.advance(2000)
                bad = p.inputs()
                if cause != "host":
                    bad[cause] = cause == "weather_edge"
                p.c.step(20, bad, weather=cause != "host")
                self.assertFalse(p.c.permit)
                # The input may have recovered just before the first good poll.
                p.c.step(200, p.inputs(), weather=True)
                p.advance(SIM["dry_ms"] - 20)
                p.c.step(19, p.inputs(), "OPEN", weather=True)
                self.assertEqual(p.c.answer, "unsafe")
                self.assertFalse(p.c.relay or p.c.duty or p.c.permit)
                p.c.step(1, p.inputs(), "OPEN", weather=True)
                self.assertEqual(p.c.answer, "ok")
                self.assertTrue(p.c.relay and p.c.permit)

    def test_off_home_boot(self):
        p = Plant()
        p.az = 120
        self.assertEqual(p.advance(3000)["fault"], "manual_home_required")
        self.assertFalse(p.c.duty)

    def test_latched(self):
        for key, value in [
            ("safe", False),
            ("az_ok", False),
            ("sh_ok", False),
            ("bad_encoder", True),
            ("probe_mv", 0),
            ("probe_mv", 820),
            ("probe_mv", 440),
            ("opened", True),
            ("az_mv", 240),
            ("sh_mv", 300),
        ]:
            p = Plant()
            p.advance(2000)
            p.override[key] = value
            s = p.tick("AZ 22")
            self.assertTrue(s["fault"], key)
            p.override.clear()
            p.tick("OPEN")
            self.assertTrue(p.c.error)
            self.assertFalse(p.c.duty or p.c.relay)

    def test_watchdog(self):
        p = self.p
        p.tick("AZ 120")
        p.advance(400)
        p.c.step(201, p.inputs())
        self.assertEqual(p.c.error, "loop_timeout")
        self.assertFalse(p.c.duty)

    def test_close_from_every_opening_phase(self):
        for i in range(0, 5500, 100):
            p = Plant()
            p.advance(2000)
            p.tick("OPEN")
            p.advance(i)
            p.override["dry"] = False
            p.advance(12000)
            self.secure(p)

    def test_power_link_and_weather_loss(self):
        for reason in ("host", "rain", "mains", "station"):
            for phase in [500, 4000, 15000]:
                p = Plant()
                p.advance(2000)
                p.action("OPEN")
                p.tick("AZ 161")
                p.advance(phase)
                if reason == "mains":
                    p.override["mains"] = False
                if reason == "rain":
                    p.override["dry"] = False
                good = None if reason == "host" else reason != "station"
                p.advance(30000, good)
                self.secure(p)
                self.assertEqual(p.tick("OPEN", good)["reply"], "unsafe")

    def test_lease_cannot_be_renewed_at_or_past_expiry(self):
        for dt in (2480, 2500, 2570):
            with self.subTest(dt=dt):
                p = Plant()
                p.advance(2000)
                p.action("OPEN")
                p.advance(2400, None)
                p.c.step(dt - 2400, p.inputs(), weather=True)
                self.assertEqual(p.c.permit, dt < 2500)
                self.assertEqual(p.c.closing, dt >= 2500)
                if dt >= 2500:
                    p.advance(8000)
                    self.secure(p)

    def test_open_at_expiry_requires_a_new_dry_interval(self):
        self.p.advance(2480, None)
        self.assertEqual(self.p.tick("OPEN")["reply"], "unsafe")
        self.p.advance(800)
        self.assertEqual(self.p.tick("OPEN")["reply"], "unsafe")
        self.p.advance(200)
        self.assertEqual(self.p.tick("OPEN")["reply"], "ok")

    def test_slider_transition_cannot_swallow_shutdown_or_stop(self):
        for event in ("weather_edge", "dry", "mains", "usb", "CLOSE", "STOP"):
            with self.subTest(event=event):
                p = Plant()
                p.advance(2000)
                p.action("OPEN")
                p.tick("AZ 95")
                p.advance(1200)
                self.assertEqual(p.c.mode, "rotate")
                p.override.update(
                    probe_mv=300,
                    weather_edge=event == "weather_edge",
                    dry=event != "dry",
                    mains=event != "mains",
                )
                command = event if event in ("CLOSE", "STOP") else ""
                status = p.tick(command, good=event != "usb")
                self.assertFalse(p.c.duty or p.c.relay)
                self.assertEqual(status["protect"], event != "STOP")
                if command:
                    self.assertEqual(status["reply"], "ok")
                else:
                    self.assertFalse(status["permit"])
                p.override.clear()
                p.advance(23000)
                if event == "STOP":
                    self.assertEqual(p.c.mode, "idle")
                    self.assertLess(p.c.az, 30)
                    self.assertIsNone(p.c.goal)
                else:
                    self.secure(p)

    def test_no_ticks_or_reversal(self):
        p = self.p
        p.freeze = True
        p.tick("AZ 44")
        self.assertEqual(p.advance(1000)["fault"], "no_ticks")
        p = Plant()
        p.advance(2000)
        p.tick("AZ 45")
        p.override["ticks"] = -2
        self.assertEqual(p.tick()["fault"], "wrong_direction")

    def test_rotation_requires_two_good_periods_and_an_inactive_shutter(self):
        for override, expected in (
            ({"az_mv": 0}, "lost_az_current"),
            ({"az_repeat_mv": SIM["az_drive_min_mv"] - 1}, "lost_az_current"),
            ({"az_mv": SIM["az_max_mv"], "az_repeat_mv": 95}, "overcurrent"),
            ({"sh_mv": SIM["off_max_mv"] + 1}, "inactive_bridge_current"),
        ):
            with self.subTest(override=override):
                p = Plant()
                p.advance(2000)
                p.tick("AZ 90")
                p.advance(100)
                self.assertTrue(p.c.duty)
                p.override.update(override)
                self.assertEqual(p.tick("CLOSE")["fault"], expected)
                self.assertFalse(p.c.duty or p.c.relay or p.c.permit)
                p.override.clear()
                self.assertEqual(p.tick("OPEN")["fault"], expected)

    def test_slip_and_stuck_index(self):
        p = self.p
        p.tick("AZ 100")
        p.override.update(index=True, probe_mv=60)
        self.assertEqual(p.advance(2000)["fault"], "index_disagreement")

    def test_no_contact(self):
        p = self.p
        p.override["probe_mv"] = 930
        p.tick("AZ 60")
        self.assertTrue(p.c.error)
        self.assertFalse(p.c.duty)

    def test_shutter_stuck(self):
        self.p.stuck = True
        self.assertEqual(self.p.action("OPEN")["fault"], "shutter_timeout")

    def test_open_circuit_not_completion(self):
        p = self.p
        p.tick("OPEN")
        p.advance(3000)
        p.override["sh_mv"] = 0
        self.assertEqual(p.advance(300)["fault"], "lost_shutter_current")
        self.assertNotEqual(p.c.shutter, "open")

    def test_selector_failures(self):
        for proof in [True, False]:
            p = Plant()
            p.advance(2000)
            p.override["proof"] = proof
            if proof:
                p.tick("AZ 15")
            else:
                p.tick("OPEN")
            self.assertEqual(p.advance(800)["fault"], "selector")
            self.assertFalse(p.c.duty)

    def test_open_away(self):
        self.p.action("AZ 20")
        self.assertEqual(self.p.tick("OPEN")["reply"], "dock_first")

    def test_close_cannot_be_cancelled_by_network(self):
        p = self.p
        p.action("OPEN")
        p.action("AZ 80")
        p.tick("CLOSE")
        self.assertEqual(p.tick("STOP")["reply"], "protecting")
        p.advance(25000)
        self.secure(p)

    def test_contact_transient_cuts_drive(self):
        p = self.p
        p.tick("AZ 30")
        p.advance(400)
        p.override["probe_mv"] = 380
        p.tick()
        self.assertEqual(p.c.duty, 0)
        p.override.clear()
        self.assertFalse(p.advance(6000)["fault"])
        self.assertLess(abs(p.az - 30), 1)
        p.tick("HOME")
        p.advance(500)
        p.override["probe_mv"] = 820
        self.assertEqual(p.advance(200)["fault"], "dsr_or_probe")
        self.assertFalse(p.c.duty)

    def test_adc(self):
        self.assertEqual(
            [probe(v) for v in (0, 60, 200, 816, 930, 1600)],
            ["invalid", "locked", "invalid", "unlocked", "away", "invalid"],
        )

    def test_encoder(self):
        q = Quadrature(0)
        for v in [1, 3, 2, 0]:
            q.edge(v)
        self.assertEqual(q.count, 4)
        for v in [2, 3, 1, 0]:
            q.edge(v)
        self.assertEqual(q.count, 0)
        q.edge(3)
        self.assertTrue(q.error)

    def test_crc_and_stale_frames(self):
        self.assertEqual(crc(b"123456789"), 0x29B1)
        rx = Receiver()
        rx.read(frame("abcd1234,0,0,"))
        cmd = frame("abcd1234,1,1,OPEN")
        self.assertEqual(rx.read(cmd), ("OPEN", True))
        for bad in [cmd, cmd.replace(b"OPEN", b"CLOSE"), frame("00001111,2,1,OPEN")]:
            with self.assertRaises(ValueError):
                rx.read(bad)
