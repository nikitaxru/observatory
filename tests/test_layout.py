import unittest

from hardware.cabinet import layout, wiring


class Enclosure(unittest.TestCase):
    def test_layout(self):
        items = layout.validate()
        self.assertEqual(len(items), 17)
        holes = list(layout.holes())
        self.assertEqual(len(holes), 18)
        self.assertEqual(sum(r[0].startswith("A") for r in holes), 8)
        self.assertEqual(sum(r[0].startswith("G") for r in holes), 4)

    def test_reject_wrong_drive_pin_order(self):
        rows = [
            dict(Reference=ref[3:], DNP="", **{"Pin order": pins})
            for ref, (pins, _) in wiring.HARNESS.items()
            if ref.startswith("A1.")
        ]
        wiring.check("A1", rows)
        next(r for r in rows if r["Reference"] == "J5")["Pin order"] = "GND DIR AZ_PWM AZ_OK AZ_CS"
        with self.assertRaisesRegex(ValueError, "connector revision mismatch"):
            wiring.check("A1", rows)
