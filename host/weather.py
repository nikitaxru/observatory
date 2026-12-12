"""Single-source weather packets. Broker arrival alone is not evidence of freshness."""

import json
import os
import threading
import time
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

from .links import number, unique_fields


class Weather:
    def __init__(self, cfg, monotonic=time.monotonic, utc=lambda: datetime.now(timezone.utc)):
        self.cfg = cfg
        self.monotonic = monotonic
        self.utc = utc
        self.lock = threading.Lock()
        self.client = None
        self.last = None
        self.reset("no live data")

    def reset(self, reason):
        with self.lock:
            self.latest = None
            self.reason = reason
            self.trip = getattr(self, "trip", 0) + 1

    def receive(self, payload, retained=False):
        if retained:
            self.reset("retained")
            return
        try:
            if len(payload) > 2048:
                raise ValueError("size")
            obj = json.loads(payload, object_pairs_hook=unique_fields)
            stamp = datetime.fromisoformat(obj["utc"])
            age = (self.utc() - stamp).total_seconds()
            if not 0 <= age <= self.cfg["age_max"]:
                raise ValueError("clock or age")
            checks = [
                ("rain_mm_h", 0),
                ("gust_m_s", self.cfg["wind_max"]),
                ("humidity_pct", self.cfg["humidity_max"]),
                ("cloud_pct", self.cfg["cloud_max"]),
            ]
            safe = all(0 <= number(obj[key]) <= limit for key, limit in checks)
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            self.reset("invalid sample")
            return
        with self.lock:
            if self.last and stamp <= self.last:
                if self.latest and stamp == self.last and obj == self.latest[2]:
                    return  # QoS 1 duplicates cannot renew freshness
                self.latest = None
                self.reason = "out of order"
                self.trip += 1
                return
            # A new valid packet can race the observer's first poll after expiry.
            # Preserve this interruption even when no consumer saw the stale value.
            if self.latest and not self.reason and not self._fresh():
                self.trip += 1
            self.last = stamp
            self.latest = (stamp, self.monotonic(), obj)
            self.reason = "" if safe else "weather outside limits"
            if not safe:
                self.trip += 1

    def _fresh(self):
        ts, received, _ = self.latest
        return (
            0 <= (self.utc() - ts).total_seconds() <= self.cfg["age_max"]
            and 0 <= self.monotonic() - received <= self.cfg["age_max"]
        )

    def snapshot(self):
        """Return the trip counter and validity from the same MQTT sample."""
        with self.lock:
            if self.latest and not self.reason and not self._fresh():
                self.trip += 1
                self.reason = "expired"
            return self.trip, self.latest is not None and not self.reason

    def ok(self):
        return self.snapshot()[1]

    def start(self):
        conf = self.cfg["mqtt"]
        if any(c in conf["topic"] for c in ("+", "#")) or not conf["topic"]:
            raise ValueError("configure a single telemetry topic")
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, clean_session=True)
        if conf.get("tls", True):
            c.tls_set(ca_certs=conf.get("ca"))
        if conf.get("user"):
            c.username_pw_set(conf["user"], os.environ["OBS_MQTT_PASSWORD"])

        def connected(client, userdata, flags, reason, properties):
            self.reset("warming up")
            if not reason.is_failure:
                client.subscribe(conf["topic"], qos=1)

        c.on_connect = connected
        c.on_disconnect = lambda *_: self.reset("disconnected")
        c.on_message = lambda client, userdata, m: self.receive(m.payload, m.retain)
        c.connect_async(conf["host"], conf["port"], keepalive=10)
        c.loop_start()
        self.client = c

    def stop(self):
        if self.client:
            self.client.disconnect()
            self.client.loop_stop()
        self.reset("stopped")
