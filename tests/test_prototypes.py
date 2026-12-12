"""Check the published hole coordinates, not a second schematic of the demonstrator."""

import re
import unittest
from pathlib import Path

from scripts.fabricate import drill_holes, edges


class PrototypeTests(unittest.TestCase):
    def test_breadboard(self):
        guide = Path("docs/breadboard.html").read_text()
        table = guide.split('<table id="wiring">')[1].split("</table>")[0]
        rows = re.findall("<tr><td>(.*?)</td></tr>", table)
        self.assertEqual(len(rows), 4)
        # Pico occupies C/H 1..20. Each half-row is one conductor.
        used = {f"{column}{n}" for column in "CH" for n in range(1, 21)}

        def strip(hole):
            self.assertRegex(hole, r"^[A-J][1-9][0-9]?$")
            self.assertLessEqual(int(hole[1:]), 63)
            self.assertNotIn(hole, used)
            used.add(hole)
            return hole[0] <= "E", int(hole[1:])

        supply, ground = re.findall(r"<b>(J\d+) → (J\d+)</b>", guide)
        self.assertEqual(strip(supply[0]), (False, 5))
        self.assertEqual(strip(ground[0]), (False, 3))
        v33, gnd = strip(supply[1]), strip(ground[1])
        isolated = [v33, gnd]
        for n, row in enumerate(rows):
            label, *links = row.split("</td><td>")
            self.assertEqual(label, ("INDEX", "OPEN", "CLOSED", "DRY")[n] + f" · GP{n + 2}")
            gp, series, pull, cap, ret, common, switch = [
                tuple(strip(p) for p in link.split("–")) for link in links
            ]
            pin, node = gp
            self.assertEqual(pin, (True, n + 4))
            self.assertEqual(series, (switch[1], node))
            self.assertEqual(switch[0], v33)
            self.assertEqual(pull, (node, common[0]))
            self.assertEqual(cap, (node, ret[0]))
            self.assertEqual(ret[1], common[0])
            self.assertEqual(common[1], gnd)
            isolated.extend((node, switch[1], common[0], ret[0]))
        self.assertTrue(all(row > 20 for _, row in isolated))
        self.assertEqual(len(set(isolated)), len(isolated))

    def test_plating_and_layer_mixups(self):
        drl = "; #@! TF.FileFunction,Plated,1,4,PTH\nMETRIC\nG90\nT1C0.35\nT1\nX70Y-60\nM30"
        self.assertEqual(drill_holes(drl, "PTH", 4), [(70, -60, 0.35)])
        for kind, layers in (("PTH", 2), ("NPTH", 4)):
            with self.assertRaisesRegex(ValueError, "wrong drill set"):
                drill_holes(drl, kind, layers)
        with self.assertRaisesRegex(ValueError, "drill format"):
            drill_holes(drl.replace("METRIC", "INCH"), "PTH", 4)

    def test_gerber_coordinates(self):
        data = "X60000000Y-55000000D02*\nX176840000Y-55000000D01*"
        self.assertEqual(edges(data), {frozenset(((60, 55), (176.84, 55)))})
