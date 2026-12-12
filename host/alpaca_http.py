"""HTTP boundary of the loopback-only Alpaca Dome service."""

import json
import math
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

BASE = "/api/v1/dome/0/"
MANAGEMENT = {
    "/management/apiversions",
    "/management/v1/configureddevices",
    "/management/v1/description",
}
SETUP = {"/setup", "/setup/v1/dome/0/setup"}
READ = {
    "altitude",
    "athome",
    "atpark",
    "azimuth",
    "connected",
    "connecting",
    "devicestate",
    "shutterstatus",
    "slaved",
    "slewing",
}
WRITE = {
    "abortslew": (),
    "action": ("Action", "Parameters"),
    "closeshutter": (),
    "commandblind": ("Command", "Raw"),
    "commandbool": ("Command", "Raw"),
    "commandstring": ("Command", "Raw"),
    "connect": (),
    "connected": ("Connected",),
    "disconnect": (),
    "findhome": (),
    "openshutter": (),
    "park": (),
    "setpark": (),
    "slaved": ("Slaved",),
    "slewtoaltitude": ("Altitude",),
    "slewtoazimuth": ("Azimuth",),
    "synctoazimuth": ("Azimuth",),
}


def parameters(method, path, data, info):
    """Reject invalid requests before they can renew a lease or move hardware."""
    key = path.removeprefix(BASE)
    if method == "GET" and (
        path in MANAGEMENT or path.startswith(BASE) and (key in READ or key in info)
    ):
        required = ()
    elif method == "PUT" and path.startswith(BASE) and key in WRITE:
        required = WRITE[key]
    else:
        raise ValueError("unknown device, method or path")
    fields = parse_qsl(data, keep_blank_values=True, errors="strict", max_num_fields=20)
    values = dict(fields)
    params = {k.lower(): v for k, v in fields}
    if len(params) != len(fields) or not all(k in values for k in required):
        raise ValueError("duplicate or missing parameter")
    for name in ("ClientID", "ClientTransactionID"):
        value = params.get(name.lower())
        if value is not None:
            if method == "PUT" and name not in values:
                # An unknown optional PUT field is absent, never echoed.
                del params[name.lower()]
                continue
            if not re.fullmatch("[0-9]+", value) or int(value) > 0xFFFFFFFF:
                raise ValueError("invalid identifier")
    for name in required:
        value = values[name]
        if name in ("Connected", "Slaved", "Raw") and value.lower() not in ("true", "false"):
            raise ValueError("invalid boolean")
        if name in ("Altitude", "Azimuth") and ("_" in value or not math.isfinite(float(value))):
            raise ValueError("invalid angle")
    return params


def server(dome, port):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 5

        def reply(self, code, payload, kind="text/plain; charset=utf-8"):
            data = payload.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if code != 200:
                self.close_connection = True
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def handle_request(self):
            try:
                if (
                    "Origin" in self.headers
                    or len(self.headers.get_all("Host", [])) != 1
                    or not re.fullmatch(r"(localhost|127\.0\.0\.1)(:[0-9]+)?", self.headers["Host"])
                ):
                    return self.reply(403, "local clients only")
                url = urlsplit(self.path)
                if (
                    url.netloc
                    or url.scheme
                    or url.fragment
                    or "Transfer-Encoding" in self.headers
                    or len(self.headers.get_all("Content-Length", [])) > 1
                ):
                    raise ValueError("invalid request")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 2048:
                    return self.reply(413, "invalid request size")
                if self.command == "PUT":
                    if (
                        url.query
                        or length
                        and self.headers.get_content_type() != "application/x-www-form-urlencoded"
                    ):
                        raise ValueError("expected form data")
                    body = self.rfile.read(length)
                    if len(body) != length:
                        raise ValueError("truncated form data")
                    data = body.decode()
                else:
                    if length:
                        raise ValueError("unexpected body")
                    if url.path in SETUP:
                        return self.reply(200, dome.setup(), "text/html; charset=utf-8")
                    data = url.query
                params = parameters(self.command, url.path, data, dome.info)
                payload = json.dumps(dome.response(self.command, url.path, params), allow_nan=False)
            except (UnicodeError, ValueError):
                return self.reply(400, "invalid Alpaca request")
            self.reply(200, payload, "application/json")

        do_GET = do_PUT = handle_request

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
