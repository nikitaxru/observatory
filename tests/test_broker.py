"""Isolated Mosquitto, Alpaca and Pico. No access to the site's broker or equipment."""

import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.publish as publish
from astropy.io import fits

from host import program
from host.links import secured
from host.weather import Weather
from sim.audiostar import PROFILE, AudioStarLab
from sim.demo import SITE, Lab
from sim.network_demo import Observatory, loopback


def until(fn):
    end = time.monotonic() + 4
    while not fn():
        if time.monotonic() > end:
            raise TimeoutError("mqtt")
        time.sleep(0.025)


class Broker(unittest.TestCase):
    def setUp(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        conf = self.root / "test.conf"
        conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n")
        self.proc = subprocess.Popen(["mosquitto", "-c", str(conf)], stderr=subprocess.PIPE)
        self.addCleanup(self.proc.stderr.close)
        self.addCleanup(self.proc.wait, 3)
        self.addCleanup(self.proc.terminate)
        self.mqtt = dict(host="127.0.0.1", port=port, tls=False, topic="lab/weather")

        def listening():
            with socket.socket() as s:
                return s.connect_ex(("127.0.0.1", port)) == 0

        until(listening)

    def send(self, rain, retain=False):
        self.assertIsNone(self.proc.poll())
        obj = dict(
            utc=self.weather.utc().isoformat(),
            rain_mm_h=rain,
            gust_m_s=3,
            humidity_pct=55,
            cloud_pct=10,
        )
        publish.single(
            self.mqtt["topic"],
            json.dumps(obj),
            qos=1,
            hostname=self.mqtt["host"],
            port=self.mqtt["port"],
            retain=retain,
        )

    def connect(self, monotonic=time.monotonic, utc=lambda: datetime.now(timezone.utc)):
        self.weather = Weather(dict(SITE, mqtt=self.mqtt), monotonic, utc)
        self.send(0, True)
        self.weather.start()
        self.addCleanup(self.weather.stop)
        until(lambda: self.weather.reason == "retained")
        self.assertFalse(self.weather.ok())
        self.send(0)
        until(self.weather.ok)
        return self.weather

    def test_local_mqtt(self):
        w = self.connect()
        self.send(0.5)
        until(lambda: not w.ok())
        self.send(0)
        until(w.ok)
        self.proc.terminate()
        until(lambda: not w.ok())

    def test_rain_between_polls_ends_only_the_active_audiostar_window(self):
        lab = AudioStarLab()
        lab.weather = self.connect(lab.seconds, lab.utc)
        plan = json.loads(Path("examples/program.example.json").read_text())
        wet = []

        def advance():
            # Only this Mosquitto broker supplies telemetry, including after
            # fast-forwarding through daytime with the mount at rest.
            Lab.wait(lab)
            if lab.requests["startexposure"] == 2 and not wet:
                self.assertEqual(lab.plant.c.shutter, "open")
                self.assertFalse(lab.plant.c.home)
                wet.append(lab.utc())
                self.send(0.3)
                until(lambda: lab.weather.reason == "weather outside limits")
                lab.plant.advance(20, None)
                self.send(0)
                until(lab.weather.ok)
            elif (lab.utc() - lab.weather.last).total_seconds() > 12:
                stamp = lab.utc()
                self.send(0)
                until(lambda: lab.weather.last == stamp)

        lab.wait = advance
        with loopback(lab, self.root, {"audiostar": PROFILE}) as factory:
            records = program.run(plan, self.root, factory, lab.sleep_closed)
            self.assertEqual([r["state"] for r in records], ["conditions_lost", "complete"])
            self.assertIn("rain_mm_h", records[0]["reason"])
            self.assertTrue(all(r["shutdown_ok"] for r in records))
            self.assertEqual(program.run(plan, self.root, factory, lab.sleep_closed), [])
        self.assertEqual(lab.requests["abortexposure"], 1)
        self.assertEqual(lab.requests["startexposure"], 3)
        self.assertEqual(lab.track_commands, [False, True, False, True, False])
        self.assertTrue(secured(lab.plant.c.snapshot()))
        self.assertFalse(list(self.root.glob("*.part")))
        self.assertEqual(len(list(self.root.glob("*.fits"))), 2)
        for record, target in zip(records, ("M1", "M45"), strict=True):
            self.assertEqual(len(record["files"]), 1)
            with fits.open(self.root / record["files"][0], checksum=True) as hdus:
                self.assertEqual(hdus[0].header["OBJECT"], target)
                self.assertEqual(hdus[0].verify_checksum(), 1)

    def test_disconnect_during_stalled_image_transfer(self):
        lab = Observatory()
        lab.weather = self.connect(lab.seconds, lab.utc)
        loading = threading.Event()
        abandoned = threading.Event()
        lab.stall["imagearray"] = (loading, abandoned)
        outage = []

        def advance():
            # Only the broker supplies weather in this test. Advance the physical model.
            Lab.wait(lab)
            if loading.is_set() and not outage:
                self.assertEqual(lab.plant.c.shutter, "open")
                self.assertFalse(lab.plant.c.home)
                self.assertTrue(lab.weather.ok())
                outage.append(lab.seconds())
                self.proc.terminate()
                until(lambda: lab.weather.reason == "disconnected")

        lab.wait = advance
        with loopback(lab, self.root) as factory:
            session = factory()
            with self.assertRaisesRegex(RuntimeError, "weather"):
                session.observe([dict(name="M1", ra=5.57556, dec=22.01, frames=2, seconds=1)])
            self.assertTrue(outage)
            self.assertTrue(session.shutdown_ok)
            self.assertTrue(secured(lab.plant.c.snapshot()))
            self.assertTrue(lab.get("atpark"))
            self.assertFalse(lab.get("slewing"))
            self.assertEqual(lab.commands.count("park"), 1)
            self.assertEqual(lab.commands.count("startexposure"), 1)
            self.assertEqual(lab.requests["imagearray"], 1)
            self.assertTrue(abandoned.wait(3), "camera request still open after shutdown")
            self.assertFalse(session.written)
            self.assertFalse(list(self.root.glob("*.fits")))
            self.assertFalse(list(self.root.glob("*.part")))
