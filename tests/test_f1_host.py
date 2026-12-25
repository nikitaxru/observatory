"""The observing program drives the real board firmware over the modelled LAN."""

import json
import signal
import tempfile
import unittest
from contextlib import ExitStack, chdir
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from firmware.f1.motion import ROT, SHUT
from host import program
from host.__main__ import main
from host.api import Dome as AscomDome
from host.api import serve
from host.links import Alpaca
from sim.demo import BOARD_ID, SITE, Lab
from sim.f1 import Dome
from sim.network_demo import Observatory, loopback

PLAN = json.loads(Path("examples/plan.json").read_text())


def events(session, name):
    rows = map(json.loads, session.logfile.read_text().splitlines())
    return [row for row in rows if row["event"] == name]


class NightTests(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.out = self.enterContext(tempfile.TemporaryDirectory())
        self.session = self.lab.session(self.out)

    def once(self, test, action):
        """Do something to the dome the first time the test holds after a step."""
        wait, done = self.lab.wait, []

        def step():
            wait()
            if not done and test():
                done.append(self.lab.seconds())
                action()

        self.lab.wait = step
        return done

    def test_plan_is_observed_and_the_dome_closes(self):
        self.assertEqual(len(self.session.observe(PLAN)), 3)
        self.assertTrue(self.session.shutdown_ok)
        self.assertEqual(self.lab.plant.shutter, 0)

    def test_dome_closes_itself_when_the_server_dies_during_an_exposure(self):
        dome = self.lab.dome

        def dies(*_):
            raise SystemExit

        self.session.exposure_ready = self.session.shutdown = dies
        with self.assertRaises(SystemExit):
            self.session.observe(PLAN)
        self.assertEqual(dome.plant.shutter, 1)
        dome.run(120000)
        self.assertEqual(dome.plant.shutter, 0)
        self.assertTrue(dome.site.snapshot()["shutter_confirmed"])

    def test_board_that_started_away_from_home_finds_it_before_opening(self):
        dome = Dome()
        dome.plant.az = dome.plant.wheel = 120.0
        self.lab = Lab(dome)
        self.session = self.lab.session(self.out)
        self.assertEqual(len(self.session.observe(PLAN)), 3)

    def test_hot_bridge_puts_the_rotation_off_instead_of_ending_the_night(self):
        drive = self.lab.dome.site.drive

        def heat():
            drive.tab[ROT] = 80.0

        warmed = self.once(lambda: self.lab.plant.shutter == 1 and drive.axis == ROT, heat)
        self.session.cfg = dict(SITE, slew_timeout=180)
        self.assertEqual(len(self.session.observe(PLAN)), 3)
        self.assertTrue(warmed)

    def test_dome_turned_by_hand_is_found_again_before_the_next_exposure(self):
        def turn():
            self.lab.plant.az += 5
            self.lab.plant.wheel += 5

        turned = self.once(lambda: self.session.written and self.lab.get("slewing"), turn)
        self.session.cfg = dict(SITE, slew_timeout=300, shutdown_s=300)
        exposing = []
        put = self.lab.put

        def record(name, **params):
            if name == "startexposure":
                exposing.append(self.session.status["az"])
            put(name, **params)

        self.lab.put = record
        self.assertEqual(len(self.session.observe(PLAN)), 3)
        self.assertTrue(turned)
        self.assertNotIn(None, exposing)

    def test_dome_turned_by_hand_during_an_exposure_names_the_reason(self):
        def turn():
            self.lab.plant.az += 3
            self.lab.plant.wheel += 3

        self.once(lambda: self.session.exposing, turn)
        self.session.cfg = dict(SITE, shutdown_s=300)
        with self.assertRaisesRegex(RuntimeError, "azimuth lost during exposure"):
            self.session.observe([dict(PLAN[0], seconds=30)])
        self.assertTrue(self.session.shutdown_ok)

    def test_opening_waits_for_clear_s_of_good_weather(self):
        self.lab.weather.cfg = dict(SITE, clear_s=20)
        self.lab.values["rainrate"] = 1
        self.lab.wait()
        self.lab.values["rainrate"] = 0
        self.lab.wait()
        dry = self.lab.seconds()
        self.session.wait_conditions()
        self.assertGreater(self.lab.seconds() - dry, 20)

    def test_lost_reply_ends_the_night_and_shutdown_starts_a_new_session(self):
        port = self.lab.board.port
        read = port.read_until

        def lose(size):
            port.read_until = read
            read(size)
            raise TimeoutError("lost reply")

        def cut():
            port.read_until = lose

        self.once(lambda: self.session.exposing, cut)
        with self.assertRaisesRegex(TimeoutError, "lost reply"):
            self.session.observe(PLAN)
        self.assertTrue(self.session.shutdown_ok)
        self.assertTrue(self.lab.secured())

    def test_latched_fault_is_restarted_once_and_the_dome_closes(self):
        self.once(lambda: self.session.exposing, lambda: self.lab.dome.site.fail("rot_stall"))
        self.session.cfg = dict(SITE, shutdown_s=300)
        with self.assertRaisesRegex(RuntimeError, "controller: rot_stall"):
            self.session.observe(PLAN)
        self.assertTrue(self.session.shutdown_ok)
        self.assertEqual(self.lab.plant.shutter, 0)
        self.assertIs(events(self.session, "shutdown")[0]["restarted"], True)

    def test_fault_that_returns_after_the_restart_is_loud(self):
        self.lab.plant.faults["wd_stuck"] = 1
        self.lab.dome.site.fail("watchdog_wd2")
        with self.assertRaisesRegex(RuntimeError, "closure=False.*controller: watchdog_wd2"):
            self.session.shutdown()
        resets = [text for _, text in self.lab.plant.trace if text == "machine.reset"]
        self.assertEqual(len(resets), 1)

    def test_stop_signal_during_an_exchange_still_closes_the_dome(self):
        port = self.lab.board.port
        read = port.read_until
        self.session.stop = program.Stop()

        def interrupted(size):
            port.read_until = read
            signal.raise_signal(signal.SIGBREAK)
            return read(size)

        def arm():
            port.read_until = interrupted

        self.once(lambda: self.session.exposing, arm)
        # Only Windows has SIGBREAK.
        with patch.object(signal, "SIGBREAK", signal.SIGUSR1, create=True), ExitStack() as stack:
            self.session.stop.install(stack)
            with self.assertRaisesRegex(InterruptedError, "stop requested"):
                self.session.observe(PLAN)
        self.assertTrue(self.session.shutdown_ok)


class CloseTests(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        site = json.loads(Path("examples/site.example.json").read_text())
        site.update(SITE, commissioned=True, simulate=False, shutdown_s=300)
        site["lan"] = dict(ip="192.168.44.20", board_id=BOARD_ID)
        for field in ("clear_s", "wind_max", "mqtt", "lat", "telescope", "camera"):
            del site[field]
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8-sig")

    def close(self):
        with (
            chdir(self.root),
            patch("sys.argv", ["host", "close"]),
            patch("sys.stdout", StringIO()) as out,
            patch("host.__main__.Clock", return_value=self.lab),
            patch("host.__main__.controller", side_effect=lambda *_: self.lab.connect()),
        ):
            main()
        return out.getvalue()

    def test_close_clears_a_latched_fault_without_touching_the_telescope(self):
        self.lab.action("OPEN")
        self.lab.action("AZ 60")
        self.lab.dome.site.fail("rot_stall")
        self.lab.board.port.close()
        self.assertEqual(self.close(), "Dome closed\n")
        self.assertTrue(self.lab.secured())
        self.assertEqual(self.lab.commands, [])

    def test_close_that_cannot_be_confirmed_exits_with_an_error(self):
        self.lab.plant.selector[SHUT] = "manual"
        self.lab.board.port.close()
        with self.assertRaises(SystemExit) as stopped:
            self.close()
        self.assertIn("not confirmed closed", stopped.exception.code)


class ServiceTests(unittest.TestCase):
    """The dome as an ASCOM device, and a telescope pointed by somebody else."""

    def setUp(self):
        self.lab = Lab()
        out = self.enterContext(tempfile.TemporaryDirectory())
        self.session = self.lab.session(out)
        self.session.cfg = dict(SITE, client_timeout=600, shutdown_s=300)
        self.dome = AscomDome(self.session)

    def tick(self, seconds):
        end = self.lab.seconds() + seconds
        while self.lab.seconds() < end:
            self.lab.wait()
            self.dome.refresh()

    def put(self, key, **params):
        self.dome.command("PUT", key, params)

    def opened(self):
        self.put("connected", connected="true")
        self.tick(3)
        self.put("openshutter")
        self.tick(20)
        self.assertEqual(self.lab.plant.shutter, 1)

    def test_abort_in_the_rain_does_not_leave_the_dome_open(self):
        self.opened()
        self.lab.values["rainrate"] = 1
        self.tick(1)
        self.assertTrue(self.session.status["protect"])
        self.put("abortslew")
        self.tick(60)
        self.assertTrue(self.lab.secured())

    def test_close_in_the_rain_waits_for_lost_plates(self):
        plant, site = self.lab.plant, self.lab.dome.site
        self.opened()
        self.lab.values["rainrate"] = 1
        while not site.saw_load or plant.shutter > 0.5:
            self.tick(1)
        plant.faults["plates"] = True
        self.tick(20)
        self.assertGreater(plant.shutter, 0)
        plant.faults["plates"] = False
        self.tick(20)
        self.assertTrue(self.lab.secured())

    def test_abort_whose_reply_is_lost_in_the_rain_still_closes(self):
        self.opened()
        board = self.session.board
        exchange = board.exchange

        def lose(good, command=""):
            board.exchange = exchange
            exchange(good, command)
            raise TimeoutError("lost reply")

        self.lab.values["rainrate"] = 1
        self.tick(1)
        board.exchange = lose
        with self.assertRaisesRegex(TimeoutError, "lost reply"):
            self.put("abortslew")
        self.tick(60)
        self.assertTrue(self.lab.secured())

    def test_turn_that_ends_elsewhere_is_an_error_until_the_next_command(self):
        self.opened()
        self.put("slewtoazimuth", azimuth="90")
        self.tick(3)
        self.assertTrue(self.dome.command("GET", "slewing", {}))
        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.put("slewtoazimuth", azimuth="60")
        self.lab.dome.site.stop()
        self.tick(5)
        with self.assertRaisesRegex(RuntimeError, "away from the requested azimuth"):
            self.dome.command("GET", "slewing", {})
        self.put("slewtoazimuth", azimuth="60")
        self.tick(60)
        self.assertFalse(self.dome.command("GET", "slewing", {}))

    def test_new_connection_clears_a_fault_only_once_the_dome_is_closed(self):
        self.opened()
        self.put("slaved", slaved="true")
        get = self.lab.get

        def lost(name, **params):
            self.lab.get = get
            raise OSError("telescope reply lost")

        self.lab.get = lost
        self.tick(1)
        with self.assertRaisesRegex(RuntimeError, "telescope reply lost"):
            self.put("connected", connected="true")
        self.tick(60)
        self.assertTrue(self.lab.secured())
        self.put("connect")
        self.tick(3)
        self.put("openshutter")
        self.tick(20)
        self.assertEqual(self.lab.plant.shutter, 1)

    def test_service_exit_closes_the_dome_and_leaves_the_telescope_alone(self):
        self.opened()
        self.session.stop = program.Stop()
        self.session.stop.request()
        self.lab.get = self.lab.put = None
        with patch("host.api.socketserver.UDPServer"), self.assertRaises(InterruptedError):
            serve(self.session, 0)
        self.assertTrue(self.session.shutdown_ok)
        self.assertTrue(self.lab.secured())

    def test_shutdown_asks_again_for_a_close_ended_by_a_hand_on_the_selector(self):
        self.opened()
        site, wait = self.lab.dome.site, self.lab.wait
        turned = []

        def later():
            wait()
            if not turned and site.goal == "close":
                turned.append(self.lab.seconds())
                self.lab.plant.selector[SHUT] = "manual"
            elif turned and self.lab.seconds() - turned[0] > 20:
                self.lab.plant.selector[SHUT] = "board"

        self.lab.wait = later
        self.session.close_dome()
        self.assertTrue(turned and self.lab.secured())

    def test_follow_holds_the_dome_while_the_telescope_points_too_low(self):
        self.session.cfg["max_session_s"] = 240
        self.lab.values["atpark"] = False
        self.lab.target = dict(ra=5, dec=-60)
        turned = []

        def later():
            wait()
            second = self.lab.seconds() - start
            if 90 < second < 150:
                self.lab.target = dict(ra=5, dec=20)
            elif second >= 150:
                self.lab.target = dict(ra=5, dec=-60)
                turned.append(self.lab.plant.speed[ROT])

        start, wait, self.lab.wait = self.lab.seconds(), self.lab.wait, later
        self.session.follow_external()
        self.assertTrue(self.session.shutdown_ok)
        self.assertEqual(len(events(self.session, "outside_elevation")), 2)
        self.assertGreater(len(turned), 100)


class LatencyTests(unittest.TestCase):
    def test_slow_telescope_replies_do_not_outlast_the_reply_token(self):
        lab = Observatory()
        lab.latency_ms = 400
        with (
            tempfile.TemporaryDirectory() as root,
            loopback(lab, root, dict(slew_timeout=300, max_session_s=900, shutdown_s=300)) as make,
        ):
            session = make()
            self.assertIsInstance(session.telescope, Alpaca)
            self.assertEqual(len(session.observe([dict(PLAN[0], frames=1)])), 1)
            self.assertTrue(session.shutdown_ok)


class DaytimeTests(unittest.TestCase):
    def setUp(self):
        self.lab = Observatory()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lab.origin -= timedelta(minutes=5)
        self.job = json.loads(Path("examples/program.example.json").read_text())[0]
        self.job["targets"] = [dict(self.job["targets"][0], frames=1)]
        self.naps = 0

    def run_window(self, disturb):
        def sleep(seconds):
            self.naps += 1
            disturb(self.naps)
            self.lab.origin += timedelta(seconds=seconds)

        return program.run([self.job], self.root, lambda: self.lab.session(self.root), sleep)

    def test_one_bad_reading_is_checked_again(self):
        def glitch(nap):
            if nap == 2:
                self.lab.plant.expander.nack_reads = 1
                self.lab.dome.run(15)

        (record,) = self.run_window(glitch)
        self.assertEqual(record["state"], "complete")

    def test_all_stop_open_by_day_is_waited_out(self):
        self.lab.plant.all_stop = True

        def close_door(nap):
            if nap == 3:
                self.lab.plant.all_stop = False

        (record,) = self.run_window(close_door)
        self.assertEqual(record["state"], "complete")

    def test_all_stop_still_open_at_the_start_refuses_the_window(self):
        self.lab.plant.all_stop = True
        with self.assertRaisesRegex(RuntimeError, "not secure before observing window"):
            self.run_window(lambda _: None)
        self.assertNotIn("startexposure", self.lab.commands)
        self.assertEqual(len(program.pending([self.job], self.root)), 1)


if __name__ == "__main__":
    unittest.main()
