"""Drive the real loopback server against the virtual controller."""

import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection

from host.alpaca_http import BASE, server
from host.api import Dome
from host.links import secured
from sim.demo import SITE, Lab


class Loopback(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lab = Lab()
        session = self.lab.session(temp.name)
        session.cfg = dict(SITE, client_timeout=20)
        self.dome = Dome(session)
        self.dome.refresh()
        http = server(self.dome, 0)
        thread = threading.Thread(target=http.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.client = HTTPConnection(*http.server_address, timeout=2)
        self.addCleanup(self.client.close)

    def call(self, path, data=None, code=200, **headers):
        if not path.startswith("/"):
            path = BASE + path
        if data is not None:
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        self.client.request("GET" if data is None else "PUT", path, data, headers)
        reply = self.client.getresponse()
        body = reply.read()
        self.assertEqual(reply.status, code, body)
        if reply.headers.get_content_type() == "application/json":
            return json.loads(body)
        return body.decode()

    def tick(self, count=1):
        for _ in range(count):
            self.lab.wait()
            self.dome.refresh()

    def start(self):
        self.assertEqual(self.call("connected", "Connected=tRuE")["ErrorNumber"], 0)
        self.tick(8)

    def test_http_validation_before_dispatch(self):
        self.start()
        self.tick()
        old = self.dome.last
        for path, data in [
            ("extra/openshutter", ""),
            ("/api/v1/DOME/0/openshutter", ""),
            ("/api/v1/dome/-1/openshutter", ""),
            ("openshutter", None),
            ("shutterstatus", ""),
            ("openshutter", "ClientID=-1"),
            ("openshutter", "ClientTransactionID=4294967296"),
            ("openshutter", "ClientID=1&ClientID=2"),
            ("slaved", "Slaved=1"),
            ("slewtoazimuth", "azimuth=8"),
            ("slewtoazimuth", "Azimuth=2&azimuth=10"),
            ("slewtoazimuth", "Azimuth=NaN"),
            ("slewtoazimuth", "Azimuth=inf"),
            ("action", "Action=PositionStatus"),
        ]:
            with self.subTest(path=path, data=data):
                self.call(path, data, 400)
        self.call("openshutter", "", 403, Origin="https://example.com")
        self.call("openshutter", "", 403, Host="example.com")
        self.call("openshutter", "x" * 2049, 413)
        self.assertEqual(self.call("slewtoazimuth", "Azimuth=360")["ErrorNumber"], 1025)
        self.assertEqual(self.call("altitude")["ErrorNumber"], 1024)
        self.assertEqual(self.call("action", "Action=Other&Parameters=")["ErrorNumber"], 1036)
        self.assertEqual(self.dome.last, old)
        self.assertTrue(secured(self.dome.s.status))

    def test_management_and_state_have_transaction_ids(self):
        for path in (
            "/management/apiversions",
            "/management/v1/configureddevices",
            "/management/v1/description",
        ):
            reply = self.call(path + "?clienttransactionid=4294967295")
            self.assertEqual(reply["ClientTransactionID"], 4294967295)
            self.assertTrue(reply["Value"])
        for path in ("/setup", "/setup/v1/dome/0/setup"):
            self.assertIn("DDW Station C", self.call(path))
        self.assertFalse(self.dome.connected)
        self.assertEqual(self.call("devicestate")["ErrorNumber"], 1031)
        self.assertEqual(self.call("interfaceversion")["Value"], 3)
        response = self.call("connect", "clienttransactionid=19")
        self.assertEqual(response["ClientTransactionID"], 0)
        self.assertTrue(self.call("connecting")["Value"])
        self.assertFalse(self.call("connected")["Value"])
        self.tick()
        self.assertFalse(self.call("connecting")["Value"])
        self.assertTrue(self.call("connected")["Value"])
        result = self.call("devicestate")["Value"]
        self.assertEqual(result, self.call("devicestate")["Value"])
        snapshot = {entry["Name"]: entry["Value"] for entry in result}
        self.assertTrue(snapshot.pop("TimeStamp").endswith("Z"))
        self.assertEqual(snapshot, dict(AtHome=True, Azimuth=0, ShutterStatus=1, Slewing=False))
        self.call("disconnect", "")
        self.assertTrue(self.call("connecting")["Value"])
        self.assertNotEqual(self.call("connect", "")["ErrorNumber"], 0)
        self.assertEqual(self.call("openshutter", "")["ErrorNumber"], 1031)
        self.tick()
        self.assertFalse(self.call("connected")["Value"])
        self.assertFalse(self.lab.dome.site.permit)

    def test_shutter_transitions_with_real_settle_and_return_home(self):
        self.start()
        self.assertEqual(self.call("openshutter", "")["ErrorNumber"], 0)
        for _ in range(80):
            if self.call("shutterstatus")["Value"] == 0:
                break
            self.tick()
        self.assertEqual(self.call("shutterstatus")["Value"], 0)
        self.assertFalse(self.call("slewing")["Value"])
        self.call("slaved", "Slaved=true")
        self.assertEqual(self.call("findhome", "")["ErrorNumber"], 1033)
        self.call("slaved", "Slaved=false")
        self.assertEqual(self.call("abortslew", "")["ErrorNumber"], 0)
        self.assertFalse(self.call("slewing")["Value"])
        self.assertEqual(self.call("slewtoazimuth", "Azimuth=45")["ErrorNumber"], 0)
        self.tick(40)
        self.assertFalse(self.dome.s.status["home"])
        self.assertEqual(self.call("closeshutter", "")["ErrorNumber"], 0)
        for _ in range(200):
            if not self.dome.s.status["busy"]:
                break
            self.assertEqual(self.call("shutterstatus")["Value"], 3)
            self.tick()
        self.assertTrue(secured(self.dome.s.status))
        self.assertEqual(self.call("shutterstatus")["Value"], 1)

    def test_closed_is_reported_only_with_every_part_of_the_proof(self):
        self.start()
        valid = self.dome.s.status
        self.assertEqual(self.call("shutterstatus")["Value"], 1)
        for key in ("shutter_confirmed", "home", "busy", "fault"):
            with self.subTest(missing=key):
                self.dome.s.status = {name: v for name, v in valid.items() if name != key}
                self.assertFalse(secured(self.dome.s.status))
                self.assertEqual(self.call("shutterstatus")["Value"], 4)
        self.dome.s.status = valid
        self.call("slewtoazimuth", "Azimuth=40")
        self.tick(80)
        self.assertFalse(self.call("slewing")["Value"])
        self.assertFalse(secured(self.dome.s.status))
        self.assertEqual(self.call("shutterstatus")["Value"], 4)

    def test_existing_connection_cannot_rearm_during_shutdown(self):
        self.start()
        socket = self.client.sock
        self.dome.retire()
        now = self.lab.seconds()
        for path, body in (("connected", "Connected=true"), ("connect", ""), ("openshutter", "")):
            self.assertEqual(self.call(path, body)["ErrorNumber"], 1031)
            self.assertIs(self.client.sock, socket)
        self.assertEqual(self.lab.seconds(), now)
        self.assertFalse(self.dome.connected)

    def test_expired_poll_cannot_restore_control(self):
        self.start()
        self.call("openshutter", "")
        self.tick(80)
        self.assertEqual(self.dome.shutter_status(), 0)
        self.dome.last = self.lab.seconds() - self.dome.s.cfg["client_timeout"]
        self.assertEqual(self.call("slewtoazimuth", "Azimuth=80")["ErrorNumber"], 1031)
        self.assertTrue(self.dome.s.status["protect"])
        self.assertFalse(self.dome.connected)
        self.tick(80)
        self.assertTrue(secured(self.dome.s.status))

    def test_connection_does_not_override_rain_or_reset_active_session_clock(self):
        self.lab.values["rainrate"] = 2
        self.start()
        start = self.dome.s.start
        self.call("connected", "Connected=true")
        self.assertEqual(self.dome.s.start, start)
        self.assertNotEqual(self.call("openshutter", "")["ErrorNumber"], 0)
        self.assertTrue(secured(self.dome.s.status))
