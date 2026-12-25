"""Single-source weather packets. Broker arrival alone is not evidence of freshness."""

import argparse
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import paho.mqtt.client as mqtt

from .config import validate_weather
from .links import number, read_json, unique_fields

CLOCK_AHEAD_S = 2  # allowed lead of the station clock over this PC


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
        # Nobody knows what came before the start, so clear_s is counted then too.
        self.exceeded = ("clear_s",)
        self.blocked = True
        self.good_since = None
        self.reset("no live data")

    def reset(self, reason):
        with self.lock:
            self._invalidate(reason)

    def _invalidate(self, reason):
        self.latest = None
        self.interval = None
        self.good_since = None
        self.fault = self.reason = reason
        self.trip += 1
        self.fault_trip = self.trip

    def receive(self, payload, retained=False, *, after=None):
        if retained:
            self.reset("retained")
            return
        try:
            if len(payload) > 2048:
                raise ValueError("size")
            obj = json.loads(payload, object_pairs_hook=unique_fields)
            stamp = datetime.fromisoformat(obj["utc"])
            if after is not None and stamp <= after:
                self.reset("pre-subscription sample")
                return
            received = self.monotonic()
            age = (self.utc() - stamp).total_seconds()
            if not -CLOCK_AHEAD_S <= age <= self.cfg["age_max"]:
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
            self.interval = (stamp - self.last).total_seconds() if self.latest else None
            self.last = stamp
            self.latest = (obj, received, age)
            self.reason = ""
            if exceeded:
                self.reason = "weather outside limits"
                self.exceeded = tuple(exceeded)
                self.trip += 1
                self.blocked = True
                self.good_since = None
            elif self.good_since is None:
                self.good_since = received

    def _expire(self):
        if self.latest:
            _, received, age = self.latest
            limit = self.cfg["age_max"]
            # A delayed packet has already spent part of its lifetime in transit.
            if not (
                -CLOCK_AHEAD_S <= (self.utc() - self.last).total_seconds() <= limit
                and 0 <= self.monotonic() - received <= limit - age
            ):
                self._invalidate("expired")

    def _settling(self):
        """Good weather has not yet lasted clear_s since the start or the last exceeded limit."""
        if self.blocked and self.good_since is not None:
            self.blocked = self.monotonic() - self.good_since < self.cfg["clear_s"]
        return self.blocked

    def snapshot(self, since=None):
        """Return the current condition plus any trips since this observer's last poll."""
        with self.lock:
            self._expire()
            if self.latest is None or (since is not None and since < self.fault_trip):
                return Status(self.trip, fault=self.fault)
            if self._settling() or (since is not None and since < self.trip):
                return Status(self.trip, exceeded=self.exceeded)
            return Status(self.trip)

    def ok(self):
        status = self.snapshot()
        return not status.fault and not status.exceeded

    def report(self):
        """Two distinct valid samples on one uninterrupted subscription."""
        with self.lock:
            self._expire()
            if self.latest is None:
                return dict(telemetry_verified=False, reason=self.reason)
            return dict(
                telemetry_verified=self.interval is not None,
                utc=self.last.isoformat(),
                interval_s=self.interval,
                delay_s=self.latest[2],
                outside_limits=self.exceeded if self.reason else (),
            )

    def start(self):
        validate_weather(self.cfg)
        conf = self.cfg["mqtt"]
        # A v3 subscriber cannot see the publisher's retain bit on a live
        # delivery. The station itself may still use MQTT 3.1.1.
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        if conf.get("tls", True):
            c.tls_set(ca_certs=conf.get("ca"))
        if conf.get("user"):
            c.username_pw_set(conf["user"], os.environ["OBS_MQTT_PASSWORD"])

        # Paho serializes these callbacks on the client's network thread.
        pending = live_after = None

        def connected(client, userdata, flags, reason, properties):
            nonlocal pending, live_after
            pending = live_after = None
            if reason.is_failure:
                self.reset("connection rejected")
                return
            self.reset("warming up")
            options = mqtt.SubscribeOptions(qos=1, retainAsPublished=True)
            result, mid = client.subscribe(conf["topic"], options=options)
            if result == mqtt.MQTT_ERR_SUCCESS:
                pending = mid
            else:
                self.reset("subscribe failed")

        def subscribed(client, userdata, mid, reasons, properties):
            nonlocal pending, live_after
            if pending is not None and mid == pending and [r.value for r in reasons] == [1]:
                live_after = self.utc()
            else:
                live_after = None
                self.reset("subscription rejected")
            pending = None

        def disconnected(*_):
            nonlocal pending, live_after
            pending = live_after = None
            self.reset("disconnected")

        def message(client, userdata, m):
            if live_after is None or m.topic != conf["topic"]:
                self.reset("unconfirmed subscription")
            elif m.qos != 1:
                self.reset("unexpected QoS")
            else:
                self.receive(m.payload, m.retain, after=live_after)

        c.on_connect = connected
        c.on_connect_fail = lambda *_: self.reset("connection failed")
        c.on_subscribe = subscribed
        c.on_disconnect = disconnected
        c.on_message = message
        c.connect_async(conf["host"], conf["port"], keepalive=10, clean_start=True)
        c.loop_start()
        self.client = c

    def stop(self):
        if self.client:
            self.client.disconnect()
            self.client.loop_stop()
        self.reset("stopped")


def probe(site, timeout):
    station = Weather(site)
    station.start()
    try:
        end = time.monotonic() + timeout
        while True:
            report = station.report()
            if report["telemetry_verified"] or time.monotonic() >= end:
                return report
            time.sleep(0.05)
    finally:
        station.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check only the weather subscription")
    parser.add_argument("--site", type=Path, default=Path("site.json"))
    parser.add_argument("--timeout", type=int, default=90, help="seconds to wait for two samples")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    try:
        site = read_json(args.site)
        result = probe(site, args.timeout)
    except (KeyError, OSError, ValueError, TypeError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, allow_nan=False))
    raise SystemExit(0 if result["telemetry_verified"] else 1)
