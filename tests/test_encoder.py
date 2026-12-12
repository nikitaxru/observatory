import csv
import unittest

from firmware.sensors import Quadrature
from firmware.survey import FORMAT, HEADER
from host.encoder import capture, diagnose
from host.survey import analyze, compare
from sim.simulator import Plant


def recording(phases, *, start=0, repeats=4):
    # One burst per USB row. The physical states, not the signed count,
    # are the test stimulus. Crossing the 24-bit boundary is intentional.
    q = Quadrature(0)
    q.count = q.edges_a = q.edges_b = start
    for seq in range(repeats + 1):
        if seq:
            for phase in phases:
                q.edge(phase)
        row = dict.fromkeys(HEADER.split(","), 0)
        row.update(
            format=FORMAT,
            seq=seq,
            ms=seq * 20,
            ticks=q.count,
            edges_a=q.edges_a,
            edges_b=q.edges_b,
            ab=q.prev,
            bad=int(q.error),
            probe_mv=65 if seq % 360 < 6 else 930,
        )
        yield row


CW = (1, 3, 2, 0)
CCW = (2, 3, 1, 0)


class EncoderSurvey(unittest.TestCase):
    def test_unpowered_wheel_invalidates_entire_recording(self):
        rows = list(recording(CW))
        rows[2]["j1_lost"] = 1
        with self.assertRaisesRegex(ValueError, "J1 power"):
            diagnose(rows)

    def test_one_signal_can_measure_plate_spacing_but_cannot_verify_direction(self):
        for channel, phase in (("a", 2), ("b", 1)):
            # Two edges per poll, identical A/B levels in every CSV row.
            # The two unsigned recordings are intentionally indistinguishable.
            rows = list(recording((phase, 0), start=0xFFFFFD, repeats=1200))
            self.assertEqual(diagnose(rows)["ticks"], 0)
            with self.assertRaisesRegex(ValueError, "direction"):
                compare(rows, rows, 1, plates=True)
            result = compare(rows, rows, 1, plates=True, single=channel)
            self.assertEqual(result["unsigned_edges_per_turn"], 720)
            self.assertEqual(result["plate_width_deg"], 6)
            self.assertEqual(result["direction_source"], "operator")
            self.assertIsNone(result["cw"]["direction"])
            self.assertNotIn("candidate", result)
            with self.assertRaisesRegex(ValueError, "coarse"):
                compare(rows, rows, 0.3, plates=True, single=channel)
            with self.assertRaisesRegex(ValueError, "activity"):
                analyze(rows, plates=True, single="a" if channel == "b" else "b")

    def test_one_signal_diagnostic_rejects_mixed_or_corrupt_records(self):
        for burst in (CW, CCW):
            with self.assertRaisesRegex(ValueError, "activity"):
                analyze(recording(burst), plates=True, single="a")
        rows = list(recording((2, 0), repeats=1200))
        rows[79]["seq"] += 1
        with self.assertRaisesRegex(ValueError, "USB row"):
            analyze(rows, plates=True, single="a")

    def test_wrap_signed_and_unsigned(self):
        for burst, expected in ((CW, "cw"), (CCW, "ccw")):
            samples = list(recording(burst, start=0xFFFFFD))
            report = diagnose(samples, expected)
            self.assertEqual(report["result"], "quadrature")
            self.assertEqual(report["direction"], expected)
            self.assertEqual(report["edges_a"], 8)
            self.assertEqual(report["edges_b"], 8)
        self.assertEqual(diagnose(recording(CCW), "cw")["result"], "unexpected_direction")

    def test_reject_ambiguous_wheel(self):
        for phases, reason in (
            ((), "no_activity"),
            ((2, 0), "only_a"),
            ((1, 0), "only_b"),
            ((3, 0), "invalid_transition"),
            (CW + CCW, "direction_changes"),
            (CW + (1, 0), "direction_changes"),
        ):
            with self.subTest(phases=phases):
                report = diagnose(recording(phases))
                self.assertEqual(report["result"], reason)
                self.assertIsNone(report["direction"])
        self.assertEqual(diagnose(recording(CW, repeats=1))["result"], "insufficient_travel")

    def test_hidden_reversal_invalidates_calibration_even_with_correct_net_count(self):
        result = compare(recording(CW, repeats=1200), recording(CCW, repeats=1200), 1, plates=True)
        self.assertEqual(result["candidate"], {"ticks": 1440})
        self.assertTrue(result["cw"]["has_edge_counters"])
        with self.assertRaisesRegex(ValueError, "between samples"):
            analyze(recording(CW + (1, 0), repeats=1200), plates=True)

    def test_gaps_corruption_and_mixed_logs(self):
        for key, value in (
            ("ab", 1),
            ("ticks", 6),
            ("edges_a", 0),
            ("edges_b", -1),
            ("seq", 3),
            ("ms", 130),
            ("format", "other"),
            ("safe", 2),
            ("key", None),
        ):
            with self.subTest(key=key):
                rows = list(recording(CW))
                rows[1][key] = value
                with self.assertRaises(ValueError):
                    diagnose(rows)
        rows = list(recording(CW))
        for key in ("seq", "format", "ab", "edges_a", "edges_b"):
            del rows[1][key]
        with self.assertRaisesRegex(ValueError, "format change"):
            analyze(rows, plates=True)
        with self.assertRaisesRegex(ValueError, "new recording"):
            diagnose(rows)

    def test_attach_mid_line_and_reject_other_firmware(self):
        class Reader:
            def __init__(self, data):
                self.data = iter(data)

            def read_until(self, size):
                return next(self.data, b"")[:size]

        feed = [b"part of previous packet\r\n"]
        for row in recording(CW):
            feed.append((",".join(map(str, row.values())) + "\r\n").encode())
        lines = capture(Reader(feed), 0.08)
        self.assertEqual(diagnose(csv.DictReader(lines))["ticks"], 16)
        for other in (b"", b"DDW2,12,400,2", b'{"permit":true}\r\n'):
            with self.assertRaises(ValueError):
                capture(Reader([feed[0], other]), 1)


class EncoderInterlock(unittest.TestCase):
    def test_pulse_restarts_self_test_stationary_period(self):
        p = Plant()
        p.advance(480)
        p.override["edges"] = 2
        self.assertEqual(p.tick()["self_test"], "pending")
        self.assertEqual(p.advance(480)["self_test"], "pending")
        self.assertEqual(p.tick()["self_test"], "passed")

    def test_hidden_reverse_steps_stop_motion(self):
        for command, jump, reason in (
            ("", 0, "uncommanded_motion"),
            ("OPEN", 0, "rotation_during_shutter"),
            ("AZ 25", 0, "wrong_direction"),
            ("AZ 25", 1, "wrong_direction"),
            ("AZ 25", -1, "wrong_direction"),
        ):
            with self.subTest(command=command, jump=jump):
                p = Plant()
                p.advance(2000)
                p.tick(command)
                p.override.update(edges=2 + abs(jump), ticks=jump & 0xFFFFFF)
                self.assertEqual(p.tick()["fault"], reason)
                self.assertFalse(p.c.duty or p.c.relay or p.c.permit)

    def test_impossible_count_or_parity_fault(self):
        for ticks, edges in ((1, 0), (0, 1), (1, 2)):
            p = Plant()
            p.advance(2000)
            p.override.update(ticks=ticks, edges=edges)
            self.assertEqual(p.tick()["fault"], "quadrature")
