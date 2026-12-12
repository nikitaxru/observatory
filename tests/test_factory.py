"""Real fixture handlers on virtual pins. No dependence on previous CAD builds."""

import io
import json
import math
import sys
import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factory import service
from factory.inspection import checklist, validate
from factory.runner import Link, check, check_cold
from factory.spec import Vector, diagnose, expected_mask, supply_errors, vectors
from firmware import wire
from sim.assembly import Bench


def bench(**fault):
    return Bench(fault, logic=SimpleNamespace(outputs=lambda *_: 0))


class FixtureTest(unittest.TestCase):
    def test_cold_diode_window_with_divider_and_measurement_errors(self):
        # Two independent 1% dividers, including R1 ahead of the IR divider.
        # Assume +/-25 mV of additional error per reconstructed rail.
        def readings(mv, series=0):
            for top, bottom, error in product((9900, 10100), (9900, 10100), (-25, 25)):
                yield 2 * mv * bottom / (series + top + bottom) + error

        for v5, r1, drop in product((4900, 5100), (217.8, 222.2), (0, 500, 900, 1400)):
            for ir, vsys in product(readings(v5, r1), readings(v5 - drop)):
                errors = supply_errors([ir, 3300, vsys], usb=False)
                self.assertEqual(bool(errors), drop in (0, 1400), (v5, r1, drop, ir, vsys))

    def test_usb_hides_open_diode_but_j1_only_test_rejects_it(self):
        lab = bench(d1_drop=5000)
        lab.logic.outputs = lambda inputs, drive, _: expected_mask(Vector("", inputs, drive))
        self.assertEqual(check(*lab.links(), {})["result"], "PASS")
        lab.dut.execute = Mock(side_effect=AssertionError("no DUT commands"))
        result = lab.accept({})
        self.assertEqual(result["result"], "FAIL")
        self.assertIn("D1", " ".join(result["errors"]))
        self.assertNotIn("power", result)
        self.assertFalse(lab.powered())

    def test_usb_backfeed_refuses_to_turn_on_j1(self):
        lab = bench()
        result = {}
        self.assertFalse(check_cold(lab.links()[1], result))
        self.assertEqual(result["result"], "FAIL")
        self.assertTrue(all(not step["powered"] for step in result["cold_power"]))
        self.assertFalse(lab.powered())

    def test_rail_decay_allowed_only_with_j1_off(self):
        lab = bench()
        lab.usb = False
        rails = lab.rails

        def with_residual_charge():
            if lab.powered():
                return rails()
            # VSYS crosses 250 mV at 355 ms, between two readings.
            residual = math.exp(-lab.us / 180000)
            return 0, 1300 * residual, 1800 * residual

        lab.rails = with_residual_charge
        result = {}
        self.assertTrue(check_cold(lab.links()[1], result))
        self.assertEqual(result["result"], "INCOMPLETE")
        self.assertEqual([r["powered"] for r in result["cold_power"]], [0, 0, 0, 1, 0])
        self.assertFalse(lab.powered())

    def test_fixture_identity_change_blocks_functional_test(self):
        lab = bench()
        lab.usb = False
        result = {}
        self.assertTrue(check_cold(lab.links()[1], result))
        lab.usb = True
        dut, jig = lab.links()
        jig.port.protocol.uid = "2" * 16
        check(dut, jig, result)
        self.assertEqual(result["result"], "INCOMPLETE")
        self.assertIn("fixture changed", result["errors"][0])
        self.assertEqual(result["power"], [])

    def test_legacy_service_cannot_run_a_single_vector(self):
        for side in ("dut", "jig"):
            with self.subTest(side=side):
                lab = bench()
                dut, jig = lab.links()
                getattr(lab, side).role = side + "-e1"
                lab.dut.execute = Mock(side_effect=AssertionError("no pulse allowed"))
                report = check(dut, jig, {})
                self.assertEqual(report["result"], "INCOMPLETE")
                self.assertIn("rejected frame", report["errors"][0])
                self.assertEqual(report["rows"], [])

    def test_current_input_dividers(self):
        lab = bench()
        lab.jig.execute("supply", 1)
        lab.jig.execute("set", [0, 3, 0])
        self.assertEqual(lab.dut.execute("pulse", 0)[1:3], [841, 841])
        for ref, channel, connector in (
            ("R27", 1, "J5.5/AZ_I"),
            ("R36", 1, "J5.5/AZ_I"),
            ("R28", 2, "J6.5/SH_I"),
            ("R37", 2, "J6.5/SH_I"),
        ):
            for resistance in (1e12, 4700):
                with self.subTest(ref=ref, resistance=resistance):
                    report = check(*bench(ohms={ref: resistance}).links(), {})
                    self.assertEqual(report["result"], "FAIL")
                    self.assertEqual(report["rows"][-1]["vector"]["name"], f"analog-{channel}-away")
                    self.assertTrue(report["errors"][0].startswith(connector))

    def test_previous_encoder_pullups_fail_under_fixture_load(self):
        for pin, channel in enumerate("AB"):
            lab = bench(encoder_pull={pin: 4700})
            result = check(*lab.links(), {})
            self.assertEqual(result["result"], "FAIL")
            self.assertEqual(result["rows"][-1]["vector"]["name"], "all-low")
            self.assertIn(channel + " expected 0", result["errors"])

    def test_probe_filter_faults_pass_dc_but_fail_step(self):
        for fault in ({"c10_nf": 0.01}, {"c10_nf": 1000}, {"r31": 0}, {"r31": 10000}):
            with self.subTest(fault=fault):
                lab = bench(**fault)
                report = check(*lab.links(), {})
                self.assertEqual(report["result"], "FAIL")
                self.assertEqual(report["rows"][-1]["vector"]["name"], "probe-release")
                self.assertIn("R31/C10", " ".join(report["errors"]))
                self.assertFalse(lab.powered())

    def test_wrong_capacitance_can_pass_function_but_fail_inspection(self):
        # Realistic counterexample to treating 100% of an injection list
        # as 100% coverage. The functional window allows an 82 nF C10.
        lab = bench(c10_nf=82)
        lab.logic.outputs = lambda inputs, drive, _: expected_mask(Vector("", inputs, drive))
        result = lab.accept({})
        self.assertEqual(result["result"], "PASS")
        expected = list(checklist([dict(Reference="C10", DNP="", Value="100n")]))
        row = dict(expected[0], Serial="A", Observed="100n", Measured="82", Visual="OK")
        self.assertEqual(validate(expected, [row], "A"), ([], ["C10: require 90..110 nF, got 82"]))

    def test_probe_timing_requires_both_crossings_and_regular_sampling(self):
        step = Vector("probe-release", contact=service.RELEASE_PROBE)
        capture = [0, 0, 13000]
        with self.assertRaisesRegex(ValueError, "sampling"):
            diagnose(step, [65, 250, 875, 120, 926], capture)
        for sample in (
            [65, 0, 650, 25, 926],
            [65, 250, 0, 25, 926],
            [926, 250, 875, 25, 926],
            [65, 250, 875, 25, 65],
        ):
            self.assertTrue(diagnose(step, sample, capture))
        self.assertEqual(diagnose(step, [65, 250, 875, 25, 926], capture), [])

    def test_truth_table_unique_and_both_directions(self):
        rows = [v for v in vectors() if v.name.startswith("gate-")]
        self.assertEqual(len(set((v.inputs, v.drive) for v in rows)), 512)
        self.assertFalse(any(expected_mask(v) & 3 == 3 for v in rows))
        self.assertEqual(sum(expected_mask(v) & 1 for v in rows), 8)
        self.assertEqual(sum(bool(expected_mask(v) & 2) for v in rows), 4)

    def test_fixture_absent_no_drive(self):
        lab = bench(absent=True)
        with self.assertRaisesRegex(ValueError, "absent"):
            lab.dut.execute("pulse", 15)
        self.assertFalse(any(lab.level["dut", n] for n in (14, 16, 17, 18, 19)))

    def test_loss_during_pulse_immediately_disarms_and_latches(self):
        lab = bench()
        lab.jig.execute("supply", 1)
        lab.jig.execute("set", [4095, 0, 0])

        def interrupt(delay):
            if delay == 12:
                self.assertTrue(lab.level["dut", 19])
                lab.irq["dut", 13](None)
                self.assertFalse(any(lab.level["dut", n] for n in (14, 16, 17, 18, 19)))

        lab.sleep_ms = interrupt
        with self.assertRaisesRegex(ValueError, "removed"):
            lab.dut.execute("pulse", 15)
        with self.assertRaisesRegex(ValueError, "absent"):
            lab.dut.execute("pulse", 15)

    def test_missing_strobe_cannot_pass_even_all_low(self):
        lab = bench(no_strobe=True)
        result = check(*lab.links(), {})
        self.assertEqual(result["result"], "INCOMPLETE")
        self.assertEqual(result["errors"], ["invalid sample strobe"])
        self.assertEqual({n: v for (s, n), v in lab.level.items() if s == "jig"}, {13: 0})

    def test_corrupt_usb_measurement_stops_before_next_vector(self):
        lab = bench()
        dut, jig = lab.links()
        read = jig.port.readline

        def corrupt(limit):
            frame = read(limit)
            if jig.seq == 4:
                return b"!" + frame[1:]
            return frame

        jig.port.readline = corrupt
        report = check(dut, jig, {})
        self.assertEqual(report["result"], "INCOMPLETE")
        self.assertIn("CRC", report["errors"])
        self.assertEqual(len(report["rows"]), 1)
        self.assertEqual({n: v for (s, n), v in lab.level.items() if s == "jig"}, {13: 0})
        self.assertFalse(lab.level["dut", 19])

    def test_duplicate_devices_rejected(self):
        dut, jig = bench().links()
        jig.port.protocol.uid = dut.port.protocol.uid
        result = check(dut, jig, {})
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["result"], "INCOMPLETE")

    def test_no_pulse_with_rail_fault(self):
        lab = bench(rails={26: 0})
        result = check(*lab.links(), {})
        self.assertEqual(result["result"], "FAIL")
        self.assertIn("IR", result["errors"][0])
        self.assertFalse(result["rows"])
        self.assertEqual({n: v for (s, n), v in lab.level.items() if s == "jig"}, {13: 0})

    def test_supply_readback_before_and_after_pulses(self):
        lab = bench()
        lab.logic.outputs = lambda inputs, drive, _: expected_mask(Vector("", inputs, drive))
        for _ in range(2):
            report = check(*lab.links(), {})
            self.assertEqual(report["result"], "PASS")
            self.assertEqual([row["j1_lost"] for row in report["power"]], [1, 0, 1])
            self.assertEqual(lab.powered(), 0)

    def test_bad_supply_switch_or_detector_stops_before_vectors(self):
        for name in ("switch", "j1_lost"):
            for level in (0, 1):
                with self.subTest(name=name, level=level):
                    lab = bench(**{name: level})
                    result = check(*lab.links(), {})
                    self.assertEqual(result["result"], "FAIL")
                    self.assertFalse(result["rows"])
                    self.assertEqual(lab.jig.supply(), 0)

    def test_supply_contact_sticks_after_turn_on(self):
        lab = bench()
        lab.logic.outputs = lambda inputs, drive, _: expected_mask(Vector("", inputs, drive))
        execute = lab.jig.execute

        def stick_after_switching(command, args):
            result = execute(command, args)
            if command == "supply" and args == 1:
                lab.fault["switch"] = 1
            return result

        lab.jig.execute = stick_after_switching
        report = check(*lab.links(), {})
        self.assertEqual(report["result"], "FAIL")
        self.assertEqual(len(report["rows"]), len(list(vectors())))
        self.assertGreater(report["power"][-1]["rails_mv"][0], 4600)
        self.assertIn("IR", report["errors"][0])

    def test_j1_glitch_during_pulse(self):
        lab = bench()
        lab.jig.execute("supply", 1)
        lab.jig.execute("set", [0, 0, 0])

        def interrupt(delay):
            if delay == 12:
                lab.jig.supply(0)
                lab.jig.supply(1)
                self.assertFalse(any(lab.level["dut", n] for n in (14, 16, 17, 18, 19)))

        lab.sleep_ms = interrupt
        with self.assertRaisesRegex(ValueError, "interrupted"):
            lab.dut.execute("pulse", 15)
        with self.assertRaisesRegex(ValueError, "lost"):
            lab.dut.execute("pulse", 15)

    def test_wrong_readback(self):
        self.assertEqual(diagnose(Vector("zero"), [0, 0, 0, 926], [0, 0, 12000]), [])
        for capture in ([0, 0, 100], [1, 0, 12000], [0, 16, 12000]):
            self.assertTrue(diagnose(Vector("zero"), [0, 0, 0, 926], capture))

    def test_invalid_command_no_pulse(self):
        lab = bench()
        for value in (-1, 16, False, 1.5, None):
            with self.assertRaises(ValueError):
                lab.dut.execute("pulse", value)
        self.assertFalse(lab.level["dut", 19])


