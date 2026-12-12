import csv
import io
import unittest
from itertools import combinations

from factory.copper import FIELDS, plan, validate


class Copper(unittest.TestCase):
    def setUp(self):
        self.nodes = {
            ("U1", 1): "A",
            ("R1", 1): "A",
            ("J2", 1): "A",
            ("R1", 2): "B",
            ("J2", 2): "B",
            ("U1", 2): "NC",
        }
        self.pairs = plan(self.nodes)
        self.labels = {f"{r}.{p}": n for (r, p), n in self.nodes.items()}
        self.rows = [
            [*pads, a, b, "C1", 1 if a == b else 1e6] for pads, (a, b) in self.pairs.items()
        ]

    def inspect(self, rows):
        data = io.StringIO()
        csv.writer(data).writerows([FIELDS, *rows])
        data.seek(0)
        return validate(self.pairs, data, "C1", 1, 1e6)

    def test_boundaries_and_every_single_pad_break_or_inter_net_bridge(self):
        self.assertEqual(len(self.pairs), 6)
        self.assertEqual(self.inspect(self.rows[::-1])["result"], "PASS")
        for pad, net in self.labels.items():
            if net == "NC":
                continue
            labels = dict(self.labels, **{pad: "isolated"})
            self.verify_fault(labels, "open")
        for a, b in combinations(("A", "B", "NC"), 2):
            labels = {pad: a if name == b else name for pad, name in self.labels.items()}
            self.verify_fault(labels, "isolation")

    def verify_fault(self, labels, expected):
        rows = [
            [a, b, x, y, s, 0 if labels[a] == labels[b] else 1e8] for a, b, x, y, s, _ in self.rows
        ]
        result = self.inspect(rows)
        self.assertEqual(result["result"], "FAIL")
        self.assertIn(expected, result["defects"][0])

    def test_invalid_data_never_pass(self):
        for raw in ["", "inf", "nan", -1, "OL"]:
            self.assertEqual(
                self.inspect([self.rows[0][:-1] + [raw], *self.rows[1:]])["result"], "INCOMPLETE"
            )
        for index in range(5):
            bad = self.rows[0].copy()
            bad[index] = "wrong"
            self.assertEqual(self.inspect([bad, *self.rows[1:]])["result"], "INCOMPLETE")
        for rows in (self.rows[1:], self.rows + self.rows, []):
            self.assertEqual(self.inspect(rows)["result"], "INCOMPLETE")
        for lo, hi in [(1, 1), (0, 1), (1, float("inf")), (float("nan"), 2)]:
            with self.assertRaises(ValueError):
                validate(self.pairs, [], "C1", lo, hi)

    def test_single_lead_can_use_an_empty_pad_on_its_net(self):
        pairs = plan(self.nodes, omitted={"R1"})
        self.assertEqual(pairs, {("J2.1", "U1.1"): ("A", "A"), ("J2.2", "pad:R1.2"): ("B", "B")})
        header = "LeadA,LeadB,NetA,NetB,Serial,Ohm\n"
        for raw, expected in (("0.1", "PASS"), ("8", "FAIL"), ("", "INCOMPLETE")):
            rows = io.StringIO(header + f"J2.1,U1.1,A,A,C1,0.1\nJ2.2,pad:R1.2,B,B,C1,{raw}\n")
            self.assertEqual(validate(pairs, rows, "C1", 1, None)["result"], expected)
        with self.assertRaises(ValueError):
            validate(pairs, io.StringIO(header), "C1", 1, 1e6)
        with self.assertRaises(ValueError):
            validate(pairs, io.StringIO(",".join(FIELDS)), "C1", 1, None)
        with self.assertRaises(ValueError):
            validate(self.pairs, io.StringIO(",".join(FIELDS)), "C1", 1, None)
