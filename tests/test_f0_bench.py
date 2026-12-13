"""Exercise the isolated F0 tester, including negative results and pin cleanup."""

import io
import sys
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from examples import f0_logic as fixture
from hardware.retrofit.bench import placement


class LogicPins:
    """Observe the jig at the GPIO boundary, with an independent permit latch."""

    IN, OUT, PULL_DOWN = 0, 1, 2

    def __init__(self, name, board):
        self.name = name
        self.board = board
        self.mode = None

    def init(self, mode, pull=None):
        self.mode = mode

    def value(self, bit=None):
        if bit is None:
            return self.board.get(self.name, 0)
        if self.mode != self.OUT:
            raise AssertionError(self.name)
        self.board[self.name] = bit


def simulate(mode, state="ZERO", fault=None):
    d = {"AZ_OK": int(not state.startswith("AZ")), "SH_OK": int(not state.startswith("SH"))}
    pins = {
        gpio: LogicPins(name, d)
        for gpio, name in zip(fixture.GPIO, fixture.DRIVE + fixture.READ, strict=True)
    }

    def pin(gpio, direction, pull=None, value=None):
        item = pins[gpio]
        item.init(direction)
        if value is not None:
            item.value(value)
        return item

    pin.OUT, pin.IN, pin.PULL_DOWN = 1, 0, 2

    def settle(ms):
        ready = d["SAFE"] and d["KEY"] and d["AZ_OK"] and d["SH_OK"]
        dock = d["INDEX"] and d["PROOF"] and not d["MIRROR"]
        turn = d["MIRROR"] and not d["PROOF"]
        sh = d["SELECT"]
        if not ready or not (dock if sh else turn):
            d["latched"] = False
        if d["ARM"] and not d.get("armed"):
            d["DIR_Q"] = d["DIR"]
            d["latched"] = ready and (dock if sh else turn) and not d["PWM"]
        d["armed"] = d["ARM"]
        active = d["ARM"] and d["PWM"] and d.get("latched", False)
        d["AZ_PWM"] = int(active and not sh)
        d["SH_PWM"] = int(active and sh)
        d["DRIVES_OK"] = d["AZ_OK"] & d["SH_OK"]
        d["COIL_EN"] = d["SAFE"] & d["KEY"] & d["INDEX"] & sh
        if fault:
            d[fault] = 1

    answers = [mode, state]
    readings = [1650 + 141 * ((state == c + "+") - (state == c + "-")) for c in ("AZ", "SH")]
    log = io.StringIO()
    with (
        patch.dict(sys.modules, machine=SimpleNamespace(Pin=pin)),
        patch.object(time, "sleep_ms", settle, create=True),
        patch.object(fixture, "interfaces", return_value=readings),
        patch("builtins.input", side_effect=answers),
        redirect_stdout(log),
    ):
        try:
            fixture.run()
        finally:
            if any(p.mode != pin.IN for p in pins.values()):
                raise AssertionError("Driven pins after test")
    return log.getvalue()


class BenchTest(unittest.TestCase):
    def test_logic_and_trips(self):
        self.assertIn("2198", simulate("L ONLY"))
        for state in ("ZERO", "AZ+", "AZ-", "SH+", "SH-"):
            self.assertIn("CHAIN OK", simulate("CHAIN", state))

    def test_stuck_output(self):
        with self.assertRaisesRegex(ValueError, "SH_PWM"):
            simulate("L ONLY", fault="SH_PWM")
        with self.assertRaisesRegex(ValueError, "E03"):
            simulate("CHAIN", "AZ+", fault="AZ_PWM")

    def test_wrong_polarity_or_channel(self):
        for sample in ((1510, 1650), (1650, 1790)):
            with self.assertRaisesRegex(ValueError, "E05"):
                fixture.check_adc("AZ+", sample)

    def test_fixture_mapping(self):
        # A chain run must never drive either comparator output.
        self.assertEqual(fixture.GPIO[5:7], (9, 14))
        self.assertEqual(fixture.DRIVE[5:7], ("AZ_OK", "SH_OK"))
        layout = placement()
        for name, hole in (("AZ", "B9"), ("SH", "B10")):
            self.assertEqual(layout[name][2]["Y6"], layout["L"][2][hole])
        self.assertEqual(layout["RS"][2]["Y8"], "AS_TX")
        self.assertEqual(layout["RS"][2]["Y9"], "AS_RX")
