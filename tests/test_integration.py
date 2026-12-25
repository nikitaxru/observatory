"""Synthetic station with the same telemetry format as the live MQTT subscriber."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from host.config import validate
from host.links import read_json
from host.weather import Weather
from sim.demo import SITE, Lab


class Integrated(unittest.TestCase):
    def test_site_rejects_unset(self):
        site = json.loads(Path("examples/site.example.json").read_text())
        with self.assertRaises(ValueError):
            validate(site)
        site["commissioned"] = True
        with self.assertRaises(ValueError):
            validate(site)
        site["lan"] = {"ip": "192.168.12.73", "board_id": "0123456789abcdef"}
        site.update(SITE, simulate=False)
        validate(site)
        for update in (
            dict(track_start=2),
            dict(clear_s=-1),
            dict(clear_s=None),
            dict(telescope="http://elsewhere"),
        ):
            with self.subTest(update=update), self.assertRaises((TypeError, ValueError)):
                validate(dict(site, **update))

    def test_json_saved_by_a_windows_editor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text('[{"name": "M1"}]', encoding="utf-8-sig")
            self.assertEqual(read_json(path), [{"name": "M1"}])
            path.write_text('{"lat": 1, "lat": 2}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                read_json(path)

    @patch("host.weather.mqtt.Client")
    def test_weather_probe_refuses_invalid_profiles_before_connecting(self, client):
        site = json.loads(Path("examples/site.example.json").read_text())
        for options in (
            dict(tls=False),
            dict(tls="false"),
            dict(topic="weather/+"),
            dict(topic="#"),
            dict(topic=""),
            dict(topic=None),
            dict(port=True),
            dict(port=65536),
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Weather(dict(SITE, mqtt=dict(site["mqtt"], **options))).start()
        client.assert_not_called()

    def test_rain_then_clear_between_beats(self):
        lab = Lab()
        old = lab.wait

        def next_sample():
            old()
            if s.exposing:
                for rain in (0.2, 0):
                    lab.values["rainrate"] = rain
                    lab.dome.run(20)
                    lab.publish()

        lab.wait = next_sample
        with tempfile.TemporaryDirectory() as tmp:
            s = lab.session(tmp)
            with self.assertRaisesRegex(RuntimeError, "weather"):
                s.observe(json.loads(Path("examples/plan.json").read_text()))
            self.assertTrue(lab.secured())
            self.assertTrue(lab.values["atpark"])
            self.assertFalse(s.written)
            self.assertIn("abortexposure", lab.commands)

    def test_slow_readout_keeps_lease(self):
        lab = Lab()
        wait = lab.wait
        get = lab.get
        release = threading.Event()
        started = threading.Event()
        elapsed = [0]

        def delayed(name, **params):
            if name == "imagearray":
                started.set()
                if not release.wait(5):
                    raise TimeoutError("blocked heartbeat")
            return get(name, **params)

        def wait_long():
            wait()
            if started.is_set() and not release.is_set():
                elapsed[0] += 0.18
                if elapsed[0] > 4:
                    release.set()

        lab.get = delayed
        lab.wait = wait_long
        with tempfile.TemporaryDirectory() as tmp:
            s = lab.session(tmp)
            frames = s.observe([dict(name="M1", ra=5.57556, dec=22.01, frames=1, seconds=1)])
            self.assertGreater(elapsed[0], 4)
            self.assertEqual(len(frames), 1)
            self.assertTrue(lab.secured())

    def test_interrupted_fits_write_is_not_published(self):
        lab = Lab()

        def disk_full(path, *args, **kwargs):
            path.write_bytes(b"partial FITS header")
            raise OSError("disk full")

        with tempfile.TemporaryDirectory() as tmp, patch("host.imaging.fits.writeto", disk_full):
            session = lab.session(tmp)
            with self.assertRaisesRegex(OSError, "disk full"):
                session.observe(json.loads(Path("examples/plan.json").read_text()))
            self.assertEqual(lab.commands.count("startexposure"), 1)
            self.assertTrue(session.shutdown_ok)
            self.assertTrue(session.status["shutter_confirmed"])
            self.assertEqual(session.status["shutter"], "closed")
            self.assertTrue(lab.values["atpark"])
            self.assertEqual(session.written, [])
            self.assertFalse(list(Path(tmp).glob("*.fits")))
            self.assertFalse(list(Path(tmp).glob("*.part")))
