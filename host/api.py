"""Local Alpaca Dome interface for ASCOM clients. Never opens a public listener."""

import itertools
import json
import socketserver
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .links import secured

UID = "37650449-26c8-4ca0-b157-b1bd78d759f7"
INFO = {
    "name": "DDW Station C",
    "description": "Stationary DDW dome controller",
    "driverinfo": "USB Pico station",
    "driverversion": "0.2.2",
    "interfaceversion": 2,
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


class Dome:
    def __init__(self, session):
        self.s = session
        self.lock = threading.RLock()
        self.connected = self.slaved = False
        self.last = -1
        self.fault = ""
        self.sequence = itertools.count(1)

    def refresh(self):
        with self.lock:
            try:
                if (
                    self.connected
                    and self.s.clock.seconds() - self.last > self.s.cfg["client_timeout"]
                ):
                    self.connected = False
                if not self.connected or self.fault:
                    self.slaved = False
                    self.s.status = self.s.board.exchange(False)
                    return
                status = self.s.beat()
                if not status["permit"]:
                    self.slaved = False
                if self.slaved and status["shutter"] == "open":
                    self.s.follow()
            except Exception as exc:
                self.slaved = False
                self.fault = str(exc)
                self.s.board.exchange(False)

    def command(self, method, key, params):
        put = method == "PUT"
        s = self.s
        if key == "connected":
            if put:
                self.connected = boolean(params, "connected")
                if not self.connected:
                    self.slaved = False
                    s.status = s.board.exchange(False)
                else:
                    self.last = s.clock.seconds()
                return
            return self.connected
        if not put and key in INFO:
            return INFO[key]
        if not self.connected:
            raise ConnectionError("connect first")
        self.last = s.clock.seconds()
        if self.fault:
            raise RuntimeError(self.fault)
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
            if key == "shutterstatus":
                if st.get("fault") or st.get("shutter") == "closed" and not secured(st):
                    return 4
                return {"open": 0, "closed": 1, "opening": 2, "closing": 3}.get(
                    st.get("shutter"), 4
                )
            if key == "azimuth":
                if st.get("az") is None:
                    raise RuntimeError("no position")
                return st["az"]
            values = {
                "slaved": self.slaved,
                "athome": st.get("home", False),
                "slewing": st.get("busy", True),
            }
            if key in values:
                return values[key]
        elif key == "slaved":
            desired = boolean(params, "slaved")
            if desired and (not st.get("permit") or st.get("shutter") != "open"):
                raise RuntimeError("open in safe conditions first")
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
                raise RuntimeError("disable slaving first")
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
        if method == "GET" and path == "/management/apiversions":
            return {"Value": [1]}
        result = {
            "ClientTransactionID": int(p.get("clienttransactionid", "0")),
            "ServerTransactionID": next(self.sequence),
            "ErrorNumber": 0,
            "ErrorMessage": "",
        }
        try:
            if method == "GET" and path == "/management/v1/configureddevices":
                value = [
                    dict(DeviceName=INFO["name"], DeviceType="Dome", DeviceNumber=0, UniqueID=UID)
                ]
            elif method == "GET" and path == "/management/v1/description":
                value = dict(
                    ServerName="Station",
                    Manufacturer="Observatory",
                    ManufacturerVersion="0.1",
                    Location="Local",
                )
            elif path.startswith("/api/v1/dome/0/"):
                with self.lock:
                    value = self.command(method, path.rsplit("/", 1)[-1], p)
            else:
                raise NotImplementedError(path)
            if value is not None:
                result["Value"] = value
        except Exception as exc:
            result["ErrorNumber"] = next(
                (
                    code
                    for kind, code in [
                        (NotImplementedError, 1024),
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


def boolean(params, name):
    val = params[name].lower()
    if val not in ("true", "false"):
        raise ValueError(name)
    return val == "true"


def server(dome, port):
    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            try:
                if self.headers.get("Origin") or self.headers.get("Host", "").split(":")[0] not in (
                    "127.0.0.1",
                    "localhost",
                ):
                    return self.send_error(403)
                url = urllib.parse.urlsplit(self.path)
                data = url.query
                if self.command == "PUT":
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= 2048:
                        return self.send_error(413)
                    data = self.rfile.read(length).decode()
                fields = urllib.parse.parse_qsl(data, max_num_fields=20)
                params = {k.lower(): v for k, v in fields}
                if len(params) != len(fields):
                    return self.send_error(400)
                payload = json.dumps(
                    dome.response(self.command, url.path.lower(), params), allow_nan=False
                ).encode()
            except (UnicodeError, ValueError):
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_PUT = handle_request

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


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
            http.shutdown()
            discovery.shutdown()
            session.shutdown()
