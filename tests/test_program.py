import json
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path

from host import program
from host.config import validate_plan
from sim.network_demo import Observatory, loopback

M1 = dict(name="M1", ra=5.57556, dec=22.01, frames=1, seconds=1)


class Windows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lab = Observatory()
        self.job = json.loads(Path("examples/program.example.json").read_text())[0]
        self.factory = lambda: self.lab.session(self.root)

    def test_bad_window_and_target_inputs(self):
        for task in [
            dict(self.job, id="../oops"),
            dict(self.job, start="2026-12-12"),
            dict(self.job, end=self.job["start"]),
        ]:
            with self.assertRaises(ValueError):
                program.windows([task])
        with self.assertRaises(ValueError):
            program.windows([self.job, dict(self.job, id="overlap")])
        for target in [dict(M1, ra=24), dict(M1, seconds=float("nan")), dict(M1, frames=True)]:
            with self.assertRaises(ValueError):
                validate_plan([target])

    def test_standby_does_not_accept_an_old_firmware_snapshot(self):
        self.lab.origin -= timedelta(seconds=35)
        exchange = self.lab.board.exchange

        def stale_board(*args):
            state = exchange(*args)
            state.pop("shutter_confirmed")
            return state

        def lose_proof(delay):
            self.lab.sleep_closed(delay)
            self.lab.board.exchange = stale_board

        with self.assertRaisesRegex(RuntimeError, "not secure before observing"):
            program.run([self.job], self.root, self.factory, lose_proof)
        self.assertNotIn("unpark", self.lab.commands)
        self.assertNotIn("startexposure", self.lab.commands)

    def test_expired_locked_hash_and_restart(self):
        self.lab.origin += timedelta(days=1)
        rows = program.run([self.job], self.root, self.factory, self.lab.sleep_closed)
        self.assertEqual(rows[0]["state"], "expired")
        self.assertEqual(program.pending([self.job], self.root), [])
        with self.assertRaises(ValueError):
            program.pending([dict(self.job, targets=[M1])], self.root)
        self.assertEqual(self.lab.commands, [])

    def test_abandoned_job_or_restart_is_not_replayed(self):
        self.lab.values["canunpark"] = False
        with self.assertRaisesRegex(RuntimeError, "manual unpark"):
            program.run([self.job], self.root, self.factory, self.lab.sleep_closed)
        rec = next((self.root / "windows").glob("*.json"))
        self.assertEqual(json.loads(rec.read_text())["state"], "failed")
        for status in ("failed", "claimed", "running", "conditions_lost"):
            rec.write_text(json.dumps(dict(state=status)))
            with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
                program.run([self.job], self.root, self.factory, self.lab.sleep_closed)
        self.assertNotIn("startexposure", self.lab.commands)

    def test_incomplete_or_misfiled_shutdown_proof_blocks_restart(self):
        ledger = self.root / "windows"
        ledger.mkdir()
        path = ledger / "previous.json"
        for state in ("complete", "partial", "skipped", "unavailable", "conditions_lost"):
            for proof in (None, False, 1, "true"):
                with self.subTest(state=state, proof=proof):
                    record = dict(id="previous", state=state, shutdown_ok=proof, sha256="old")
                    path.write_text(json.dumps(record))
                    with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
                        program.pending([self.job], self.root)
        path.write_text(json.dumps(dict(record, id="other", shutdown_ok=True)))
        with self.assertRaisesRegex(ValueError, "mismatched window"):
            program.pending([self.job], self.root)
        path.write_text('{"state":"failed","state":"expired","id":"previous","sha256":"old"}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            program.pending([self.job], self.root)

    def test_dawn_after_opening_closes_before_a_later_dark_window(self):
        jobs = json.loads(Path("examples/program.example.json").read_text())

        def factory():
            instance = self.factory()
            dark = instance.sky.dark
            instance.sky.dark = lambda now, limit: (
                (
                    self.lab.commands.count("startexposure") != 1
                    or self.lab.commands.count("abortexposure") == 1
                )
                and dark(now, limit)
            )
            return instance

        records = program.run(jobs, self.root, factory, self.lab.sleep_closed)
        self.assertEqual([r["state"] for r in records], ["conditions_lost", "complete"])
        self.assertIn("sun", records[0]["reason"])
        self.assertFalse(records[0]["files"])
        self.assertTrue(all(r["shutdown_ok"] for r in records))
        self.assertEqual(self.lab.commands.count("abortexposure"), 1)

    def test_rain_entire_window_then_clear(self):
        self.lab.values["rainrate"] = 1
        step = self.lab.sleep_closed

        def clear(delay):
            self.lab.values["rainrate"] = 0
            step(delay)

        short = dict(self.job, end="2026-12-12T20:00:04Z")
        later = dict(self.job, id="second", start="2026-12-12T20:01:00Z", targets=[M1])
        records = program.run([short, later], self.root, self.factory, clear)
        self.assertEqual([r["state"] for r in records], ["unavailable", "complete"])
        self.assertEqual(self.lab.commands.count("unpark"), 1)
        self.assertTrue(all(r["shutdown_ok"] for r in records))

    def test_window_expires_during_slew(self):
        short = dict(self.job, end="2026-12-12T20:00:15Z", targets=[M1])
        with self.assertRaisesRegex(TimeoutError, "window"):
            program.run([short], self.root, self.factory, self.lab.sleep_closed)
        self.assertNotIn("startexposure", self.lab.commands)
        self.assertTrue(self.lab.values["atpark"])
        self.assertTrue(self.lab.plant.c.home)
        self.assertEqual(self.lab.plant.c.shutter, "closed")


class Network(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lab = Observatory()
        self.factory = self.enterContext(loopback(self.lab, self.root))
        self.session = self.factory()

    def assert_failed_window(self, message):
        jobs = json.loads(Path("examples/program.example.json").read_text())
        with self.assertRaisesRegex(RuntimeError, message):
            program.run(jobs, self.root, self.factory, self.lab.sleep_closed)
        logs = list((self.root / "windows").glob("*.json"))
        self.assertEqual(len(logs), 1)
        self.assertEqual(json.loads(logs[0].read_text())["state"], "failed")
        with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
            program.pending(jobs, self.root)
        self.assertEqual(self.lab.commands.count("startexposure"), 1)
        self.assertTrue(self.lab.get("atpark"))
        self.assertTrue(self.lab.plant.c.home)
        self.assertEqual(self.lab.plant.c.shutter, "closed")

    def test_lost_camera_abort_ack_blocks_the_next_window_even_in_rain(self):
        wait = self.lab.wait
        self.lab.lose_ack.add("abortexposure")

        def rain():
            if self.lab.requests["startexposure"]:
                self.lab.values["rainrate"] = 1
            wait()

        self.lab.wait = rain
        self.assert_failed_window("abort camera")
        self.assertEqual(self.lab.requests["abortexposure"], 1)

    def test_bad_telemetry_then_rain_is_not_an_ordinary_weather_stop(self):
        wait = self.lab.wait

        def broken_station():
            if self.lab.requests["startexposure"]:
                self.lab.weather.receive(b"{}")
                self.lab.values["rainrate"] = 1
            wait()

        self.lab.wait = broken_station
        self.assert_failed_window("weather telemetry: invalid sample")

    def test_rain_cannot_hide_unresolved_image_transfer(self):
        wait = self.lab.wait
        loading, abandoned = threading.Event(), threading.Event()
        self.lab.stall["imagearray"] = (loading, abandoned)

        def rain_during_readout():
            if loading.is_set():
                self.lab.values["rainrate"] = 1
            wait()

        self.lab.wait = rain_during_readout
        self.assert_failed_window("unresolved camera readout")
        self.assertTrue(abandoned.wait(3))
        self.assertFalse(list(self.root.glob("*.fits")))

    def test_async_park_false_positive_and_lost_ack(self):
        self.lab.values["atpark"] = False
        self.lab.lose_ack.add("park")
        self.session.shutdown()
        self.assertTrue(self.session.shutdown_ok)
        self.assertEqual(self.lab.requests["park"], 1)
        self.assertTrue(self.lab.early_park)
        self.assertFalse(self.lab.get("slewing"))

    def test_unreachable_mount_does_not_hide_closure(self):
        self.lab.plant.advance(2000)
        self.lab.plant.action("OPEN")
        self.lab.plant.action("AZ 28")
        self.lab.disconnect.add("slewing")
        self.session.cfg["shutdown_s"] = 18
        with self.assertRaisesRegex(RuntimeError, "closure=True, park=False"):
            self.session.shutdown()
        self.assertEqual(self.lab.plant.c.shutter, "closed")
        self.assertTrue(self.lab.plant.c.home)

    def test_telemetry_timeout(self):
        self.lab.delay["sitelongitude"] = 0.85
        with self.assertRaises(TimeoutError):
            self.session.observe([M1])
        self.assertTrue(self.session.shutdown_ok)
        self.assertNotIn("unpark", self.lab.commands)

    def test_continuous_slow_reply_does_not_extend_total_deadline(self):
        # Each interval is below the socket timeout, the whole response exceeds it.
        self.lab.drip["sitelongitude"] = 0.4
        with self.assertRaisesRegex(TimeoutError, "sitelongitude"):
            self.session.observe([M1])
        self.assertTrue(self.session.shutdown_ok)
        self.assertNotIn("unpark", self.lab.commands)

    def test_missing_start_ack_aborts_exposure_without_resending(self):
        self.lab.lose_ack.add("startexposure")
        with self.assertRaisesRegex(OSError, "startexposure"):
            self.session.observe([M1])
        self.assertEqual(self.lab.commands.count("startexposure"), 1)
        self.assertEqual(self.lab.commands.count("abortexposure"), 1)
        self.assertTrue(self.session.shutdown_ok)
        self.assertFalse(self.session.written)

    def test_camera_fault_stops_long_exposure_immediately(self):
        wait = self.lab.wait

        def fail_sensor():
            wait()
            if self.session.exposing and "abortexposure" not in self.lab.commands:
                self.lab.metadata["camerastate"] = 5

        self.lab.wait = fail_sensor
        with self.assertRaisesRegex(RuntimeError, "closure=True, park=True.*camera error"):
            self.session.observe([dict(M1, seconds=120)])
        self.assertEqual(self.lab.requests["abortexposure"], 1)
        self.assertEqual(self.lab.requests["imagearray"], 0)
        self.assertLess(self.lab.seconds(), 120)
        self.assertFalse(self.session.shutdown_ok)

    def test_transaction_and_site_mismatch(self):
        self.lab.wrong_tx.add("sitelatitude")
        with self.assertRaises(OSError):
            self.session.observe([M1])
        self.assertTrue(self.session.shutdown_ok)
        self.assertNotIn("unpark", self.lab.commands)

    def test_stale_exposure(self):
        self.lab.metadata["lastexposurestarttime"] = "2020-01-01T01:05:00"
        with self.assertRaisesRegex(RuntimeError, "stale exposure"):
            self.session.observe([M1])
        self.assertEqual(self.lab.requests["imagearray"], 0)
        self.assertEqual(self.session.written, [])
        self.assertTrue(self.session.shutdown_ok)

    def test_wrong_camera_shape(self):
        self.lab.metadata["numx"] = 777
        with self.assertRaisesRegex(ValueError, "monochrome"):
            self.session.observe([M1])
        self.assertFalse(self.session.written)
        self.assertTrue(self.session.shutdown_ok)

    def test_rain_while_unparking(self):
        wait = self.lab.wait

        def rain():
            if "unpark" in self.lab.commands:
                self.lab.values["rainrate"] = 0.3
            wait()

        self.lab.wait = rain
        with self.assertRaisesRegex(RuntimeError, "weather"):
            self.session.observe([M1])
        self.assertTrue(self.session.shutdown_ok)
        self.assertNotIn("startexposure", self.lab.commands)
        self.assertIn("abortslew", self.lab.commands)
        self.assertEqual(self.lab.commands.count("park"), 1)
        self.lab.plant.advance(3000, False)
        self.assertTrue(self.lab.get("atpark"))
        self.assertFalse(self.lab.get("slewing"))

    def test_invalid_coordinate_does_not_unlock(self):
        self.lab.metadata["sitelatitude"] = False
        with self.assertRaises(ValueError):
            self.session.observe([M1])
        self.assertNotIn("unpark", self.lab.commands)
        self.assertTrue(self.session.shutdown_ok)

    def test_missing_coordinate_does_not_unlock(self):
        self.lab.metadata["sitelatitude"] = None
        with self.assertRaisesRegex(OSError, "missing Alpaca value"):
            self.session.observe([M1])
        self.assertNotIn("unpark", self.lab.commands)
        self.assertTrue(self.session.shutdown_ok)
