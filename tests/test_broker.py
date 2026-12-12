"""Use a disposable, localhost-only Mosquitto. No publication to the site's broker."""

import json
import socket
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.publish as publish

from host.weather import Weather
from sim.demo import SITE


def until(fn):
    end = time.monotonic() + 4
    while not fn():
        if time.monotonic() > end:
            raise TimeoutError("mqtt")
        time.sleep(0.025)


class Broker(unittest.TestCase):
    def test_local_mqtt(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            conf = Path(folder) / "test.conf"
            conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n")
            proc = subprocess.Popen(
                ["mosquitto", "-c", str(conf)],
                stderr=subprocess.PIPE,
            )
            self.addCleanup(proc.stderr.close)
            self.addCleanup(proc.wait, 3)
            self.addCleanup(proc.terminate)

            def listening():
                with socket.socket() as s:
                    return s.connect_ex(("127.0.0.1", port)) == 0

            until(listening)
            topic = "lab/weather"

            def send(rain, retain=False):
                self.assertIsNone(proc.poll())
                obj = dict(
                    utc=datetime.now(timezone.utc).isoformat(),
                    rain_mm_h=rain,
                    gust_m_s=3,
                    humidity_pct=55,
                    cloud_pct=10,
                )
                publish.single(
                    topic, json.dumps(obj), qos=1, hostname="127.0.0.1", port=port, retain=retain
                )

            send(0, True)
            w = Weather(dict(SITE, mqtt=dict(host="127.0.0.1", port=port, tls=False, topic=topic)))
            w.start()
            self.addCleanup(w.stop)
            until(lambda: w.reason == "retained")
            self.assertFalse(w.ok())
            send(0)
            until(w.ok)
            send(0.5)
            until(lambda: not w.ok())
            send(0)
            until(w.ok)
            proc.terminate()
            until(lambda: not w.ok())
