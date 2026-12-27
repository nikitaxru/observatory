"""One command from the server's console drives the real board firmware."""

import ast
import signal
import subprocess
import sys
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from firmware.f1.motion import ROT
from host.board import Keys, run
from sim.demo import Lab


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.keys = Keys()
        self.out = self.enterContext(patch("sys.stdout", StringIO()))

    def run_command(self, command):
        run(self.lab.board, command, self.lab, self.keys)

    def script(self, *steps):
        """Run each action the first time its test holds after a step, one after another."""
        wait, left = self.lab.wait, list(steps)

        def step():
            wait()
            if left and left[0][0]():
                left.pop(0)[1]()

        self.lab.wait = step
        self.addCleanup(lambda: self.assertEqual(left, []))

    def later(self, seconds):
        start = []

        def test():
            start.append(self.lab.seconds())
            return self.lab.seconds() - start[0] >= seconds

        return test

    def turning(self):
        return self.lab.plant.speed[ROT]

    def press_noting(self, seen, read):
        def press():
            seen.append(read())
            self.keys.press()

        return press

    def lose_a_reply(self):
        port = self.lab.board.port
        read = port.read_until

        def lose(size):
            port.read_until = read
            read(size)
            raise TimeoutError("lost reply")

        port.read_until = lose

    def test_open_holds_the_shutter_open_until_ctrl_c_and_then_closes_it(self):
        self.script((self.later(60), self.keys.press))
        self.run_command("OPEN")
        self.assertIn("shutter=open", self.out.getvalue())
        self.assertTrue(self.lab.secured())
        self.assertTrue(self.out.getvalue().endswith("Dome closed\n"))

    def test_turn_is_held_until_ctrl_c_and_then_the_dome_goes_home(self):
        self.script((lambda: "mode=idle  az=89 " in self.out.getvalue(), self.keys.press))
        self.run_command("AZ 90.0")
        self.assertTrue(self.lab.secured())

    def test_ctrl_c_on_the_move_stops_the_dome_until_the_next_ctrl_c(self):
        speeds = []
        self.script(
            (self.turning, self.keys.press),
            (self.later(10), self.press_noting(speeds, self.turning)),
        )
        self.run_command("AZ 200.0")
        self.assertEqual(speeds, [0])
        self.assertTrue(self.lab.secured())

    def test_two_ctrl_c_at_once_stop_the_dome_and_close_it(self):
        def twice():
            self.keys.press()
            self.keys.press()

        self.script((self.turning, twice))
        self.run_command("AZ 200.0")
        self.assertIn("Stopped", self.out.getvalue())
        self.assertTrue(self.lab.secured())

    def test_shutter_stopped_half_way_is_closed_on_leaving(self):
        plant, strokes = self.lab.plant, []
        self.script(
            (lambda: 0.3 < plant.shutter < 0.7, self.keys.press),
            (self.later(10), self.press_noting(strokes, lambda: plant.shutter)),
        )
        self.run_command("OPEN")
        self.assertTrue(0.3 < strokes[0] < 0.9)
        self.assertTrue(self.lab.secured())

    def test_stop_keeps_an_open_dome_as_it_is_until_ctrl_c(self):
        self.lab.action("OPEN")
        strokes = []
        self.script((self.later(10), self.press_noting(strokes, lambda: self.lab.plant.shutter)))
        self.run_command("STOP")
        self.assertEqual(strokes, [1])
        self.assertTrue(self.lab.secured())

    def test_stopped_dome_outlives_a_lost_reply(self):
        speeds = []
        self.script(
            (self.turning, self.keys.press),
            (self.later(3), self.lose_a_reply),
            (self.later(10), self.press_noting(speeds, self.turning)),
        )
        self.run_command("AZ 200.0")
        self.assertEqual(speeds, [0])
        self.assertTrue(self.lab.secured())

    def test_reply_lost_under_an_open_shutter_ends_with_the_dome_closed(self):
        self.script((lambda: self.lab.plant.shutter == 1, self.lose_a_reply))
        with self.assertRaisesRegex(SystemExit, "shutter is not open"):
            self.run_command("OPEN")
        self.assertTrue(self.lab.secured())

    def test_reply_lost_before_the_move_is_seen_ends_with_the_dome_closed(self):
        self.lab.action("OPEN")
        self.lose_a_reply()
        with self.assertRaisesRegex(SystemExit, "no answer from the board"):
            self.run_command("OPEN")
        self.assertTrue(self.lab.secured())

    def test_board_silent_under_a_latched_fault_is_closed_once_it_answers(self):
        port = self.lab.board.port
        read, until = port.read_until, []

        def silent(size):
            if self.lab.seconds() > until[0]:
                port.read_until = read
                return read(size)
            raise TimeoutError("no reply")

        def cut():
            self.lab.dome.site.fail("rot_stall")
            until.append(self.lab.seconds() + 15)
            port.read_until = silent

        self.script((lambda: self.lab.plant.shutter == 1, cut))
        with self.assertRaisesRegex(SystemExit, "no answer from the board"):
            self.run_command("OPEN")
        self.assertTrue(self.lab.secured())

    def test_fault_under_an_open_shutter_is_restarted_and_the_dome_closes(self):
        site = self.lab.dome.site
        self.script((lambda: self.lab.plant.shutter == 1, lambda: site.fail("rot_stall")))
        with self.assertRaisesRegex(SystemExit, "controller: rot_stall"):
            self.run_command("OPEN")
        self.assertTrue(self.lab.secured())

    def test_fault_while_stopped_is_an_error_and_the_dome_closes(self):
        self.lab.action("OPEN")
        self.script((self.later(5), lambda: self.lab.dome.site.fail("rot_stall")))
        with self.assertRaisesRegex(SystemExit, "controller: rot_stall"):
            self.run_command("STOP")
        self.assertTrue(self.lab.secured())

    def test_fault_between_the_last_poll_and_ctrl_c_is_still_an_error(self):
        self.lab.action("OPEN")

        def fail_and_press():
            self.lab.dome.site.fail("rot_stall")
            self.keys.press()

        self.script((self.later(5), fail_and_press))
        with self.assertRaisesRegex(SystemExit, "cleared by a restart"):
            self.run_command("STOP")
        self.assertTrue(self.lab.secured())

    def test_turn_ended_by_somebody_else_is_an_error(self):
        self.script((self.turning, self.lab.dome.site.stop))
        with self.assertRaisesRegex(SystemExit, "away from the requested azimuth"):
            self.run_command("AZ 200.0")
        self.assertTrue(self.lab.secured())

    def test_ctrl_c_before_the_permit_cancels_the_command(self):
        self.keys.press()
        with self.assertRaisesRegex(SystemExit, "Cancelled"):
            self.run_command("OPEN")
        self.lab.dome.run(20000)
        self.assertEqual(self.lab.plant.shutter, 0)

    def test_status_and_close_do_not_need_a_permit(self):
        self.run_command("")
        self.assertEqual(self.out.getvalue().count("\n"), 1)
        self.lab.action("OPEN")
        self.run_command("CLOSE")
        self.assertTrue(self.lab.secured())

    def test_refused_command_names_the_reason(self):
        with self.assertRaisesRegex(SystemExit, "AZ 400 rejected: invalid"):
            self.run_command("AZ 400")

    def test_latched_fault_refuses_a_move_and_restart_clears_it(self):
        self.lab.dome.site.fail("rot_stall")
        with self.assertRaisesRegex(SystemExit, "controller: rot_stall. Nothing was moved"):
            self.run_command("OPEN")
        self.run_command("RESTART")
        self.lab.dome.run(5000)
        self.assertEqual(self.lab.dome.site.snapshot()["fault"], "")


class KeyTests(unittest.TestCase):
    def test_ctrl_c_is_counted_and_not_raised(self):
        with Keys() as keys:
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
            self.assertEqual([keys.take(), keys.take(), keys.take()], [True, True, False])


class OldServerTests(unittest.TestCase):
    """Windows 7 ends at Python 3.8, and a server under test has no libraries installed."""

    def test_utility_imports_without_any_library(self):
        absent = "pycurl", "numpy", "astropy", "serial", "paho"
        code = f"import sys; sys.modules.update(dict.fromkeys({absent}, None)); import host.board"
        subprocess.run([sys.executable, "-c", code], check=True)
        for name in ("host/board.py", "host/lan.py", "host/links.py", "host/standby.py"):
            ast.parse(Path(name).read_text(), feature_version=(3, 8))


if __name__ == "__main__":
    unittest.main()
