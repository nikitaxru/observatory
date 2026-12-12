import unittest
from contextlib import ExitStack
from unittest.mock import patch

from host import cabinet
from host.__main__ import controller


class Cabinet(unittest.TestCase):
    def setUp(self):
        self.a = dict(port="COM12", id="2E8A:0005", serial="Pico-1")
        self.b = dict(port="COM9", id="0403:6001", serial="USB-1")
        self.site = dict(
            usb="COM12",
            cabinet=dict(mode="ethernet", station=self.a, audiostar=self.b),
            telescope="http://127.0.0.1:11111/api/v1/telescope/0",
        )

    def test_both_owners_require_the_physical_pair(self):
        for mode in ["ethernet", "usb"]:
            self.site["cabinet"]["mode"] = mode
            self.assertTrue(cabinet.verify(self.site, [self.b, self.a])["usb_pair_verified"])
            for ports in [
                [],
                [self.a],
                [self.b],
                [dict(self.a, port="COM9"), dict(self.b, port="COM12")],
                [dict(self.a, serial="replacement"), self.b],
                [self.a, self.b, dict(self.b, port="COM20")],
                [self.a, dict(self.b, port="COM18")],
                [self.a, self.b, dict(self.a, serial=None)],
            ]:
                with self.subTest(mode=mode, ports=ports), self.assertRaises(ValueError):
                    cabinet.verify(self.site, ports)

    def test_no_open_on_wrong_host(self):
        with patch("host.cabinet.inventory", return_value=[]), patch("serial.Serial") as device:
            with self.assertRaises(ValueError), ExitStack() as stack:
                controller(stack, self.site)
            device.assert_not_called()

    def test_recheck_after_open_before_first_write(self):
        with (
            patch("host.cabinet.inventory", side_effect=[[self.a, self.b], [self.a]]),
            patch("serial.Serial") as device,
        ):
            with self.assertRaises(ValueError), ExitStack() as stack:
                controller(stack, self.site)
            device.return_value.__enter__.return_value.write.assert_not_called()
            device.return_value.__exit__.assert_called_once()

    def test_bad_profiles(self):
        cfg = self.site["cabinet"]
        for site in [
            dict(self.site, cabinet=None),
            dict(self.site, cabinet=dict(cfg, mode="auto")),
            dict(self.site, cabinet=dict(cfg, station=dict(self.a, serial=None))),
            dict(self.site, cabinet=dict(cfg, audiostar=dict(self.b, port="COM12"))),
            dict(self.site, usb="COM9"),
            dict(self.site, telescope="http://example.org"),
        ]:
            with self.assertRaises(ValueError):
                cabinet.validate_cabinet(site)
