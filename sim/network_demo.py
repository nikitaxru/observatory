"""Loopback-only Alpaca telescope and camera. No serial device or live MQTT topic."""

import itertools
import json
import tempfile
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from astropy.io import fits

from host.audiostar import AudioStar
from host.links import Alpaca
from host.program import run
from host.session import Session
from host.weather import Weather

from .demo import SITE, Lab

CAMERA = {
    "canabortexposure",
    "camerastate",
    "numx",
    "numy",
    "imageready",
    "lastexposurestarttime",
    "imagearray",
    "abortexposure",
    "startexposure",
}
MOUNT = {
    "slewing",
    "atpark",
    "alignmentmode",
    "canpark",
    "canunpark",
    "canslewasync",
    "cansettracking",
    "tracking",
    "park",
    "unpark",
    "utcdate",
    "equatorialsystem",
    "sitelatitude",
    "sitelongitude",
    "azimuth",
    "altitude",
    "slewtocoordinatesasync",
    "abortslew",
}


class Observatory(Lab):
    def __init__(self):
        super().__init__()
        self.values["tracking"] = False
        self.requests = Counter()
        self.disconnect = set()
        self.wrong_tx = set()
        self.delay = {}
        self.drip = {}
        self.stall = {}
        self.lose_ack = set()
        self.weather = Weather(SITE, self.seconds, self.utc)
        self.metadata = {}
        self.early_park = False
        self.unpark_at = 0

    def sleep_closed(self, seconds):
        assert self.plant.c.home and self.plant.c.shutter == "closed" and not self.plant.c.duty
        assert self.values["atpark"] and not self.get("slewing")
        # Compress only the inert standby interval between scheduled windows.
        self.origin += timedelta(seconds=seconds)

    def wait(self):
        super().wait()
        self.weather.receive(
            json.dumps(
                dict(
                    utc=self.utc().isoformat(),
                    rain_mm_h=self.values["rainrate"],
                    gust_m_s=3,
                    humidity_pct=60,
                    cloud_pct=5,
                )
            )
        )

    def get(self, name, **params):
        if self.unpark_at and self.seconds() >= self.unpark_at:
            self.values["atpark"] = False
            self.unpark_at = 0
        return self.metadata[name] if name in self.metadata else super().get(name, **params)

    def put(self, name, **params):
        if name == "unpark":
            self.commands.append(name)
            self.unpark_at = self.arrive = self.seconds() + 1.0
            self.values["tracking"] = False
        elif name == "park":
            self.commands.append(name)
            self.unpark_at = 0
            self.arrive = self.seconds() + 2
            self.values.update(atpark=True, tracking=False)
            self.early_park = True
        elif name == "abortslew":
            if self.unpark_at:
                # An interrupted unpark can stop between the two poses.
                self.unpark_at = 0
                self.values["atpark"] = False
            super().put(name, **params)
        elif name == "tracking" and (self.get("slewing") or self.get("atpark")):
            raise ValueError("cannot enable tracking while parked or moving")
        else:
            super().put(name, **params)

    def dispatch(self, kind, name, fields, write):
        if name != "connected" and name not in {"telescope": MOUNT, "camera": CAMERA}[kind]:
            raise KeyError(name)
        if not write:
            return self.get(name)
        if name == "slewtocoordinatesasync":
            if not self.get("tracking") or self.get("atpark"):
                raise ValueError("not ready")
            return self.put(
                name,
                RightAscension=float(fields["rightascension"]),
                Declination=float(fields["declination"]),
            )
        if name == "startexposure":
            if fields["light"] != "true" or self.get("slewing"):
                raise ValueError("slewing or dark")
            return self.put(name, Duration=float(fields["duration"]))
        if name == "tracking":
            return self.put(name, Tracking=fields["tracking"])
        if name not in {"unpark", "park", "abortslew", "abortexposure"}:
            raise ValueError("method")
        return self.put(name)


