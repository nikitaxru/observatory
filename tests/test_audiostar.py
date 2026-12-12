"""Meade Generic capabilities, operator GoTo, and failures of the overnight hand-off."""

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from firmware.sensors import delta
from host import program
from host.audiostar import AudioStar, diagnose, validate_profile
from host.links import Alpaca, secured
from host.sky import slit
from sim.audiostar import PROFILE, AudioStarLab
from sim.network_demo import loopback


class AudioStarTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = AudioStarLab()
        self.factory = self.enterContext(
            loopback(self.lab, self.root, dict(audiostar=PROFILE, shutdown_s=24, max_session_s=45))
        )
        self.s = self.factory()
        self.job = json.loads(Path("examples/program.example.json").read_text())[0]

    def test_opt_in_and_alignment_required(self):
        for settings in (
            {},
            dict(PROFILE, alignment="german"),
            dict(PROFILE, alignment=[]),
            dict(PROFILE, standby_verified=1),
            dict(PROFILE, standby_verified=False),
            dict(PROFILE, driver="other"),
        ):
            with self.assertRaises(ValueError):
                validate_profile(settings)
        for value in ("PT0", "GT1", "PTP", "PT1#", "PTH", "PS1", "AT1", "PN1", "", True):
            self.lab.metadata["GW"] = value
            with self.assertRaises(RuntimeError):
                self.s.audiostar.verify(True)
        self.assertEqual(self.lab.commands, [])

    def test_status_probe_does_not_move_or_set_tracking(self):
        report = diagnose(self.s.telescope)
        self.assertFalse(report["errors"])
        self.assertEqual(report["readings"]["GW"], "PT1")
        self.assertIs(report["readings"]["canunpark"], False)
        self.lab.stars = "0"
        report = diagnose(self.s.telescope)
        self.assertEqual(report["readings"]["GW"], "PT0")
        self.assertIn("GW", report["errors"])
        self.assertEqual(self.lab.commands, [])

    def test_schedule_without_opt_in_never_parks_audiostar(self):
        self.lab.plant.advance(1800, False)
        with loopback(self.lab, self.root) as factory:
            with self.assertRaisesRegex(RuntimeError, "manual unpark.*mount untouched"):
                program.run([self.job], self.root, factory, self.lab.sleep_closed)
        self.assertEqual(self.lab.commands, [])
        self.assertTrue(secured(self.lab.plant.c.snapshot()))
        self.assertTrue(self.lab.values["tracking"])
        row = json.loads(next((self.root / "windows").glob("*.json")).read_text())
        self.assertFalse(row["shutdown_ok"])

    def test_altaz_profile_restores_its_own_alignment(self):
        self.lab.mode = "A"
        with loopback(self.lab, self.root, {"audiostar": dict(PROFILE, alignment="altaz")}) as fac:
            s = fac()
            s.shutdown()
            s.check_mount()
            self.assertTrue(s.pointing())
            self.lab.stars = "2"
            with self.assertRaisesRegex(RuntimeError, "alignment changed"):
                s.pointing()
            self.assertEqual(self.lab.track_commands, [False, True])

    def test_lost_stop_ack_blocks_restart_without_retry(self):
        self.lab.lose_ack.add("tracking")
        with self.assertRaisesRegex(RuntimeError, "tracking stop"):
            self.s.shutdown()
        self.assertFalse(self.s.audiostar.can_resume)
        self.assertFalse(self.s.shutdown_ok)
        self.assertTrue(secured(self.s.status))
        self.assertEqual(self.lab.track_commands, [False])

    def test_lost_wake_ack_closes_without_slew_or_retry(self):
        self.s.shutdown()
        self.lab.lose_ack.add("tracking")
        with self.assertRaisesRegex(RuntimeError, "tracking stop"):
            self.s.observe(self.job["targets"])
        self.assertTrue(secured(self.s.status))
        self.assertNotIn("slewtocoordinatesasync", self.lab.commands)
        self.assertEqual(self.lab.track_commands, [False, True, False])

    def test_unexpected_tracking_while_waiting_is_stopped(self):
        self.lab.origin -= timedelta(seconds=120)

        def disturb(delay):
            self.lab.sleep_closed(delay)
            self.s.telescope.put("tracking", Tracking="true")

        with self.assertRaisesRegex(RuntimeError, "no verified mount standby"):
            program.run([self.job], self.root, self.factory, disturb)
        self.assertEqual(self.lab.track_commands, [False, True, False])
        self.assertTrue(secured(self.lab.plant.c.snapshot()))
        self.assertNotIn("slewtocoordinatesasync", self.lab.commands)

    def test_true_of_date_coordinates_against_independent_trigonometry(self):
        for hours in (0.00001, 5, 14, 23.99999):
            for dec in (-20, 42, 80):
                self.lab.target = dict(ra=hours, dec=dec)
                expected = self.lab.horizontal()
                az, alt = self.s.sky.topocentric(hours, dec, self.lab.utc())
                self.assertLess(abs(delta(az - expected[0])), 0.002)
                self.assertLess(abs(alt - expected[1]), 0.002)
        for ra, dec in ((-1, 0), (24, 0), (1, -91), (True, 0)):
            with self.assertRaises(ValueError):
                self.s.sky.topocentric(ra, dec, self.lab.utc())

    def test_cold_process_cannot_wake_a_previously_stopped_mount(self):
        self.s.shutdown()
        self.assertTrue(self.s.at_rest())
        new = AudioStar(self.s.telescope, PROFILE)
        with self.assertRaisesRegex(RuntimeError, "no verified standby"):
            new.resume()
        self.assertEqual(self.lab.track_commands, [False])

    def test_loss_of_handbox_alignment_between_windows(self):
        self.lab.origin -= timedelta(seconds=120)

        def lose_alignment(delay):
            self.lab.sleep_closed(delay)
            self.lab.stars = "0"

        with self.assertRaisesRegex(RuntimeError, "star alignment"):
            program.run([self.job], self.root, self.factory, lose_alignment)
        self.assertEqual(self.lab.track_commands, [False])
        self.assertTrue(secured(self.lab.plant.c.snapshot()))
        self.assertNotIn("slewtocoordinatesasync", self.lab.commands)
        row = json.loads(next((self.root / "windows").glob("*.json")).read_text())
        self.assertFalse(row["shutdown_ok"])

    def test_restart_loses_saved_polar_mode(self):
        self.lab.origin -= timedelta(seconds=30)

        def reset_cache(delay):
            self.lab.sleep_closed(delay)
            self.lab.saved_mode = "A"

        with self.assertRaisesRegex(RuntimeError, "alignment changed"):
            program.run([self.job], self.root, self.factory, reset_cache)
        self.assertEqual(self.lab.track_commands, [False, True, False])
        self.assertNotIn("slewtocoordinatesasync", self.lab.commands)
        self.assertTrue(secured(self.lab.plant.c.snapshot()))
        self.assertFalse(any(mode == "engage" for _, mode, *_ in self.lab.plant.trace))

    def test_no_park_or_unpark_after_hardware_park(self):
        self.s.telescope.put("park")
        self.assertTrue(self.s.telescope.get("atpark"))
        self.assertGreater(self.lab.park_complete, self.lab.seconds())
        with self.assertRaisesRegex(RuntimeError, "manual restart"):
            self.s.check_site()
        self.assertEqual(self.lab.commands, ["park"])

    def test_slew_starts_between_ra_and_dec(self):
        previous = self.lab.get

        def move(name, **params):
            if name == "declination":
                self.lab.arrive = self.lab.seconds() + 3
            return previous(name, **params)

        self.lab.get = move
        self.assertIsNone(self.s.pointing())
        self.assertEqual(self.lab.requests["slewing"], 2)
        self.assertIsNone(self.s.tracker.prev)
        self.assertFalse(self.lab.commands)

    def test_stuck_slewing_or_invalid_status_is_not_indefinite_wait(self):
        self.lab.metadata["slewing"] = 1
        with self.assertRaisesRegex(RuntimeError, "motion status"):
            self.s.follow()
        self.lab.metadata["slewing"] = True
        self.s.cfg["slew_timeout"] = 3
        self.assertFalse(self.s.follow())
        self.lab.plant.advance(3000, False)
        with self.assertRaisesRegex(TimeoutError, "did not finish"):
            self.s.follow()

    def test_external_target_change_interrupts_old_rotation_and_reacquires(self):
        self.s.camera = None
        operator = Alpaca(self.s.telescope.url)
        wait = self.lab.wait
        interrupted = False
        errors = []

        def retarget():
            nonlocal interrupted
            wait()
            c = self.lab.plant.c
            if c.mode == "rotate" and c.duty and not self.lab.commands:
                operator.put("slewtocoordinatesasync", RightAscension=3.79, Declination=24.1)
            if self.lab.get("slewing") and c.mode == "settle" and not c.goal:
                interrupted = True
            if (
                self.lab.commands == ["slewtocoordinatesasync"]
                and c.mode == "idle"
                and not self.lab.get("slewing")
                and c.shutter == "open"
            ):
                errors.append(
                    abs(delta(slit(*self.lab.horizontal(), self.s.cfg) - self.lab.plant.az))
                )

        self.lab.wait = retarget
        self.s.follow_external()
        self.assertTrue(interrupted)
        self.assertGreater(len(errors), 10)
        self.assertLess(max(errors[-10:]), self.s.cfg["slit_tol"])
        self.assertEqual(self.lab.commands, ["slewtocoordinatesasync", "tracking"])
        self.assertTrue(secured(self.s.status))
        self.assertEqual(self.lab.track_commands, [False])

    def test_disconnect_during_slaving_closes_shutter(self):
        wait = self.lab.wait

        def lose_coordinates():
            wait()
            if self.lab.plant.c.mode == "rotate":
                self.lab.disconnect.add("declination")

        self.lab.wait = lose_coordinates
        with self.assertRaisesRegex(OSError, "declination"):
            self.s.follow_external()
        self.assertTrue(self.s.shutdown_ok)
        self.assertTrue(secured(self.s.status))
        self.assertEqual(self.lab.track_commands, [False])
