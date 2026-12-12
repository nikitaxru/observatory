"""One writer for dome USB, one coordinator for camera, mount and weather."""

import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event

from firmware.sensors import delta

from .config import validate_plan
from .imaging import readout
from .links import number, safe_weather, secured
from .ring import Check
from .sky import Sky
from .tracking import Tracker


def ascom_utc(raw):
    # ASCOM UTCDate and LastExposureStartTime are UTC even in FITS form without a Z.
    stamp = datetime.fromisoformat(raw)
    return (
        stamp.replace(tzinfo=timezone.utc)
        if stamp.tzinfo is None
        else stamp.astimezone(timezone.utc)
    )


class NoConditions(TimeoutError):
    """The weather or darkness window never permitted opening."""


class Clock:
    def utc(self):
        return datetime.now(timezone.utc)

    def seconds(self):
        return time.monotonic()

    def wait(self):
        time.sleep(0.2)


class Session:
    def __init__(self, board, devices, cfg, out, clock=None, ring=None):
        if (cfg.get("ring") is None) != (ring is None):
            raise ValueError("missing independent optical source or configuration")
        self.ring = Check(cfg["ring"], ring) if ring is not None else None
        self.position_event = None
        self.board = board
        self.telescope, self.camera, self.safety, self.weather = devices
        self.cfg = cfg
        self.tracker = Tracker(cfg)
        self.last_trip = 0
        self.sky = Sky(cfg)
        self.clock = clock or Clock()
        self.dir = Path(out)
        self.dir.mkdir(exist_ok=True, parents=True)
        self.status = {}
        self.exposing = self.active = False
        self.start = self.clock.seconds()
        self.logfile = self.dir / (uuid.uuid4().hex + ".jsonl")
        self.written = []
        self.finish_utc = self.finish_mono = None
        self.shutdown_ok = False
        self.prepared = False
        self.last_image = None

    def log(self, event, **fields):
        entry = dict(utc=self.clock.utc().isoformat(), event=event, **fields)
        with self.logfile.open("a") as f:
            f.write(json.dumps(entry, allow_nan=False) + "\n")

    def favorable(self):
        if self.safety is None:
            trip, weather_ok = self.weather.snapshot()
            if trip != self.last_trip:
                self.last_trip = trip
                return False
        else:
            weather_ok = safe_weather(self.safety, self.weather, self.cfg)
        return weather_ok and self.sky.dark(self.clock.utc(), self.cfg["sun_max"])

    def position_check(self):
        st = self.status
        pos = st.get("position", {})
        optical = None
        if self.ring is not None:
            if not pos.get("available"):
                self.board.exchange(False)
                raise RuntimeError("optical monitoring requires commissioned recovery")
            optical = self.ring.update(self.clock.seconds(), st)
            state = optical["state"]
            if state == "drift" and not pos["review"]:
                self.log("position_drift", optical=optical, status=st)
                st = self.status = self.board.exchange(False, "DRIFT")
                pos = st["position"]
            elif state == "lost":
                st = self.status = self.board.exchange(False)
                pos = st["position"]
            st["optical"] = optical
        ident = (
            st.get("self_test"),
            pos.get("source"),
            pos.get("review"),
            pos.get("checks"),
            pos.get("correction_deg"),
            optical.get("state") if optical else None,
        )
        if ident != self.position_event:
            self.position_event = ident
            self.log(
                "position",
                position=pos,
                optical=optical,
                az=st.get("az"),
                self_test=st.get("self_test"),
            )

    def ready(self):
        return not self.ring or self.status.get("optical", {}).get("state") == "ok"

    def remaining(self):
        left = self.cfg["max_session_s"] - (self.clock.seconds() - self.start)
        if self.finish_utc is not None:
            left = min(
                left,
                (self.finish_utc - self.clock.utc()).total_seconds(),
                self.finish_mono - self.clock.seconds(),
            )
        return left

    def beat(self, command=""):
        if self.remaining() <= 0:
            self.board.exchange(False)
            raise TimeoutError("observation window ended")
        good = self.favorable()
        if not good and self.active:
            self.board.exchange(False)
            raise RuntimeError("weather or dawn")
        if self.ring and (command == "OPEN" or command.startswith("AZ ")):
            if (
                not self.ready()
                or self.clock.seconds() - self.ring.valid > self.ring.cfg["timeout_s"]
            ):
                raise RuntimeError("waiting for an independent azimuth")
        self.status = self.board.exchange(good, command)
        self.position_check()
        if self.active and (not self.status["permit"] or self.status["protect"]):
            raise RuntimeError("local interlock or expired lease")
        if command:
            self.log("command", command=command, status=self.status)
        return self.status

    def until(self, test, limit):
        deadline = self.clock.seconds() + limit
        while True:
            if self.clock.seconds() > deadline:
                raise TimeoutError("device wait")
            self.clock.wait()
            self.beat()
            if test():
                return

    def check_mount(self):
        mode = self.telescope.get("alignmentmode")
        if type(mode) is not int or mode not in (0, 1):
            raise ValueError("only LX90 forks supported")
        if (
            self.telescope.get("canpark") is not True
            or self.telescope.get("canslewasync") is not True
        ):
            raise ValueError("mount must support park and async slew")
        if (
            abs(number(self.telescope.get("sitelatitude")) - self.cfg["lat"]) > 0.02
            or abs(delta(number(self.telescope.get("sitelongitude")) - self.cfg["lon"])) > 0.02
        ):
            raise ValueError("mount site mismatch")
        mount_time = ascom_utc(self.telescope.get("utcdate"))
        if abs((mount_time - self.clock.utc()).total_seconds()) > 30:
            raise ValueError("mount clock mismatch")
        self.beat()
        if self.telescope.get("slewing") is not False:
            raise RuntimeError("mount moving at startup")
        parked = self.telescope.get("atpark")
        if type(parked) is not bool:
            raise RuntimeError("mount park state unavailable")
        if parked:
            if self.telescope.get("canunpark") is not True:
                raise RuntimeError("manual unpark required")
            self.beat()
            self.telescope.put("unpark")
            self.until(
                lambda: (
                    self.telescope.get("slewing") is False and self.telescope.get("atpark") is False
                ),
                self.cfg["slew_timeout"],
            )
        tracking = self.telescope.get("tracking")
        if tracking is False and self.telescope.get("cansettracking") is True:
            self.beat()
            self.telescope.put("tracking", Tracking="true")
            self.until(lambda: self.telescope.get("tracking") is True, self.cfg["slew_timeout"])
        if self.telescope.get("atpark") is not False or self.telescope.get("tracking") is not True:
            raise RuntimeError("alignment and tracking required")
        self.beat()

    def check_camera(self):
        if self.camera.get("canabortexposure") is not True:
            raise RuntimeError("camera cannot abort an exposure")
        self.shape = (self.camera.get("numx"), self.camera.get("numy"))
        if not all(type(v) is int and v > 0 for v in self.shape):
            raise ValueError("invalid camera dimensions")
        self.camera_state(require_idle=True)
        self.beat()

    def camera_state(self, require_idle=False):
        state = self.camera.get("camerastate")
        if type(state) is not int or state not in range(5):
            raise RuntimeError("camera error or invalid state")
        if require_idle and state != 0:
            raise RuntimeError("camera not idle")

    def exposure_ready(self, target):
        if not self.follow(target):
            return False
        self.camera_state()
        ready = self.camera.get("imageready")
        if type(ready) is not bool:
            raise RuntimeError("invalid ImageReady reply")
        return ready

    def follow(self, target=None):
        if self.telescope.get("slewing") is not False:
            if self.exposing:
                raise RuntimeError("slew during exposure")
            return False
        if self.telescope.get("tracking") is not True or self.telescope.get("atpark") is not False:
            raise RuntimeError("lost telescope tracking")
        az = number(self.telescope.get("azimuth"))
        alt = number(self.telescope.get("altitude"))
        if not self.cfg["alt_min"] <= alt <= self.cfg["alt_max"]:
            raise RuntimeError("outside observable elevation")
        if target:
            _, _, h, a = self.sky.coordinates(target, self.clock.utc(), 2)
            if abs(h - alt) > self.cfg["point_tol"] or abs(delta(a - az)) > self.cfg["point_tol"]:
                if self.exposing:
                    raise RuntimeError("lost target")
                return False
        if self.status["shutter"] != "open":
            raise RuntimeError("not open")
        if self.ring and not self.status["busy"] and not self.ready():
            return False
        command = self.tracker.update(self.clock.seconds(), az, alt, self.status, self.exposing)
        if command:
            self.beat(command)
        if self.ring and not self.ready():
            return False
        return self.exposing or (not command and not self.status["busy"])

    def acquire(self, target):
        self.until(lambda: self.follow(target), self.cfg["slew_timeout"])
        self.beat()
        if self.ring and not self.ready():
            self.until(lambda: self.follow(target), self.cfg["slew_timeout"])
        if self.remaining() <= target["seconds"]:
            raise TimeoutError("exposure outside window")
        start = self.clock.utc()
        begin = self.clock.seconds()
        self.exposing = True
        self.camera.put("startexposure", Duration=target["seconds"], Light="true")
        self.log("exposure", target=target["name"])
        self.until(lambda: self.exposure_ready(target), target["seconds"] + 30)
        if self.clock.seconds() - begin + 0.05 < target["seconds"]:
            raise RuntimeError("camera returned an image too early")
        self.exposing = False
        if self.cfg.get("verify_exposure_time", True):
            actual = ascom_utc(self.camera.get("lastexposurestarttime"))
            if abs((actual - start).total_seconds()) > 2 or (
                self.last_image is not None and actual <= self.last_image
            ):
                raise RuntimeError("stale exposure or camera clock mismatch")
            self.last_image = actual
            start = actual
        self.save_frame(target, start)

    def save_frame(self, target, start):
        """Publish a completed FITS file only after the final control check."""
        path = self.dir / (uuid.uuid4().hex + ".fits")
        partial = path.with_suffix(".part")
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="readout")
        cancel = Event()
        work = None
        try:
            work = worker.submit(
                readout,
                self.camera,
                self.shape,
                partial,
                target.copy(),
                start,
                self.status["az"],
                self.cfg.get("simulate", False),
                cancel,
            )

            # The only writer to the serial port stays on this thread. Never
            # acknowledge the image if the watchdog, weather or tracking failed.
            def finished():
                self.follow(target)
                # Give the IO worker a scheduling point even with a virtual clock.
                done, _ = wait([work], timeout=0.01)
                return bool(done) and self.ready()

            self.until(finished, 90)
            work.result()
            self.beat()
            if self.ring and not self.ready():
                self.until(self.ready, self.cfg["slew_timeout"])
            partial.replace(path)
        except BaseException:
            # Do not wait for I/O before closing. The writer may still hold the file.
            cancel.set()
            if work is not None:
                work.add_done_callback(lambda _: partial.unlink(missing_ok=True))
            raise
        finally:
            worker.shutdown(wait=False, cancel_futures=True)
        self.written.append(path)
        self.log("saved", file=path.name)

    def observe(self, plan, end=None):
        try:
            validate_plan(plan)
            if end is not None:
                self.finish_utc = end
                self.finish_mono = self.clock.seconds() + (end - self.clock.utc()).total_seconds()
            for device in ((self.safety, self.weather) if self.safety else ()) + (
                self.telescope,
                self.camera,
            ):
                if device.get("connected") is not True:
                    raise RuntimeError("device offline")
            wait_until = self.clock.seconds() + self.cfg["wait_s"]
            while True:
                if self.remaining() <= 0.25 or self.clock.seconds() >= wait_until:
                    if (
                        self.status.get("position", {}).get("review")
                        or self.status.get("busy")
                        or not self.ready()
                    ):
                        raise RuntimeError("unresolved position or interlock")
                    raise NoConditions("no observing conditions")
                self.clock.wait()
                self.beat()
                if self.ready() and self.status["permit"] and not self.status["busy"]:
                    break
            self.active = True
            self.check_camera()
            system = self.telescope.get("equatorialsystem")
            if type(system) is not int or system not in (1, 2):
                raise ValueError("unknown mount equinox")
            for target in plan:
                now = self.clock.utc()
                end = now + timedelta(
                    seconds=target["seconds"] * target["frames"] + self.cfg["slew_timeout"]
                )
                ra, dec, alt, _ = self.sky.coordinates(target, now, system)
                end_alt = self.sky.coordinates(target, end, system)[2]
                if not all(
                    self.cfg["alt_min"] <= a <= self.cfg["alt_max"] for a in [alt, end_alt]
                ) or not self.sky.dark(end, self.cfg["sun_max"]):
                    self.log("skipped", target=target["name"])
                    continue
                if target["seconds"] * target["frames"] >= self.remaining():
                    self.log("skipped", target=target["name"], reason="outside window")
                    continue
                if not self.prepared:
                    self.check_mount()
                    self.prepared = True
                self.beat()
                if self.status["shutter"] != "open":
                    if self.ring and not self.ready():
                        self.until(self.ready, self.cfg["slew_timeout"])
                    self.beat("OPEN")
                    self.until(
                        lambda: not self.status["busy"] and self.status["shutter"] == "open", 260
                    )
                self.beat()
                # Opening and unparking take real time. Re-evaluate just before motion.
                ra, dec, alt, _ = self.sky.coordinates(target, self.clock.utc(), system)
                if not self.cfg["alt_min"] <= alt <= self.cfg["alt_max"]:
                    self.log("skipped", target=target["name"], reason="outside elevation")
                    continue
                self.telescope.put("slewtocoordinatesasync", RightAscension=ra, Declination=dec)
                self.log("slew", ra=ra, dec=dec)
                for _ in range(target["frames"]):
                    self.acquire(target)
        finally:
            self.shutdown()
        return self.written

    def shutdown(self):
        """Verify enclosure and mount independently. Never retry a lost motion PUT."""
        self.active = False
        self.shutdown_ok = False
        deadline = self.clock.seconds() + self.cfg["shutdown_s"]
        errors = []

        def record(event, **fields):
            # Audit failure must not interrupt verification of either device.
            try:
                self.log(event, **fields)
            except OSError as exc:
                reason = "log: " + str(exc)
                if reason not in errors:
                    errors.append(reason)

        try:
            self.board.exchange(False, "CLOSE")
        except Exception as exc:
            errors.append("close: " + str(exc))
        if self.exposing:
            try:
                self.camera.put("abortexposure")
                self.camera_state(require_idle=True)
                self.exposing = False
            except Exception as exc:
                errors.append("abort camera: " + str(exc))

        closed = parked = False
        abort_sent = park_sent = False
        settled = 0
        mount_error = dome_error = ""
        while self.clock.seconds() < deadline:
            try:
                moving = self.telescope.get("slewing")
                if type(moving) is not bool:
                    raise ValueError("invalid Slewing reply")
                at_park = self.telescope.get("atpark") if not moving else None
                if not moving and type(at_park) is not bool:
                    raise ValueError("invalid AtPark reply")
                if moving and not (abort_sent or park_sent):
                    abort_sent = True
                    self.telescope.put("abortslew")
                elif not moving and not at_park and not park_sent:
                    park_sent = True
                    self.telescope.put("park")
                settled = settled + 1 if at_park is True and not moving else 0
                parked = settled >= 2
                mount_error = ""
            except Exception as exc:
                settled = 0
                parked = False
                if not mount_error:
                    record("mount_shutdown_problem", reason=str(exc))
                mount_error = str(exc)
            # Recheck the physical latch *after* the potentially slow mount calls.
            try:
                self.status = self.board.exchange(False)
                closed = secured(self.status)
                dome_error = ""
            except Exception as exc:
                closed = False
                dome_error = str(exc)
            if closed and parked:
                if self.clock.seconds() > deadline:
                    errors.append("shutdown confirmation overdue")
                break
            self.clock.wait()
        if dome_error:
            errors.append("dome: " + dome_error)
        if mount_error:
            errors.append("mount: " + mount_error)
        record("shutdown", closed=closed, parked=parked, errors=errors)
        if not (closed and parked) or errors:
            raise RuntimeError(f"closure={closed}, park={parked}, errors={errors}")
        self.shutdown_ok = True