@contextmanager
def loopback(lab, root, overrides=None):
    transactions = itertools.count(1)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            url = urlsplit(self.path)
            _, api, version, kind, index, name = url.path.split("/")
            if (api, version, index) != ("api", "v1", "0") or kind not in ("camera", "telescope"):
                return self.send_error(404)
            lab.requests[name] += 1
            if name in lab.disconnect:
                self.close_connection = True
                return
            if name in lab.delay:
                time.sleep(lab.delay[name])
            if name in lab.stall:
                # Signal a blocked GET. Observe actual cancellation at the TCP peer.
                started, disconnected = lab.stall[name]
                self.connection.settimeout(5)
                started.set()
                try:
                    if self.connection.recv(1) == b"":
                        disconnected.set()
                except ConnectionResetError:
                    disconnected.set()
                except TimeoutError:
                    pass
                self.close_connection = True
                return
            write = self.command == "PUT"
            raw = (
                self.rfile.read(int(self.headers["Content-Length"])).decode()
                if write
                else url.query
            )
            params = {k.lower(): v for k, v in parse_qsl(raw)}
            tx = int(params["clienttransactionid"])
            response = dict(
                ServerTransactionID=next(transactions),
                ClientTransactionID=tx + int(name in lab.wrong_tx),
                ErrorNumber=0,
                ErrorMessage="",
            )
            try:
                if not int(params["clientid"]):
                    raise ValueError("client")
                value = lab.dispatch(kind, name, params, write)
                if value is not None:
                    response["Value"] = value
                if name == "imagearray":
                    response.update(Type=2, Rank=2)
            except Exception as exc:
                response.update(ErrorNumber=1280, ErrorMessage=str(exc))
            if write and name in lab.lose_ack:
                self.close_connection = True
                return
            payload = json.dumps(response, allow_nan=False).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if name in lab.drip:
                    for part in (payload[:1], payload[1:2], payload[2:]):
                        self.wfile.write(part)
                        if len(part) == 1:
                            time.sleep(lab.drip[name])
                else:
                    self.wfile.write(payload)
            except (ConnectionResetError, BrokenPipeError):
                pass

        do_PUT = do_GET = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}/api/v1/"
            t = Alpaca(base + "telescope/0")
            cam = Alpaca(base + "camera/0")

            cfg = dict(SITE, **(overrides or {}))
            audio = AudioStar.for_site(t, cfg)

            def factory():
                return Session(
                    lab.board,
                    (t, cam, None, lab.weather),
                    cfg.copy(),
                    root,
                    lab,
                    audiostar=audio,
                )

            yield factory
        finally:
            server.shutdown()
            worker.join()


def demo():
    plan = json.loads(Path("examples/program.example.json").read_text())
    lab = Observatory()
    with tempfile.TemporaryDirectory() as root, loopback(lab, root) as factory:
        records = run(plan, root, factory, lab.sleep_closed)
        assert [r["state"] for r in records] == ["complete", "complete"], records
        assert [len(r["files"]) for r in records] == [2, 1]
        for r in records:
            for path in r["files"]:
                with fits.open(Path(root) / path, checksum=True) as h:
                    assert h[0].verify_checksum() == 1 and h[0].header["SIMULATE"]
                    assert h[0].data.tolist() == [[12, 23, 16], [15, 20, 71]]
        assert lab.commands.count("park") == 2 and lab.commands.count("unpark") == 2
        assert lab.early_park and not lab.get("slewing") and lab.get("atpark")
        assert lab.plant.c.home and lab.plant.c.shutter == "closed"
        assert run(plan, root, factory, lab.sleep_closed) == []
        report = dict(
            simulation=True,
            windows=[
                {k: r[k] for k in ("id", "state", "started", "finished", "shutdown_ok")}
                | {"frames": len(r["files"])}
                for r in records
            ],
            commands=lab.commands,
            requests=lab.requests,
            parked=True,
            closed=True,
            repeat_windows=0,
            verified_fits=3,
        )
        Path("build/alpaca.json").write_text(json.dumps(report, indent=2) + "\n")
        print(
            f"Alpaca loopback: {sum(lab.requests.values())} requests, 2 nights, 3 FITS, replay skipped, closed and parked"
        )


if __name__ == "__main__":
    demo()
