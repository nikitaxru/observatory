import itertools
import json
import math
import re
import secrets
import time
import urllib.parse
from io import BytesIO

from firmware.f1.settings import DEFAULTS
from firmware.wire import ABORT, decode, frame


def unique_fields(pairs):
    """Fail closed when a wire message gives two answers to the same question."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def read_json(path):
    # Windows editors may put a byte order mark in front of UTF-8.
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)


class Rejected(RuntimeError):
    """The controller refused a command and gave the reason."""

    def __init__(self, command, reason):
        super().__init__(command + " rejected: " + reason)
        self.reason = reason


class Board:
    STARTUP_S = 3.0
    REPLY_S = 0.5

    def __init__(self, port, *, board_id=None):
        self.port = port
        self.board_id = board_id
        self.handshake()

    def handshake(self):
        """Start a session with one disarmed frame. A latched fault does not prevent it."""
        self.live = False
        self.token = None
        self.session = secrets.token_hex(4)
        self.seq = itertools.count()
        # USB can enumerate before MicroPython has imported main.py. Extend
        # only the single, disarmed handshake. Never repeat a motion command.
        self.port.timeout = self.STARTUP_S
        try:
            self.request(False)
        finally:
            self.port.timeout = self.REPLY_S

    def reconnect(self):
        """Replace a lost session, over a new connection if the old one no longer answers."""
        try:
            self.handshake()
        except (OSError, ValueError):
            self.port.close()
            self.port.open()
            self.handshake()

    def exchange(self, good, command=""):
        packet = self.request(good, command)
        if packet["fault"]:
            raise RuntimeError("controller: " + packet["fault"])
        if command and packet["reply"] != "ok":
            raise Rejected(command, packet["reply"])
        return packet

    def request(self, good, command=""):
        """One frame and its answer, whatever the controller says in it."""
        self.live = False
        seq = next(self.seq)
        if self.board_id is not None and seq:
            if not self.token:
                raise IOError("LAN session lost")
            command_body = self.token + "," + command
            self.token = None
        else:
            command_body = command
        request = frame(f"{self.session},{seq},{int(good)},{command_body}")
        if self.port.write(request) != len(request):
            raise IOError("incomplete controller request")
        if seq == 0:
            deadline = time.monotonic() + self.STARTUP_S
        raw = self.port.read_until(size=2048)
        if seq == 0 and raw.endswith(ABORT):
            # The previous session may have left one cancelled line in flight.
            # Do not retry a write or extend the disarmed handshake deadline.
            self.port.timeout = max(0, deadline - time.monotonic())
            raw = self.port.read_until(size=2048)
        if not raw.endswith(b"\n"):
            raise TimeoutError("incomplete controller response")
        packet = json.loads(decode(raw), object_pairs_hook=unique_fields)
        if packet["session"] != self.session or packet["seq"] != seq:
            raise IOError("stale controller response")
        if self.board_id is not None:
            if packet.get("board_id") != self.board_id:
                raise IOError("unexpected LAN station")
            if not re.fullmatch("[0-9a-f]{8}", packet.get("token") or ""):
                raise IOError("invalid LAN challenge")
            self.token = packet["token"]
        self.live = True
        return packet


class Alpaca:
    """One device per URL. One total transfer deadline, including a slow body."""

    def __init__(self, url):
        # Imported here: host.board uses this module on a server that has no pycurl.
        import pycurl

        address = urllib.parse.urlsplit(url)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise ValueError("Alpaca requires an HTTP(S) device URL")
        if not pycurl.version_info()[4] & pycurl.VERSION_ASYNCHDNS:
            raise RuntimeError("Alpaca needs a libcurl build with asynchronous DNS")
        self.url = url.rstrip("/")
        self.ids = itertools.count(1)
        self.client = secrets.randbelow(60000) + 1
        # Called ahead of every request made from the thread that owns the controller.
        self.before = None

    def call(self, name, put, fields, cancel=None, limit=1024 * 1024):
        import pycurl

        # Only the readout thread cancels, and it must not touch the controller.
        if self.before is not None and cancel is None:
            self.before()
        tx = next(self.ids)
        query = urllib.parse.urlencode(dict(fields, ClientID=self.client, ClientTransactionID=tx))
        url = self.url + "/" + name
        if not put:
            url += "?" + query
        body = BytesIO()

        def receive(chunk):
            if body.tell() + len(chunk) > limit:
                return 0
            return body.write(chunk)

        # A separate easy handle never replays a PUT on a stale pooled socket.
        with pycurl.Curl() as request:
            request.setopt(pycurl.URL, url)
            request.setopt(pycurl.PROXY, "")
            request.setopt(pycurl.NOSIGNAL, 1)
            request.setopt(pycurl.CONNECTTIMEOUT_MS, 650)
            request.setopt(pycurl.TIMEOUT_MS, 60000 if name == "imagearray" else 650)
            request.setopt(pycurl.MAXFILESIZE_LARGE, limit)
            request.setopt(pycurl.WRITEFUNCTION, receive)
            request.setopt(pycurl.HTTPHEADER, ["Accept: application/json"])
            if put:
                request.setopt(pycurl.POSTFIELDS, query.encode())
                request.setopt(pycurl.CUSTOMREQUEST, "PUT")
            if cancel is not None:
                request.setopt(pycurl.NOPROGRESS, 0)
                request.setopt(pycurl.XFERINFOFUNCTION, lambda *_: int(cancel.is_set()))
            try:
                request.perform()
            except pycurl.error as exc:
                error = TimeoutError if exc.args[0] == pycurl.E_OPERATION_TIMEDOUT else OSError
                raise error(f"{name}: {exc}") from exc
            status = request.getinfo(pycurl.RESPONSE_CODE)
            if status != 200:
                raise OSError(f"{name}: HTTP {status}")
        obj = json.loads(body.getvalue(), object_pairs_hook=unique_fields)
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

    def get(self, name, *, cancel=None, limit=1024 * 1024, **params):
        return self.call(name, False, params, cancel, limit)

    def put(self, name, **params):
        return self.call(name, True, params)


def number(v):
    if type(v) not in (float, int) or not math.isfinite(v):
        raise ValueError("missing or invalid reading")
    return v


def secured(state):
    """Only an independent, current terminal proof at a stationary dock is sufficient."""
    return (
        state.get("home") is True
        and state.get("busy") is False
        and state.get("fault") == ""
        and state.get("shutter") == "closed"
        and state.get("shutter_confirmed") is True
    )


def unpowered(state):
    """No motor power, as with ALL STOP open, and the shutter was not left open."""
    return state["vm_mv"] < DEFAULTS["vm_min_mv"] and state["open_mark"] == "clear"
