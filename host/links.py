import itertools
import json
import math
import secrets
import urllib.parse
import urllib.request

from firmware.wire import decode, frame


class Board:
    def __init__(self, port):
        self.port = port
        self.session = secrets.token_hex(4)
        self.seq = itertools.count()
        self.exchange(False)

    def exchange(self, good, command=""):
        seq = next(self.seq)
        self.port.write(frame(f"{self.session},{seq},{int(good)},{command}"))
        packet = json.loads(decode(self.port.readline(2048)))
        if packet["session"] != self.session or packet["seq"] != seq:
            raise IOError("stale controller response")
        if packet["fault"]:
            raise RuntimeError("controller: " + packet["fault"])
        if command and packet["reply"] != "ok":
            raise RuntimeError(command + " rejected: " + packet["reply"])
        return packet


class Alpaca:
    """One configured device, including instance number, per URL."""

    def __init__(self, url):
        self.url = url.rstrip("/")
        self.ids = itertools.count(1)
        self.client = secrets.randbelow(60000) + 1
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, name, put, fields):
        tx = next(self.ids)
        query = urllib.parse.urlencode(dict(fields, ClientID=self.client, ClientTransactionID=tx))
        url = self.url + "/" + name
        if not put:
            url += "?" + query
        req = urllib.request.Request(
            url,
            query.encode() if put else None,
            method="PUT" if put else "GET",
            headers={"Accept": "application/json"},
        )
        with self.http.open(req, timeout=60 if name == "imagearray" else 0.65) as response:
            obj = json.load(response)
        if not isinstance(obj, dict):
            raise IOError(f"{name}: malformed Alpaca response")
        if (
            type(obj.get("ClientTransactionID")) is not int
            or obj["ClientTransactionID"] != tx
            or type(obj.get("ErrorNumber")) is not int
            or obj["ErrorNumber"] != 0
        ):
            raise IOError(f"{name}: {obj.get('ErrorMessage', 'invalid reply')}")
        if not put and obj.get("Value") is None:
            raise IOError(f"{name}: missing Alpaca value")
        return obj.get("Value")

    def get(self, name, **params):
        return self.call(name, False, params)

    def put(self, name, **params):
        return self.call(name, True, params)


def number(v):
    if type(v) not in (float, int) or not math.isfinite(v):
        raise ValueError("missing or invalid reading")
    return v


def safe_weather(safety, station, cfg):
    if safety.get("issafe") is not True:
        return False
    for name, limit in [
        ("rainrate", 0),
        ("windgust", cfg["wind_max"]),
        ("humidity", cfg["humidity_max"]),
    ]:
        age = number(station.get("timesincelastupdate", PropertyName=name))
        value = number(station.get(name))
        if not 0 <= age <= cfg["age_max"] or not 0 <= value <= limit:
            return False
    return True


def secured(state):
    """Only an independent, current terminal proof at a stationary dock is sufficient."""
    return (
        state.get("home") is True
        and state.get("busy") is False
        and state.get("fault") == ""
        and state.get("shutter") == "closed"
        and state.get("shutter_confirmed") is True
    )
