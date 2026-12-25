"""Failure boundaries when a scheduler returns to a still-powered observatory."""

import json
import signal
import tempfile
import unittest
from contextlib import ExitStack, chdir
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from host import program
from host.__main__ import emergency_session, main
from sim.audiostar import PROFILE, AudioStarLab
from sim.network_demo import Observatory, loopback


class Restart(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(program.owner(self.root))
        self.plan = json.loads(Path("examples/program.example.json").read_text())
        self.lab = AudioStarLab()
        self.factory = self.enterContext(loopback(self.lab, self.root, {"audiostar": PROFILE}))
        s = self.factory()
        self.site = dict(s.cfg, usb="sim", camera=s.camera.url, telescope=s.telescope.url)
        name, start, _, digest, _ = program.windows(self.plan)[0]
        self.path = self.root / "windows" / (name + ".json")
        self.path.parent.mkdir()
        self.record = dict(
            id=name,
            claimed=start.isoformat(),
            started=start.isoformat(),
            log=s.logfile.name,
            sha256=digest,
            station=program.fingerprint(self.site),
            state="running",
        )
        program.write_record(self.path, self.record, creating=True)
        self.lab.action("OPEN")
        self.lab.ready = self.lab.seconds() + 120

    def restart(self, connect=None):
        return program.startup(self.plan, self.root, self.site, self.lab, connect or self.factory)

    def assert_failed(self):
        record = json.loads(self.path.read_text())
        self.assertEqual(record["state"], "interrupted")
        self.assertIs(record["shutdown_ok"], False)
        connect = Mock()
        with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
            self.restart(connect)
        connect.assert_not_called()

    def test_cli_emergency_path_does_not_start_mqtt_or_call_observe(self):
        site = dict(
            self.site,
            commissioned=True,
            simulate=False,
            client_timeout=30,
            mqtt={"host": "127.0.0.1", "port": 1, "topic": "not-used", "tls": False},
        )
        path = self.root / "observations" / "windows" / self.path.name
        path.parent.mkdir(parents=True)
        program.write_record(path, self.record | {"station": program.fingerprint(site)})
        (self.root / "site.json").write_text(json.dumps(site))
        (self.root / "plan.json").write_text(json.dumps(self.plan))
        with (
            chdir(self.root),
            patch("sys.argv", ["host", "program", "--plan", "plan.json"]),
            patch("host.__main__.Clock", return_value=self.lab),
            patch("host.__main__.controller", return_value=self.lab.board),
            patch("host.__main__.Weather", side_effect=AssertionError("started weather")),
            patch("host.session.Session.observe", side_effect=AssertionError("started observing")),
        ):
            with self.assertRaisesRegex(RuntimeError, "stopped, inspect"):
                main()
            with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
                main()
        self.assertTrue(json.loads(path.read_text())["shutdown_ok"])
        self.assertEqual(self.lab.commands, ["abortexposure", "tracking"])
        self.assertTrue(self.lab.secured())

    def test_stop_during_window_wait_secures_the_dome_and_leaves_the_window_open(self):
        self.path.rename(self.root / "previous.json")
        self.lab.ready = 0
        self.lab.origin -= timedelta(minutes=2)
        stop = program.Stop()

        def cancel(delay):
            stop.request()
            stop.sleep(delay)

        with self.assertRaisesRegex(InterruptedError, "stop requested"):
            program.run(self.plan, self.root, self.factory, cancel)
        self.assertTrue(self.lab.secured())
        self.assertEqual(self.lab.track_commands, [False])
        self.assertFalse(self.path.exists())
        self.assertEqual(len(program.pending(self.plan, self.root)), 2)
        self.assertNotIn("startexposure", self.lab.commands)

    def test_dome_that_closed_itself_is_stopped_once_and_not_reopened(self):
        self.lab.dome.run(120000)
        self.assertTrue(self.lab.secured())
        self.lab.ready = self.lab.seconds() + 60
        with self.assertRaisesRegex(RuntimeError, "stopped, inspect"):
            self.restart(self.reconnected)
        with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
            self.restart(self.reconnected)
        self.assertTrue(json.loads(self.path.read_text())["shutdown_ok"])
        self.assertEqual(self.lab.commands, ["abortexposure", "tracking"])
        self.assertTrue(self.lab.secured())

    def reconnected(self):
        self.lab.plant.wiz.hang_up(0)
        self.lab.board = self.lab.connect()
        return self.factory()

    def test_stop_signal_during_an_exposure_closes_and_blocks_the_next_start(self):
        self.path.unlink()
        self.lab.ready = 0
        self.lab.action("CLOSE")
        stop = program.Stop()

        def factory():
            session = self.factory()
            session.stop = stop
            return session

        wait = self.lab.wait

        def terminate():
            wait()
            if "startexposure" in self.lab.commands and not stop.requested:
                signal.raise_signal(signal.SIGTERM)

        self.lab.wait = terminate
        with ExitStack() as stack:
            stop.install(stack)
            with self.assertRaisesRegex(InterruptedError, "stop requested"):
                program.run(self.plan, self.root, factory, self.lab.sleep_closed)
        record = json.loads(self.path.read_text())
        self.assertEqual((record["state"], record["shutdown_ok"]), ("failed", True))
        self.assertEqual(self.lab.commands[-2:], ["abortexposure", "tracking"])
        self.assertTrue(self.lab.secured())
        with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
            self.restart(Mock())

    def test_other_owner_cannot_issue_stop(self):
        with self.assertRaisesRegex(RuntimeError, "exclusive ownership"):
            with program.owner(self.root):
                self.fail("second owner")

    def test_directory_failure_not_mistaken_for_an_empty_ledger(self):
        with patch.object(Path, "iterdir", side_effect=PermissionError("ledger denied")):
            with self.assertRaises(PermissionError):
                program.pending(self.plan, self.root)

    def test_unknown_stale_or_already_claimed_incident_cannot_touch_hardware(self):
        blocked = Mock()
        for override in [
            {"state": "claimed"},
            {"state": "failed"},
            {"state": "interrupted"},
            {"sha256": "other"},
            {"station": "old"},
            {"log": "missing"},
            {"started": (self.lab.utc() + timedelta(seconds=1)).isoformat()},
            {"shutdown_ok": False},
        ]:
            with self.subTest(override=override):
                program.write_record(self.path, self.record | override)
                with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
                    self.restart(blocked)
        program.write_record(self.path, self.record)
        self.lab.origin += timedelta(days=1)
        with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
            self.restart(blocked)
        blocked.assert_not_called()

    def test_previous_problem_also_blocks_recovery_of_a_valid_record(self):
        for state in ("failed", "running"):
            program.write_record(
                self.path.with_name("z.json"), self.record | {"id": "z", "state": state}
            )
            blocked = Mock()
            with self.assertRaisesRegex(RuntimeError, "inspect interrupted"):
                self.restart(blocked)
            blocked.assert_not_called()

    def test_crash_during_emergency_shutdown_is_not_replayed(self):
        def crash():
            self.assertEqual(json.loads(self.path.read_text())["state"], "interrupted")
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.restart(crash)
        self.assert_failed()

    def test_usb_absent_still_aborts_camera_and_stops_mount(self):
        with (
            ExitStack() as stack,
            patch("host.__main__.controller", side_effect=OSError("USB gone")),
            patch("sys.stderr"),
        ):

            def offline():
                return emergency_session(stack, self.site, self.root, self.lab)

            with self.assertRaisesRegex(RuntimeError, "closure=False.*controller unavailable"):
                self.restart(offline)
        self.assertEqual(self.lab.commands, ["abortexposure", "tracking"])
        self.assertFalse(self.lab.get("tracking"))
        self.assert_failed()

    def test_camera_capability_read_failure_never_implies_authorization(self):
        self.lab.disconnect.add("canabortexposure")
        with self.assertRaisesRegex(RuntimeError, "abort camera"):
            self.restart()
        self.assertNotIn("abortexposure", self.lab.commands)
        self.assertTrue(self.lab.secured())
        self.assertFalse(self.lab.get("tracking"))
        self.assert_failed()

    def test_lost_tracking_ack_cannot_authorize_restart(self):
        self.lab.lose_ack.add("tracking")
        with self.assertRaisesRegex(RuntimeError, "tracking stop"):
            self.restart()
        self.assertEqual(self.lab.track_commands, [False])
        self.assertTrue(self.lab.secured())
        self.assertFalse(self.factory().audiostar.can_resume)
        self.assert_failed()

    def test_stop_aborts_existing_slew_without_starting_another(self):
        self.lab.ready = 0
        self.lab.arrive = self.lab.seconds() + 10
        with self.assertRaisesRegex(RuntimeError, "stopped, inspect"):
            self.restart()
        self.assertEqual(self.lab.commands, ["abortslew", "tracking"])
        self.assertTrue(self.lab.secured())
        self.assertTrue(json.loads(self.path.read_text())["shutdown_ok"])
        self.assertFalse(self.factory().audiostar.can_resume)

    def test_already_reading_waits_for_idle_without_aborting(self):
        self.lab.ready = 0
        self.lab.metadata["camerastate"] = 3
        wait = self.lab.wait

        def finish():
            wait()
            if self.lab.secured():
                self.lab.metadata["camerastate"] = 0

        self.lab.wait = finish
        with self.assertRaisesRegex(RuntimeError, "stopped, inspect"):
            self.restart()
        self.assertEqual(self.lab.commands, ["tracking"])
        self.assertTrue(json.loads(self.path.read_text())["shutdown_ok"])

    def test_stale_idle_while_dome_closes_never_certifies_the_camera(self):
        self.lab.ready = 0
        session = self.factory()
        session.cfg["shutdown_s"] = 12
        wait = self.lab.wait

        def download_stalls():
            wait()
            if not self.lab.get("tracking"):
                self.lab.metadata["camerastate"] = 4

        self.lab.wait = download_stalls
        with self.assertRaisesRegex(RuntimeError, "closure=True, stopped=True.*camera not idle"):
            self.restart(lambda: session)
        self.assertEqual(self.lab.commands, ["tracking"])
        self.assertTrue(self.lab.secured())
        self.assert_failed()

    def test_regular_driver_does_not_begin_park_during_recovery(self):
        lab = Observatory()
        lab.values.update(atpark=False, tracking=True)
        session = lab.session(self.root)
        session.shutdown(interrupted=True)
        self.assertTrue(session.shutdown_ok)
        self.assertEqual(lab.commands, ["tracking"])
        self.assertFalse(lab.get("tracking"))
