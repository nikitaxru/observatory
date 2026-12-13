"""Identity of the table and cabinet insert. No installed drives are commanded."""

import unittest
from itertools import combinations
from unittest.mock import patch

from hardware.retrofit.bench import placement
from hardware.retrofit.carrier import (
    CARDS,
    CONTROL,
    GPIO,
    PITCH,
    SUPPORTS,
    H,
    W,
    check_clearance,
    check_pins,
)


def maps():
    return {
        name: {
            "rows": height,
            "pins": list(ports) + [hole for holes in parts.values() for hole in holes],
        }
        for name, (height, parts, ports) in placement().items()
    }


class CarrierTest(unittest.TestCase):
    def test_common_grid_and_removal(self):
        check_clearance(maps())
        origin = CARDS[0].posts[0]
        for card in CARDS:
            x, y, w, h = card.outline
            self.assertTrue(0 <= x < x + w <= W and 0 <= y < y + h <= H)
            for u, v in card.posts + card.header:
                self.assertTrue(x + 1.26 <= u <= x + w - 1.26 and y + 1.26 <= v <= y + h - 1.26)
                for d in (u - origin[0], v - origin[1]):
                    self.assertAlmostEqual(d / PITCH, round(d / PITCH))
            for a, b in SUPPORTS:
                self.assertFalse(x - 5 < a < x + w + 5 and y - 5 < b < y + h + 5)
        for left, right in combinations(CARDS, 2):
            x, y, w, h = left.outline
            a, b, c, d = right.outline
            self.assertTrue(x + w <= a or a + c <= x or y + h <= b or b + d <= y)

    def test_post_and_header_keepouts(self):
        for hole in ("B2", "Z10"):
            boards = maps()
            boards["L"]["pins"].append(hole)
            with self.assertRaises(ValueError):
                check_clearance(boards)

    def test_ctrl_not_a_fixture(self):
        nets = "V33 GND ENC_A ENC_B INDEX KEY SAFE PROOF DRY MAINS AZ_I SH_I PROBE AZ_OK SH_OK PWM DIR SELECT ARM WDI LAN_IF USB_IF UART_TX UART_RX".split()
        check_pins(nets)
        self.assertIn("RESET_NO", CONTROL)
        for key in ("PWM", "ARM", "SELECT", "DIR", "WDI"):
            self.assertEqual(CONTROL.count(key), 1)
        for bad in (35, 48, GPIO["PWM"]):
            with patch.dict(GPIO, WDI=bad), self.assertRaises(ValueError):
                check_pins(nets)
        for card in CARDS[1:]:
            self.assertEqual(len(card.power), 4)
            self.assertNotIn("GND", card.signals)
            self.assertNotIn(card.power[0], card.signals)