class Protocol(unittest.TestCase):
    def test_wrong_crc_role_timeout_or_sequence(self):
        port = Mock()
        link = Link(port, service.DUT)
        header = [link.token, 0, service.DUT, "hello", "0" * 16]
        for response in (
            b"",
            b"broken*0000\n",
            wire.frame(json.dumps([link.token, 1, *header[2:]])),
            wire.frame(json.dumps([link.token, 0, service.JIG, *header[3:]])),
        ):
            port.readline.return_value = response
            with self.assertRaises((TimeoutError, ValueError)):
                link.call("hello")
            self.assertEqual(link.seq, 0)

    def test_real_usb_loop_rejects_replay_and_drops_outputs(self):
        class Finished(Exception):
            pass

        token = "abcde0123456789f"

        def send(seq, cmd, arg=None):
            return wire.frame(json.dumps([token, seq, service.DUT, cmd, arg])).decode()

        stdin = io.StringIO(send(0, "hello") + send(1, "pulse", 1) * 2 + send(2, "pulse", 1))
        stdout = io.StringIO()

        def poll(_):
            if stdin.tell() == len(stdin.getvalue()):
                raise Finished
            return True

        machine = SimpleNamespace(WDT=lambda **_: Mock(), unique_id=lambda: bytes(8))
        device = Mock(role=service.DUT)
        device.execute.return_value = [0, 0, 0, 926]
        clock = SimpleNamespace(ticks_ms=lambda: 0, ticks_diff=lambda a, b: a - b)
        polling = SimpleNamespace(
            poll=lambda: SimpleNamespace(poll=poll, register=lambda *_: None), POLLIN=1
        )
        with (
            patch.dict(sys.modules, wire=wire, select=polling),
            patch.object(service, "time", clock),
            patch.object(sys, "stdin", stdin),
            patch.object(sys, "stdout", stdout),
        ):
            with self.assertRaises(Finished):
                service.serve(device, machine)
        device.execute.assert_called_once_with("pulse", 1)
        self.assertEqual(device.method_calls[-1][0], "release")
        replies = [wire.decode(row) for row in stdout.getvalue().encode().splitlines()]
        self.assertEqual(replies[-2:], ["ERROR", "ERROR"])


