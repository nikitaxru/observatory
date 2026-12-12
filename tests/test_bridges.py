"""Small hand-checked IPC-D-356A fixtures, independent of the local build."""

import io
import unittest

from factory.bridges import neighbors, short_plan
from factory.copper import FIELDS, validate

LAYOUT = b"""P  UNITS CUST 0
P  NNAMEM0000 /Inputs/A
317M0000            U1    -1    D0394PA00X+038022Y-022254X0669Y0669R000 S0
317/NC              U1    -2    D0394PA00X+038022Y-023254X0669Y0000R000 S0
317/NC              U1    -3    D0394PA00X+038022Y-024254X0669Y0000R000 S0
317/NC              VIA        MD0138PA00X+049322Y-032754X0295Y0000R000 S3
327/C               U2    -1          A01X+052622Y-035654X0768Y0236R000 S2
327/D               U2    -2          A01X+052622Y-036154X0768Y0236R000 S2
999
"""
NODES = {("U1", 1): "A", ("U1", 2): "NC", ("U1", 3): "NC", ("U2", 1): "C", ("U2", 2): "D"}
HEADER = "NeighborA,NeighborB,NetA,NetB,Serial,Ohm\n"


class Bridges(unittest.TestCase):
    def test_matching_layout_and_schematic_still_need_all_supplies(self):
        with self.assertRaisesRegex(ValueError, "expected VSYS"):
            short_plan(NODES, LAYOUT)

    def test_close_distinct_nets_only(self):
        pairs = neighbors(NODES, LAYOUT)
        self.assertEqual(pairs, {("U1.1", "U1.2"): ("A", "NC"), ("U2.1", "U2.2"): ("C", "D")})

    def test_geometry_must_match_schematic_and_format(self):
        for invalid in (
            LAYOUT.replace(b"999", b""),
            LAYOUT.replace(b"CUST 0", b"CUST 1"),
            LAYOUT.replace(b"R000", b"R090"),
            LAYOUT.replace(b"/Inputs/A", b"/Inputs/B"),
            LAYOUT.replace(b"U1    -3", b"U1    -2"),
            LAYOUT.replace(b"327", b""),
        ):
            with self.assertRaises(ValueError):
                neighbors(NODES, invalid)

    def test_measurements_and_ranges(self):
        pairs = neighbors(NODES, LAYOUT)
        for reading, expected in (
            ("0.2", "FAIL"),
            ("1", "PASS"),
            (">1", "PASS"),
            (">0.5", "INCOMPLETE"),
            ("OL", "INCOMPLETE"),
            (">inf", "INCOMPLETE"),
            ("NaN", "INCOMPLETE"),
            ("", "INCOMPLETE"),
        ):
            rows = io.StringIO(HEADER + f"U1.1,U1.2,A,NC,C1,{reading}\nU2.1,U2.2,C,D,C1,2\n")
            result = validate(pairs, rows, "C1", None, 1, bridges=True)
            self.assertEqual(result["result"], expected, reading)
            if expected == "FAIL":
                self.assertIn("U1.1 to U1.2", result["defects"][0])
        for value in (None, 0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                validate(pairs, [], "C1", None, value, bridges=True)
        with self.assertRaises(ValueError):
            validate(pairs, io.StringIO(",".join(FIELDS)), "C1", None, 1, bridges=True)
        with self.assertRaises(ValueError):
            validate(pairs, io.StringIO(HEADER), "C1", 1, 2)
