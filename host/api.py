"""Local Alpaca Dome interface for ASCOM clients. Never opens a public listener."""

import itertools
import json
import socketserver
import threading
from datetime import UTC, datetime
from html import escape

from .alpaca_http import BASE, server
from .links import secured

UID = "37650449-26c8-4ca0-b157-b1bd78d759f7"
INFO = {
    "name": "DDW Station C",
    "description": "Stationary DDW dome controller",
    "driverinfo": "USB Pico station",
    "driverversion": "0.2.2",
    "interfaceversion": 3,
    "canfindhome": True,
    "canpark": False,
    "cansetaltitude": False,
    "cansetazimuth": True,
    "cansetpark": False,
    "cansetshutter": True,
    "canslave": True,
    "cansyncazimuth": False,
    "supportedactions": ["PositionStatus", "CalibrateHomeAndClose", "AcknowledgePosition"],
}


class SlavedError(RuntimeError):
    """Manual motion conflicts with the active telescope follower."""


class Dome:
    info = INFO

    def __init__(self, session):
        self.s = session
        self.lock = threading.RLock()
        self.connected = self.slaved = False
        self.pending = None
        self.retired = False
        self.timestamp = None
        self.last = -1
        self.fault = ""
        self.sequence = itertools.count(1)

    def setup(self):
        with self.lock:
            status = self.s.status
            test = escape(str(status.get("self_test", "pending")))
            state = "connected" if self.connected else "disconnected"
            return (
                f"<!doctype html><title>{INFO['name']}</title><h1>{INFO['name']}</h1>"
                f"<p>Observatory · Alpaca Dome {INFO['driverversion']} · {state}</p>"
                f"<p>Last controller self-test: {test}</p>"
                "<p>Read-only. Stop the service before changing the site configuration. "
                "See docs/integration.md and docs/assembly.md.</p>"
            )

    def retire(self):
        # Existing keep-alive sockets can outlive the listener. Hand exclusive
        # access back to Session.shutdown before it touches either device.
        with self.lock:
            self.connected = self.slaved = False
            self.pending = None
            self.retired = True

    def expired(self):
        return self.connected and self.s.clock.seconds() - self.last >= self.s.cfg["client_timeout"]

    def set_connected(self, desired):
        self.pending = None
        if desired:
            if self.fault:
                raise RuntimeError(self.fault)
            if self.connected:
                self.last = self.s.clock.seconds()
                return
            self.s.start = self.s.clock.seconds()
            self.s.beat()
            self.last = self.s.clock.seconds()
            self.connected = True
        else:
            self.connected = self.slaved = False
            self.s.status = self.s.board.exchange(False)
        self.timestamp = datetime.now(UTC)

    def refresh(self):
        with self.lock:
            try:
                if self.pending is not None:
                    self.set_connected(self.pending)
                    return
                if self.expired():
                    self.connected = False
                if not self.connected or self.fault:
                    self.slaved = False
                    self.s.status = self.s.board.exchange(False)
                else:
                    status = self.s.beat()
                    if not status["permit"]:
                        self.slaved = False
                    if self.slaved and status["shutter"] == "open":
                        self.s.follow()
                self.timestamp = datetime.now(UTC)
            except Exception as exc:
                self.slaved = False
                self.fault = str(exc)
                self.s.status = self.s.board.exchange(False)

    def command(self, method, key, params):
        if self.retired:
            raise ConnectionError("service stopping")
        # A late request must not hide an expired lease between refreshes.
        if self.expired():
            self.set_connected(False)
        if method == "GET":
            if key in INFO:
                return INFO[key]
            if key == "connected":
                return self.connected
            if key == "connecting":
                return self.pending is not None
        elif key in ("connect", "disconnect", "connected"):
            desired = (
                key == "connect" or key == "connected" and params["connected"].lower() == "true"
            )
            if desired and self.pending is False:
                raise RuntimeError("disconnect in progress")
            if key == "connected":
                self.set_connected(desired)
            elif desired != self.connected:
                self.pending = desired
                if not desired:
                    self.slaved = False
            else:
                self.pending = None
            return
        if not self.connected or self.pending is not None:
            raise ConnectionError("connect first")
        if self.fault and key != "closeshutter":
            raise RuntimeError(self.fault)
        previous = self.s.status
        try:
            value = self.device(method == "PUT", key, params)
        finally:
            if self.s.status is not previous:
                self.timestamp = datetime.now(UTC)
        self.last = self.s.clock.seconds()
        return value

    def shutter_status(self):
        st = self.s.status
        if st.get("fault"):
            return 4
        if st.get("protect") and st.get("busy"):
            return 3
        if st.get("shutter") == "closed" and not secured(st):
            return 4
        return {"open": 0, "closed": 1, "opening": 2, "closing": 3}.get(st.get("shutter"), 4)

    def device(self, put, key, params):
        s = self.s
        st = s.status
        if put and key == "action":
            name = params["action"].lower()
            if params.get("parameters", ""):
                raise ValueError("no arguments supported")
            if name == "positionstatus":
                return json.dumps(
                    dict(
                        az=st.get("az"),
                        self_test=st.get("self_test"),
                        position=st.get("position"),
                        optical=st.get("optical"),
                        busy=st.get("busy"),
                        shutter_confirmed=st.get("shutter_confirmed", False),
                    ),
                    allow_nan=False,
                )
            if name in ("calibratehomeandclose", "acknowledgeposition"):
                if self.slaved or s.active or s.exposing or st.get("busy", True):
                    raise RuntimeError("stop slaving and wait for idle")
                if name == "acknowledgeposition":
                    s.beat()
                    if not s.ready() or not s.status.get("position", {}).get("review"):
                        raise RuntimeError("check reference and optical confirmation")
                    s.beat("ACK")
                    return "acknowledged"
                if not st.get("position", {}).get("available"):
                    raise RuntimeError("recovery interlocks not commissioned")
                s.beat("CAL")
                return "started"
            raise NotImplementedError(name)
        if not put:
            values = dict(
                AtHome=st.get("home"),
                Azimuth=st.get("az"),
                ShutterStatus=self.shutter_status(),
                Slewing=st.get("busy"),
            )
            if key == "devicestate":
                if self.timestamp:
                    values["TimeStamp"] = self.timestamp.isoformat().replace("+00:00", "Z")
                return [dict(Name=k, Value=v) for k, v in values.items() if v is not None]
            if key == "slaved":
                return self.slaved
            for name, value in values.items():
                if key == name.lower():
                    if value is None:
                        raise RuntimeError("no reading for " + name)
                    return value
        elif key == "slaved":
            desired = params["slaved"].lower() == "true"
            if desired and (not st.get("permit") or st.get("shutter") != "open"):
                raise RuntimeError("open in safe conditions first")
            if desired and not self.slaved:
                if s.audiostar:
                    s.check_site()
                    s.audiostar.verify(True)
                    s.beat()
                    if not s.status["permit"] or s.status["shutter"] != "open":
                        raise RuntimeError("conditions changed while enabling slaving")
                s.slew_started = None
            self.slaved = desired
            return
        elif key in ("slewtoazimuth", "findhome", "abortslew", "openshutter", "closeshutter"):
            if key in ("abortslew", "closeshutter"):
                self.slaved = False
                s.status = (
                    s.board.exchange(False, "CLOSE") if key == "closeshutter" else s.beat("STOP")
                )
                return
            if self.slaved:
                raise SlavedError("disable slaving first")
            if key == "slewtoazimuth":
                az = float(params["azimuth"])
                if not 0 <= az < 360:
                    raise ValueError("azimuth")
                s.beat("AZ " + str(az))
            elif key == "openshutter":
                if st.get("shutter") not in ("open", "opening"):
                    s.beat("OPEN")
            else:
                s.beat("HOME")
            return
        raise NotImplementedError(key)

    def response(self, method, path, p):
        result = {
            "ClientTransactionID": int(p.get("clienttransactionid", "0")),
            "ServerTransactionID": next(self.sequence) & 0xFFFFFFFF,
            "ErrorNumber": 0,
            "ErrorMessage": "",
        }
        try:
            if method == "GET" and path == "/management/apiversions":
                value = [1]
            elif method == "GET" and path == "/management/v1/configureddevices":
                value = [
                    dict(DeviceName=INFO["name"], DeviceType="Dome", DeviceNumber=0, UniqueID=UID)
                ]
            elif method == "GET" and path == "/management/v1/description":
                value = dict(
                    ServerName="Station",
                    Manufacturer="Observatory",
                    ManufacturerVersion=INFO["driverversion"],
                    Location="Local",
                )
            elif path.startswith(BASE):
                with self.lock:
                    value = self.command(method, path.removeprefix(BASE), p)
            else:
                raise NotImplementedError(path)
            if value is not None:
                result["Value"] = value
        except Exception as exc:
            result["ErrorNumber"] = next(
                (
                    code
                    for kind, code in [
                        (NotImplementedError, 1036 if path == BASE + "action" else 1024),
                        (SlavedError, 1033),
                        (ConnectionError, 1031),
                        (KeyError, 1025),
                        (ValueError, 1025),
                    ]
                    if isinstance(exc, kind)
                ),
                1280,
            )
            result["ErrorMessage"] = str(exc)
        return result


def serve(session, port):
    dome = Dome(session)

    class Discover(socketserver.BaseRequestHandler):
        def handle(self):
            message, sock = self.request
            if message.lower() == b"alpacadiscovery1":
                sock.sendto(json.dumps(dict(AlpacaPort=port)).encode(), self.client_address)

    with (
        server(dome, port) as http,
        socketserver.UDPServer(("127.0.0.1", 32227), Discover) as discovery,
    ):
        for item in [http, discovery]:
            threading.Thread(target=item.serve_forever, daemon=True).start()
        try:
            while True:
                dome.refresh()
                session.clock.wait()
        finally:
            dome.retire()
            http.shutdown()
            discovery.shutdown()
            session.shutdown()
