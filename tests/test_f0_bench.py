"""Exercise the isolated F0 tester, including negative results and pin cleanup."""

import io
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from examples import f0_logic as fixture
from hardware.retrofit import bench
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


def simulate(mode, state="ZERO", fault=None, profile="F0"):
    d = {"AZ_OK": int(not state.startswith("AZ")), "SH_OK": int(not state.startswith("SH"))}
    gpio_map = fixture.M1_GPIO if profile == "M1" else fixture.GPIO
    pins = {
        gpio: LogicPins(name, d)
        for gpio, name in zip(gpio_map, fixture.DRIVE + fixture.READ, strict=True)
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
            fixture.run(profile)
        finally:
            if any(p.mode != pin.IN for p in pins.values()):
                raise AssertionError("Driven pins after test")
    return log.getvalue()


class BenchTest(unittest.TestCase):
    def test_component_offer_must_match_every_kicad_reference(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "export"
            target.mkdir()
            source = Path(tmp) / "register.csv"
            source.write_text(
                "Поз.;Кол.;Статус;Деталь;Условие;Дата;Цена;Ссылка;KiCad\n"
                "C11 C31;2;По схеме;Kemet;;2026-12-13;21;https://example.com;100n | 100n / 16V\n"
            )
            with patch.object(bench, "COMPONENTS", source):
                bench.export_components(target, {"C11": "100n", "C31": "100n / 16V"})
                with self.assertRaisesRegex(ValueError, "C31 is 1u"):
                    bench.export_components(target, {"C11": "100n", "C31": "1u"})

    def test_m1_octal_psram(self):
        self.assertFalse(set(fixture.M1_GPIO) & {35, 36, 37, 48})
        self.assertEqual(fixture.M1_GPIO[10:13], (47, 42, 38))
        self.assertIn("2198", simulate("L ONLY", profile="M1"))
        for state in ("ZERO", "AZ+", "AZ-", "SH+", "SH-"):
            self.assertIn("CHAIN OK", simulate("CHAIN", state, profile="M1"))
        with self.assertRaisesRegex(ValueError, "Unknown fixture"):
            fixture.run("bad")

    def test_m1_dip_and_analog_ports(self):
        boards = placement(modular=True)
        self.assertEqual(set(boards), {"L", "AZ", "SH"})
        self.assertEqual(boards["L"][1]["U11"][-1], "H4")
        for name in ("AZ", "SH"):
            ports = boards[name][2]
            self.assertEqual(ports["B3"], "V5")
            self.assertEqual(ports["B6"], name + "_SIM")
            self.assertEqual(ports["B7"], name + "_RAW")
            self.assertEqual(ports["B8"], name + "_TEST")
            self.assertNotIn("Y8", ports)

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
        self.assertEqual(layout["RS"][2]["J10"], "AS_TX")
        self.assertEqual(layout["RS"][2]["J11"], "AS_RX")
