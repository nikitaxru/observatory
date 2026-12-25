import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from astropy.io import fits

from firmware.f1.motion import SHUT
from host.api import Dome, server
from host.links import Alpaca
from host.sky import slit
from host.tracking import Tracker
from host.weather import Weather
from sim.demo import SITE, Lab


class Forecast(unittest.TestCase):
    def setUp(self):
        self.start = datetime.now(timezone.utc)
        self.now = self.start
        self.ts = 0
        self.w = Weather(SITE, lambda: self.ts, lambda: self.now)

    def publish(self, retained=False, **updates):
        obj = dict(
            utc=self.start.isoformat(), rain_mm_h=0, humidity_pct=60, cloud_pct=10, gust_m_s=3
        )
        self.w.receive(json.dumps(dict(obj, **updates)), retained)

    def test_duplicate_does_not_extend(self):
        self.publish()
        self.assertTrue(self.w.ok())
        self.publish()
        self.assertFalse(self.w.report()["telemetry_verified"])
        self.ts = 46
        self.publish()
        self.assertFalse(self.w.ok())

    def test_probe_restarts_after_telemetry_interruption(self):
        self.publish()
        for reason in ("retained", "disconnected", "unexpected QoS"):
            self.w.reset(reason)
            self.now += timedelta(seconds=1)
            self.publish(utc=self.now.isoformat())
            self.assertFalse(self.w.report()["telemetry_verified"])
        self.now += timedelta(seconds=1)
        self.publish(utc=self.now.isoformat())
        self.assertEqual(self.w.report()["interval_s"], 1)
        self.ts = 46
        self.assertFalse(self.w.report()["telemetry_verified"])

    @patch("host.weather.mqtt.Client")
    def test_message_requires_matching_suback_and_granted_qos(self, client):
        cfg = dict(host="127.0.0.1", port=1883, topic="test", tls=False)
        self.w.cfg = dict(SITE, mqtt=cfg)
        self.w.start()
        self.addCleanup(self.w.stop)
        c = client.return_value
        c.subscribe.return_value = (0, 10)
        for mid, grant in ((10, 0), (10, 128), (11, 1), (10, 1)):
            with self.subTest(mid=mid, grant=grant):
                c.on_connect(c, None, None, SimpleNamespace(is_failure=False), None)
                self.now += timedelta(seconds=1)
                data = dict(
                    utc=self.now.isoformat(), rain_mm_h=0, humidity_pct=60, cloud_pct=10, gust_m_s=3
                )
                msg = SimpleNamespace(topic="test", payload=json.dumps(data), qos=1, retain=False)
                c.on_message(c, None, msg)
                self.assertEqual(self.w.snapshot().fault, "unconfirmed subscription")
                c.on_subscribe(c, None, mid, [SimpleNamespace(value=grant)], None)
                self.now += timedelta(seconds=1)
                msg.payload = json.dumps(dict(data, utc=self.now.isoformat()))
                c.on_message(c, None, msg)
                self.assertEqual(self.w.ok(), mid == 10 and grant == 1)
                c.on_disconnect()
                c.on_message(c, None, msg)
                self.assertFalse(self.w.ok())

    def test_clock_step_cannot_restore_time_already_spent_in_transit(self):
        self.publish(utc=(self.start - timedelta(seconds=44)).isoformat())
        # Correct UTC backwards, leaving a plausible positive wall-clock age.
        self.now -= timedelta(seconds=20)
        self.ts = 1
        self.assertTrue(self.w.ok())
        self.ts = 1.01
        self.assertFalse(self.w.ok())
        self.assertEqual(self.w.snapshot().fault, "expired")

    def test_delayed_packet_expiry_survives_the_next_update(self):
        self.publish(utc=(self.start - timedelta(seconds=44)).isoformat())
        previous = self.w.snapshot().trip
        self.now -= timedelta(seconds=20)
        self.ts = 5
        self.publish(utc=self.now.isoformat())
        self.assertTrue(self.w.ok())
        self.assertEqual(self.w.snapshot(previous).fault, "expired")

    def test_rain_cannot_mask_missing_or_impossible_sensor_values(self):
        for bad in ({"humidity_pct": 101}, {"cloud_pct": -1}, {"gust_m_s": None}):
            with self.subTest(bad=bad):
                self.publish(rain_mm_h=4, **bad)
                self.assertEqual(self.w.snapshot().fault, "invalid sample")
        self.w.receive(json.dumps(dict(utc=self.start.isoformat(), rain_mm_h=1)))
        self.assertEqual(self.w.snapshot().fault, "invalid sample")

    def test_telemetry_fault_wins_over_weather_limit_and_subsequent_clear(self):
        self.publish()
        previous = self.w.snapshot().trip
        self.w.reset("disconnected")
        self.now += timedelta(seconds=1)
        self.publish(utc=self.now.isoformat(), rain_mm_h=1)
        self.now += timedelta(seconds=1)
        self.publish(utc=self.now.isoformat())
        self.assertTrue(self.w.ok())
        fault = self.w.snapshot(previous)
        self.assertEqual(fault.fault, "disconnected")
        self.assertFalse(fault.exceeded)
        self.assertFalse(self.w.snapshot(fault.trip).fault)

    def test_opening_needs_clear_s_without_a_break_after_the_start_or_a_limit(self):
        self.w.cfg = dict(SITE, clear_s=60)

        def sample(at, **updates):
            self.ts, self.now = at, self.start + timedelta(seconds=at)
            self.publish(utc=self.now.isoformat(), **updates)
            return self.w.snapshot()

        self.assertEqual(sample(0).exceeded, ("clear_s",))
        self.assertTrue(sample(30).exceeded)
        self.assertFalse(sample(60).exceeded)
        self.assertEqual(sample(70, rain_mm_h=1).exceeded, ("rain_mm_h",))
        self.assertEqual(sample(80).exceeded, ("rain_mm_h",))
        self.assertTrue(sample(120).exceeded)
        self.w.reset("disconnected")
        self.assertTrue(sample(145).exceeded)
        self.assertTrue(sample(180).exceeded)
        self.assertFalse(sample(205).exceeded)

    def test_station_clock_may_run_two_seconds_ahead(self):
        self.publish(utc=(self.start + timedelta(seconds=1.9)).isoformat())
        self.assertTrue(self.w.ok())

    def test_bad_readings(self):
        for vals in [
            dict(retained=True),
            dict(gust_m_s=9),
            dict(cloud_pct=55),
            dict(rain_mm_h=0.1),
            dict(humidity_pct=90),
            dict(gust_m_s=-1),
            dict(cloud_pct=float("nan")),
            dict(rain_mm_h=False),
            dict(utc="invalid"),
            dict(utc=(self.start + timedelta(seconds=3)).isoformat()),
        ]:
            self.setUp()
            self.publish(**vals)
            self.assertFalse(self.w.ok(), vals)

    def test_out_of_order(self):
        self.publish()
        self.publish(utc=(self.start - timedelta(seconds=1)).isoformat())
        self.assertFalse(self.w.ok())

    def test_malformed(self):
        self.publish()
        self.w.receive(b"{}")
        self.assertFalse(self.w.ok())

    def test_conflicting_rain_readings_rejected(self):
        packet = (
            '{"rain_mm_h":2,"rain_mm_h":0,"gust_m_s":2,'
            '"humidity_pct":50,"cloud_pct":10,"utc":"' + self.start.isoformat() + '"}'
        )
        self.w.receive(packet)
        self.assertFalse(self.w.ok())

    def test_gap_latched_when_live_sample_arrives_before_poll(self):
        for wall, monotonic in [(46, 46), (46, 3), (3, 46)]:
            with self.subTest(wall=wall, monotonic=monotonic):
                self.setUp()
                self.publish()
                generation = self.w.trip
                self.ts = monotonic
                self.now += timedelta(seconds=wall)
                self.publish(utc=self.now.isoformat())
                self.assertGreater(self.w.trip, generation)
                self.assertTrue(self.w.ok())

    def test_no_reopening_after_reconnect(self):
        self.publish()
        self.w.reset("disconnect")
        self.publish(retained=True)
        self.assertFalse(self.w.ok())