class Inspection(unittest.TestCase):
    def test_precision_divider_uses_the_guard_tolerance(self):
        items = list(checklist([dict(Reference="R12", Value="1M1 0.1%", DNP="")]))
        self.assertEqual((items[0]["Min"], items[0]["Max"]), ("1.0989e+06", "1.1011e+06"))
        row = dict(items[0], Serial="G1", Observed="1M1 0.1%", Measured="1101200", Visual="OK")
        errors, defects = validate(items, [row], "G1")
        self.assertFalse(errors)
        self.assertIn("R12", defects[0])

    def setUp(self):
        parts = [
            ("R30", "3k9 1%", ""),
            ("C1", "1n", ""),
            ("C16", "10n", "DNP"),
            ("U2", "SN74HCS08D", ""),
        ]
        self.items = list(checklist(dict(Reference=r, Value=v, DNP=d) for r, v, d in parts))
        self.rows = [
            dict(item, Serial="C005", Observed=item["Expected"], Measured=value, Visual="OK")
            for item, value in zip(self.items, ["3900", "1", "", ""])
        ]

    def test_values_checked_against_reference(self):
        self.assertEqual(validate(self.items, self.rows, "C005"), ([], []))
        for index, change in [
            (0, dict(Measured="4000")),
            (0, dict(Max="5000")),
            (1, dict(Measured="nan")),
            (1, dict(Measured="")),
            (2, dict(Observed="10n")),
            (3, dict(Observed="SN74HCS00D")),
            (3, dict(Visual="")),
            (0, dict(Serial="C004")),
        ]:
            with self.subTest(change=change):
                rows = self.rows.copy()
                rows[index] = dict(rows[index], **change)
                self.assertTrue(any(validate(self.items, rows, "C005")))

    def test_missing_or_duplicate(self):
        for rows in (self.rows[:-1], self.rows + self.rows[:1], []):
            errors, _ = validate(self.items, rows, "C005")
            self.assertTrue(errors)
