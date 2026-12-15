"""Synthetic station with the same telemetry format as the live MQTT subscriber."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from host.config import validate
from host.weather import Weather
from sim.core import Core
from sim.demo import SITE, Lab
from sim.simulator import SIM


class Integrated(unittest.TestCase):
    def test_site_rejects_unset(self):
        site = json.loads(Path("examples/site.example.json").read_text())
        with self.assertRaises(ValueError):
            validate(site)
        site["commissioned"] = True
        with self.assertRaises(ValueError):
            validate(site)
        site["lan"] = {"ip": "192.168.12.73", "board_id": "0123456789abcdef"}
        validate(dict(site, **dict(SITE, simulate=False)))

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

    def test_calibration_bounds(self):
        for name, v in [
            ("tol", 0.0001),
            ("stall_ms", 60000),
            ("brake_ms", 0),
            ("dry_ms", 0),
            ("ticks", 0),
        ]:
            with self.assertRaises(ValueError):
                Core(dict(SIM, **{name: v}))

    def test_rain_then_clear_between_beats(self):
        lab = Lab()
        w = Weather(SITE, lab.seconds, lab.utc)

        def send(rain=0):
            w.receive(
                json.dumps(
                    dict(
                        utc=lab.utc().isoformat(),
                        rain_mm_h=rain,
                        humidity_pct=65,
                        gust_m_s=2,
                        cloud_pct=10,
                    )
                )
            )

        with tempfile.TemporaryDirectory() as tmp:
            s = lab.session(tmp)
            s.safety = None
            s.weather = w
            old = lab.wait

            def next_sample():
                old()
                if s.exposing:
                    send(0.2)
                    lab.plant.advance(20, None)
                send()

            lab.wait = next_sample
            with self.assertRaisesRegex(RuntimeError, "weather"):
                s.observe(json.loads(Path("examples/plan.json").read_text()))
            self.assertTrue(lab.plant.c.home)
            self.assertEqual(lab.plant.c.shutter, "closed")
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
            self.assertEqual(lab.plant.c.shutter, "closed")
            self.assertFalse(lab.plant.c.error)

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
