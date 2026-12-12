import unittest

from host.survey import analyze, compare


def series(sign):
    for i in range(3300):
        yield dict(
            ms=i * 20,
            ticks=(sign * i) & 0xFFFFFF,
            index=int(i % 1000 < 10),
            probe_mv=68 if i % 1000 < 15 else 930,
            opened=0,
            closed=0,
            proof=0,
            bad=0,
        )


class Survey(unittest.TestCase):
    def test_both_directions_and_wrap(self):
        for sign in (-1, 1):
            result = analyze(series(sign))
            self.assertEqual(result["direction"], sign)
            self.assertEqual(result["complete_passes"], 3)
            self.assertEqual(result["estimated_ticks"], 1000)
            self.assertEqual(result["spread_deg"], 0)
            self.assertAlmostEqual(result["marker_width_deg"][0], 3.6)

    def test_invalid_logs(self):
        for field, value in [("ms", 1), ("bad", 1), ("ticks", 0), ("probe_mv", 850), ("proof", 1)]:
            rows = list(series(1))
            rows[1004][field] = value
            with self.assertRaises(ValueError):
                analyze(rows)
        with self.assertRaises(ValueError):
            analyze(list(series(1))[:2010])

    def test_scale_candidate(self):
        c = compare(series(1), series(-1), 0.3)
        self.assertEqual(c["candidate"], dict(ticks=1000, index_half_deg=1.8))
        with self.assertRaises(ValueError):
            compare(series(1), series(1), 0.3)
        shifted = list(series(-1))
        for row in shifted[1800:]:
            row["ticks"] -= 8
        with self.assertRaises(ValueError):
            compare(series(1), shifted, 0.3)

    def test_index_also_requires_resolved_edges(self):
        def coarse(sign):
            for s in series(sign):
                if s["ms"] % 80 == 0:
                    yield s

        with self.assertRaisesRegex(ValueError, "coarse"):
            compare(coarse(1), coarse(-1), 0.3)
        with self.assertRaisesRegex(ValueError, "separate A/B"):
            analyze(series(1), single="a")


def stock(sign, north=175, *, pitch=1440):
    # No INDEX, Hall, tags or camera. Start each run pointed at true north.
    for i in range(4 * pitch + 1):
        phase = sign * i * 360 / pitch
        separation = (phase - north + 180) % 360 - 180
        yield dict(
            ms=i * 20,
            ticks=(sign * i) & 0xFFFFFF,
            probe_mv=65 if abs(separation) <= 3 else 930,
            bad=0,
            proof=0,
            opened=0,
            closed=0,
        )


class StockDome(unittest.TestCase):
    def test_missing_index_needs_explicit_plate_mode(self):
        with self.assertRaisesRegex(ValueError, "--plates"):
            analyze(stock(1))

    def test_plates_alone(self):
        for north in (0, 0.25, 175, 359.75):
            result = compare(stock(1, north), stock(-1, north), 0.3, plates=True, from_north=True)
            self.assertEqual(result["candidate"], dict(ticks=1440))
            self.assertAlmostEqual(result["degrees_per_tick"], 0.25)
            self.assertAlmostEqual(result["reference_azimuth_deg"], north)
            self.assertAlmostEqual(result["reference_spread_deg"], 0)
            self.assertAlmostEqual(result["plate_width_deg"], 6.25)
            self.assertNotIn("index_half_deg", result["candidate"])

    def test_missing_north_reference_does_not_invent_bearing(self):
        result = compare(stock(1), stock(-1, 170), 0.3, plates=True)
        self.assertNotIn("reference_azimuth_deg", result)
        with self.assertRaisesRegex(ValueError, "centres"):
            compare(stock(1), stock(-1, 170), 0.3, plates=True, from_north=True)

    def test_bad_plate_data(self):
        for value in (0, 810, 880, 3300, 930):
            rows = list(stock(1))
            rows[700]["probe_mv"] = value
            with self.assertRaises(ValueError):
                compare(rows, stock(-1), 0.3, plates=True)
        for value in (65, 930):
            rows = list(stock(1))
            for row in rows:
                row["probe_mv"] = value
            with self.assertRaises(ValueError):
                analyze(rows, plates=True)

    def test_alias_and_lost_ticks(self):
        with self.assertRaisesRegex(ValueError, "coarse"):
            compare(stock(1, pitch=360), stock(-1, pitch=360), 0.3, plates=True)
        rows = list(stock(1))
        for row in rows[2100:2108]:
            row["ticks"] = 2099
        for row in rows[2108:]:
            row["ticks"] -= 8
        with self.assertRaisesRegex(ValueError, "unstable"):
            compare(rows, stock(-1), 0.3, plates=True)

    def test_errors_away_from_home_can_cancel(self):
        actual = list(stock(1))
        for i in range(50, 250):
            actual[i]["ticks"] -= min(i - 50, 250 - i, 16)
        self.assertEqual(100 - actual[100]["ticks"], 16)  # 4 degrees hidden
        self.assertEqual(analyze(actual, plates=True), analyze(stock(1), plates=True))