class System(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lab = Lab()
        self.s = self.lab.session(self.temp.name)
        self.plan = json.loads(Path("examples/plan.json").read_text())

    def test_whole_night(self):
        files = self.s.observe(self.plan)
        self.assertEqual(len(files), 3)
        with fits.open(files[0], checksum=True) as hdus:
            self.assertEqual(hdus[0].verify_checksum(), 1)
            self.assertTrue(hdus[0].header["SIMULATE"])
            self.assertEqual(hdus[0].data.tolist(), [[12, 23, 16], [15, 20, 71]])
        self.assertTrue(self.lab.values["atpark"])
        self.assertTrue(self.lab.secured())

    def test_shutdown_rejects_a_shutter_stopped_halfway_and_still_parks(self):
        plant = self.lab.plant
        self.lab.action("OPEN")
        self.lab.values["atpark"] = False
        self.s.cfg = dict(SITE, shutdown_s=20)
        wait = self.lab.wait

        def jam():
            wait()
            if 0.1 < plant.shutter < 0.6:
                plant.faults["open_shut"] = True

        self.lab.wait = jam
        with self.assertRaisesRegex(RuntimeError, "closure=False, park=True"):
            self.s.shutdown()
        self.assertTrue(0.1 < plant.shutter < 0.6)
        self.assertFalse(self.s.shutdown_ok)
        event = json.loads(self.s.logfile.read_text().splitlines()[-1])
        self.assertFalse(event["closed"])
        self.assertTrue(event["parked"])

    def test_disk_full_during_mount_outage_does_not_end_shutdown(self):
        self.lab.action("OPEN")
        self.lab.action("AZ 85")
        self.lab.values["atpark"] = False
        get = self.lab.get

        def offline_once(name, **params):
            self.lab.get = get
            raise OSError("lost first status")

        def full(*args, **kwargs):
            raise OSError("no space left")

        self.lab.get = offline_once
        self.s.log = full
        with self.assertRaisesRegex(RuntimeError, "closure=True, park=True.*no space left"):
            self.s.shutdown()
        self.assertEqual(self.lab.commands.count("park"), 1)
        self.assertTrue(self.lab.secured())
        self.assertFalse(self.s.shutdown_ok)

    def test_closed_proof_lost_while_waiting_for_last_mount_reply(self):
        self.s.cfg = dict(SITE, shutdown_s=4)
        replies = 0
        get = self.lab.get

        def unlatched(name, **params):
            nonlocal replies
            if name == "atpark":
                replies += 1
                if replies == 2:
                    self.lab.plant.selector[SHUT] = "manual"
                    self.lab.dome.run(3000)
            return get(name, **params)

        self.lab.get = unlatched
        with self.assertRaisesRegex(RuntimeError, "closure=False, park=True"):
            self.s.shutdown()
        self.assertFalse(self.s.shutdown_ok)

    def test_rain_during_exposure(self):
        wait = self.lab.wait

        def rain():
            wait()
            if self.s.exposing:
                self.lab.values["rainrate"] = 0.1

        self.lab.wait = rain
        with self.assertRaisesRegex(RuntimeError, "weather"):
            self.s.observe(self.plan)
        self.assertIn("abortexposure", self.lab.commands)
        self.assertTrue(self.lab.values["atpark"])
        self.assertTrue(self.lab.secured())
        self.assertEqual(self.s.written, [])

    def test_site_mismatch(self):
        self.lab.values["sitelatitude"] = -10
        with self.assertRaisesRegex(ValueError, "site mismatch"):
            self.s.observe(self.plan)
        self.assertFalse(self.lab.commands)

    def test_unobservable(self):
        self.plan[0]["dec"] = -80
        self.assertEqual(self.s.observe(self.plan[:1]), [])
        self.assertNotIn("startexposure", self.lab.commands)

    def test_slit(self):
        c = dict(SITE, offset=[0, 0, 0])
        for a in [0, 15, 90, 270, 359.9]:
            self.assertAlmostEqual(slit(a, 52, c), a, places=8)
        with self.assertRaises(ValueError):
            slit(0, 90, c)
        with self.assertRaises(ValueError):
            slit(30, 45, dict(SITE, radius=0.1))
        self.assertGreater(slit(0, 0, dict(SITE, offset=[0.5, 0, 0])), 10)

    def test_continuous_exposure_tracking(self):
        t = Tracker(dict(SITE, offset=[0, 0, 0]))
        status = dict(az=359, busy=False)
        self.assertIsNone(t.update(10, 1.4, 33, status, True))
        self.assertTrue(t.update(11, 1.6, 33, status, True).startswith("AZ "))
        with self.assertRaisesRegex(RuntimeError, "slit lost"):
            t.update(12, 5, 33, status, True)

    def test_http(self):
        self.s.cfg = dict(SITE, client_timeout=60)
        dome = Dome(self.s)
        with server(dome, 0) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                client = Alpaca(f"http://127.0.0.1:{http.server_port}/api/v1/dome/0")
                self.assertEqual(client.get("name"), "DDW Station C")
                client.put("connected", Connected="true")
                for _ in range(15):
                    self.lab.wait()
                    dome.refresh()
                self.assertTrue(client.get("athome"))
                self.assertEqual(client.get("shutterstatus"), 1)
                with self.assertRaises(OSError):
                    client.put("slewtoazimuth", Azimuth=400)
                client.put("openshutter")
                for _ in range(80):
                    self.lab.wait()
                    dome.refresh()
                self.assertEqual(client.get("shutterstatus"), 0)
                client.put("slewtoazimuth", Azimuth=35)
                self.assertTrue(client.get("slewing"))
                client.put("closeshutter")
                for _ in range(200):
                    self.lab.wait()
                    dome.refresh()
                self.assertEqual(client.get("shutterstatus"), 1)
            finally:
                http.shutdown()
                worker.join()
