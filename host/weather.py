"""Single-source weather packets. Broker arrival alone is not evidence of freshness."""

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import NamedTuple

import paho.mqtt.client as mqtt

from .links import number, unique_fields


class Status(NamedTuple):
    trip: int
    fault: str = ""
    exceeded: tuple[str, ...] = ()


class Weather:
    def __init__(self, cfg, monotonic=time.monotonic, utc=lambda: datetime.now(timezone.utc)):
        self.cfg = cfg
        self.monotonic = monotonic
        self.utc = utc
        self.lock = threading.Lock()
        self.client = None
        self.last = None
        self.trip = 0
        self.exceeded = ()
        self.reset("no live data")

    def reset(self, reason):
        with self.lock:
            self._invalidate(reason)

    def _invalidate(self, reason):
        self.latest = None
        self.fault = self.reason = reason
        self.trip += 1
        self.fault_trip = self.trip

    def receive(self, payload, retained=False):
        if retained:
            self.reset("retained")
            return
        try:
            if len(payload) > 2048:
                raise ValueError("size")
            obj = json.loads(payload, object_pairs_hook=unique_fields)
            stamp = datetime.fromisoformat(obj["utc"])
            received = self.monotonic()
            age = (self.utc() - stamp).total_seconds()
            if not 0 <= age <= self.cfg["age_max"]:
                raise ValueError("clock or age")
            checks = [
                ("rain_mm_h", 0),
                ("gust_m_s", self.cfg["wind_max"]),
                ("humidity_pct", self.cfg["humidity_max"]),
                ("cloud_pct", self.cfg["cloud_max"]),
            ]
            exceeded = []
            for key, limit in checks:
                value = number(obj[key])
                if value < 0 or (key.endswith("_pct") and value > 100):
                    raise ValueError("sensor range")
                if value > limit:
                    exceeded.append(key)
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            self.reset("invalid sample")
            return
        with self.lock:
            if self.last and stamp <= self.last:
                if self.latest and stamp == self.last and obj == self.latest[0]:
                    return  # QoS 1 duplicates cannot renew freshness
                self._invalidate("out of order")
                return
            # A new valid packet can race the observer's first poll after expiry.
            # Preserve this interruption even when no consumer saw the stale value.
            self._expire()
            self.last = stamp
            self.latest = (obj, received, age)
            self.reason = ""
            if exceeded:
                self.reason = "weather outside limits"
                self.exceeded = tuple(exceeded)
                self.trip += 1

    def _expire(self):
        if self.latest:
            _, received, age = self.latest
            limit = self.cfg["age_max"]
            # A delayed packet has already spent part of its lifetime in transit.
            if not (
                0 <= (self.utc() - self.last).total_seconds() <= limit
                and 0 <= self.monotonic() - received <= limit - age
            ):
                self._invalidate("expired")

    def snapshot(self, since=None):
        """Return the current condition plus any trips since this observer's last poll."""
        with self.lock:
            self._expire()
            if self.latest is None or (since is not None and since < self.fault_trip):
                return Status(self.trip, fault=self.fault)
            if self.reason or (since is not None and since < self.trip):
                return Status(self.trip, exceeded=self.exceeded)
            return Status(self.trip)

    def ok(self):
        status = self.snapshot()
        return not status.fault and not status.exceeded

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
