"""One writer for the dome link, one coordinator for camera, mount and weather."""

import json
import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

from firmware.sensors import delta

from .config import validate_plan
from .imaging import readout
from .links import Rejected, number
from .ring import Check
from .sky import Sky, pointing_error, slit
from .standby import DomeStop, MountStop
from .tracking import Tracker

LINK_S = 0.5  # a reply token lives 1.5 s, a device request takes up to 0.65 s of it
MOVE_S = 260  # a search of a whole turn or a full stroke of the shutter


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


class ConditionsChanged(RuntimeError):
    """Valid measurements ended this window. Hardware and telemetry faults are separate."""


class Clock:
    def utc(self):
        return datetime.now(timezone.utc)

    def seconds(self):
        return time.monotonic()

    def wait(self):
        time.sleep(0.2)


class Session:
    def __init__(self, board, devices, cfg, out, clock=None, ring=None, audiostar=None, stop=None):
        if (cfg.get("ring") is None) != (ring is None):
            raise ValueError("missing independent optical source or configuration")
        self.ring = Check(cfg["ring"], ring) if ring is not None else None
        self.position_event = None
        self.board = board
        self.telescope, self.camera, self.weather = devices
        if (cfg.get("audiostar") is None) != (audiostar is None) or (
            audiostar and audiostar.telescope is not self.telescope
        ):
            raise ValueError("inconsistent AudioStar configuration")
        self.audiostar = audiostar
        self.slew_started = None
        self.cfg = cfg
        self.tracker = Tracker(cfg)
        self.last_trip = 0
        self.sky = Sky(cfg)
        self.clock = clock or Clock()
        self.stop = stop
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
        self.closing = None
        self.close_due = False
        self.outside = False
        self.heard = -math.inf
        for device in (self.telescope, self.camera):
            if device is not None:
                device.before = self.keep_link

    def log(self, event, **fields):
        entry = dict(utc=self.clock.utc().isoformat(), event=event, **fields)
        with self.logfile.open("a") as f:
            f.write(json.dumps(entry, allow_nan=False) + "\n")

    def exchange(self, good, command=""):
        self.status = self.board.exchange(good, command)
        self.heard = self.clock.seconds()
        return self.status

    def keep_link(self):
        """Called before every device request, so that slow devices never outlast the token."""
        if self.board is None or self.clock.seconds() - self.heard < LINK_S:
            return
        if self.closing is None:
            self.beat()
        else:
            self.check_closing()

    def check_closing(self):
        self.closing.poll()
        self.status = self.closing.status
        self.heard = self.clock.seconds()

    def conditions(self):
        sample = self.weather.snapshot(self.last_trip)
        self.last_trip = sample.trip
        if sample.fault:
            return RuntimeError("weather telemetry: " + sample.fault)
        if sample.exceeded:
            return ConditionsChanged("weather limit: " + ", ".join(sample.exceeded))
        if not self.sky.dark(self.clock.utc(), self.cfg["sun_max"]):
            return ConditionsChanged("sun above observing limit")
        return None

    def position_check(self):
        st = self.status
        pos = st.get("position", {})
        optical = None
        if self.ring is not None:
            if not pos.get("available"):
                self.exchange(False)
                raise RuntimeError("optical monitoring requires commissioned recovery")
            optical = self.ring.update(self.clock.seconds(), st)
            state = optical["state"]
            if state == "drift" and not pos["review"]:
                self.log("position_drift", optical=optical, status=st)
                st = self.exchange(False, "DRIFT")
                pos = st["position"]
            elif state == "lost":
                st = self.exchange(False)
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
        if self.stop is not None:
            self.stop.check()
        if self.remaining() <= 0:
            self.exchange(False)
            raise TimeoutError("observation window ended")
        problem = self.conditions()
        if problem is not None and self.active:
            self.exchange(False)
            raise problem
        if self.ring and (command == "OPEN" or command.startswith("AZ ")):
            if (
                not self.ready()
                or self.clock.seconds() - self.ring.valid > self.ring.cfg["timeout_s"]
            ):
                raise RuntimeError("waiting for an independent azimuth")
        # STOP also drops the close the controller owes to rain or to a lost link.
        self.close_due |= command == "STOP"
        self.exchange(problem is None, command)
        self.resume_close()
        self.position_check()
        if self.active and (not self.status["permit"] or self.status["protect"]):
            raise RuntimeError("local interlock or expired lease")
        if command:
            self.log("command", command=command, status=self.status)
        return self.status

    def resume_close(self):
        """After STOP without a permit. A lost reply to either leaves the close due."""
        if self.close_due and not self.status["permit"]:
            try:
                self.exchange(False, "CLOSE")
            except RuntimeError:
                self.close_due = False
                raise
        self.close_due = False

    def order(self, command):
        """True once accepted. A hot bridge or a search for HOME only puts the order off."""
        try:
            self.beat(command)
        except Rejected as exc:
            if exc.reason not in ("thermal", "recheck", "busy"):
                raise
            return False
        return True

    def move(self, command, done):
        deadline = self.clock.seconds() + MOVE_S
        while not self.order(command):
            if self.clock.seconds() > deadline:
                raise TimeoutError(command + " put off for too long")
            self.clock.wait()
        self.until(done, deadline - self.clock.seconds())

    def until(self, test, limit):
        deadline = self.clock.seconds() + limit
        while True:
            if self.clock.seconds() > deadline:
                raise TimeoutError("device wait")
            self.clock.wait()
            self.beat()
            if test():
                return

    def check_site(self):
        mode = self.telescope.get("alignmentmode")
        if type(mode) is not int or mode not in (0, 1):
            raise ValueError("only LX90 forks supported")
        if self.audiostar:
            self.audiostar.capabilities()
            system = self.telescope.get("equatorialsystem")
            if type(system) is not int or system != 1:
                raise ValueError("AudioStar requires topocentric coordinates")
            if mode != int(self.audiostar.mode == "P"):
                raise ValueError("AudioStar mount type mismatch")
        if (
            abs(number(self.telescope.get("sitelatitude")) - self.cfg["lat"]) > 0.02
            or abs(delta(number(self.telescope.get("sitelongitude")) - self.cfg["lon"])) > 0.02
        ):
            raise ValueError("mount site mismatch")
        mount_time = ascom_utc(self.telescope.get("utcdate"))
        if abs((mount_time - self.clock.utc()).total_seconds()) > 30:
            raise ValueError("mount clock mismatch")

    def check_mount(self):
        self.check_site()
        if not self.audiostar and self.telescope.get("canpark") is not True:
            raise ValueError("mount must support park")
        if self.telescope.get("canslewasync") is not True:
            raise ValueError("mount must support async slew")
        self.beat()
        if self.telescope.get("slewing") is not False:
            raise RuntimeError("mount moving at startup")
        parked = self.telescope.get("atpark")
        if type(parked) is not bool:
            raise RuntimeError("mount park state unavailable")
        if parked:
            if self.audiostar or self.telescope.get("canunpark") is not True:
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
        if self.audiostar and self.audiostar.can_resume and tracking is not False:
            raise RuntimeError("AudioStar left standby without a resume command")
        if tracking is False and self.telescope.get("cansettracking") is True:
            self.beat()
            if self.audiostar:
                self.audiostar.resume()
            else:
                self.telescope.put("tracking", Tracking="true")
            self.until(lambda: self.telescope.get("tracking") is True, self.cfg["slew_timeout"])
        if self.telescope.get("atpark") is not False or self.telescope.get("tracking") is not True:
            raise RuntimeError("alignment and tracking required")
        if self.audiostar:
            self.audiostar.verify(True)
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
        return state

    def exposure_ready(self, target):
        if not self.follow(target):
            return False
        self.camera_state()
        ready = self.camera.get("imageready")
        if type(ready) is not bool:
            raise RuntimeError("invalid ImageReady reply")
        return ready

    def moving(self):
        moving = self.telescope.get("slewing")
        if type(moving) is not bool:
            raise RuntimeError("invalid mount motion status")
        if moving:
            if self.exposing:
                raise RuntimeError("slew during exposure")
            now = self.clock.seconds()
            if self.slew_started is None:
                self.slew_started = now
                self.tracker = Tracker(self.cfg)
            if now - self.slew_started >= self.cfg["slew_timeout"]:
                raise TimeoutError("mount did not finish slewing")
            if self.status.get("mode") == "rotate" and not self.status.get("protect"):
                self.beat("STOP")
        return moving

    def pointing(self):
        if self.moving():
            return None
        if self.telescope.get("atpark") is not False:
            raise RuntimeError("lost telescope tracking")
        if self.audiostar:
            self.audiostar.verify(True)
            # Meade Generic computes each horizontal property separately using
            # several serial requests. Use one RA/Dec pair and one timestamp.
            az, alt = self.sky.topocentric(
                self.telescope.get("rightascension"),
                self.telescope.get("declination"),
                self.clock.utc(),
            )
        else:
            if self.telescope.get("tracking") is not True:
                raise RuntimeError("lost telescope tracking")
            az = number(self.telescope.get("azimuth"))
            alt = number(self.telescope.get("altitude"))
        # An independent client (e.g. Stellarium) can start a GoTo between reads.
        if self.moving():
            return None
        self.slew_started = None
        return az, alt

    def reachable(self, alt):
        """An external client may point anywhere. Journal each excursion once."""
        inside = self.cfg["alt_min"] <= alt <= self.cfg["alt_max"]
        if not inside and not self.outside:
            self.log("outside_elevation", alt=alt)
        self.outside = not inside
        return inside

    def follow(self, target=None):
        position = self.pointing()
        if position is None:
            return False
        az, alt = position
        if not self.reachable(alt):
            if target:
                raise RuntimeError("outside observable elevation")
            return False
        if target:
            _, _, h, a = self.sky.coordinates(target, self.clock.utc(), 2)
            if not pointing_error(az, alt, a, h) <= self.cfg["point_tol"]:
                if self.exposing:
                    raise RuntimeError("lost target")
                return False
        if self.status["shutter"] != "open":
            raise RuntimeError("not open")
        if self.status["az"] is None:
            # Turned by hand. The controller has to find HOME before it takes an azimuth.
            if self.exposing:
                raise RuntimeError("dome azimuth lost during exposure")
            if not self.status["busy"]:
                self.order("HOME")
            return False
        if self.ring and not self.status["busy"] and not self.ready():
            return False
        command = self.tracker.update(self.clock.seconds(), az, alt, self.status, self.exposing)
        if command:
            self.order(command)
        if self.ring and not self.ready():
            return False
        return self.exposing or (not command and not self.status["busy"])

    def observable(self, target, frames, *, before_slew=False):
        duration = target["seconds"] * (frames if before_slew else 1)
        remaining = self.remaining()
        if duration >= remaining:
            reason = "outside window"
        else:
            if before_slew:
                duration = min(remaining, duration + self.cfg["slew_timeout"])
            reason = self.sky.obstruction(target, self.clock.utc(), duration, self.cfg)
        if reason:
            self.log("skipped", target=target["name"], reason=reason, frames=frames)
            return False
        return True

    def acquire(self, target, frames_left):
        self.until(lambda: self.follow(target), self.cfg["slew_timeout"])
        self.beat()
        if self.ring and not self.ready():
            self.until(lambda: self.follow(target), self.cfg["slew_timeout"])
        # Slew, dome motion and previous readouts can shift the next exposure.
        if not self.observable(target, frames_left):
            return False
        self.beat()
        if not self.ready():
            raise RuntimeError("lost independent azimuth before exposure")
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
        return True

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
        except BaseException as exc:
            # Do not wait for I/O before closing. The writer may still hold the file.
            if work is not None:
                done = work.done()
                cancel.set()
                if done:
                    partial.unlink(missing_ok=True)
                else:
                    work.add_done_callback(lambda _: partial.unlink(missing_ok=True))
                if isinstance(exc, ConditionsChanged) and (
                    not done or work.exception() is not None
                ):
                    raise RuntimeError(f"{exc}, unresolved camera readout") from exc
            raise
        finally:
            worker.shutdown(wait=False, cancel_futures=True)
        self.written.append(path)
        self.log("saved", file=path.name)

    def wait_conditions(self):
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

    def open_shutter(self):
        if self.status["shutter"] != "open":
            if self.ring and not self.ready():
                self.until(self.ready, self.cfg["slew_timeout"])

            def opening():
                if self.telescope.get("connected") is not True:
                    raise RuntimeError("telescope offline while opening")
                if self.audiostar:
                    self.audiostar.verify(True)
                return not self.status["busy"] and self.status["shutter"] == "open"

            if not self.status["home"]:
                self.move("HOME", lambda: not self.status["busy"] and self.status["home"])
            self.move("OPEN", opening)

    def follow_external(self):
        """Stellarium owns GoTo. The host controls the slit and end-of-session shutdown."""
        try:
            if self.telescope.get("connected") is not True:
                raise RuntimeError("telescope offline")
            if not self.audiostar and self.telescope.get("canpark") is not True:
                raise RuntimeError("cannot park telescope")
            self.wait_conditions()
            self.check_site()
            self.beat()

            # No automatic unpark, tracking enable or telescope slew in this mode.
            def pointing_ready():
                position = self.pointing()
                if position is None or not self.reachable(position[1]):
                    return False
                slit(*position, self.cfg)
                return True

            self.until(pointing_ready, self.remaining())
            self.open_shutter()
            while self.remaining() > 0.25:
                self.clock.wait()
                self.beat()
                self.follow()
        finally:
            self.shutdown()

    def observe(self, plan, end=None):
        try:
            validate_plan(plan)
            if end is not None:
                self.finish_utc = end
                self.finish_mono = self.clock.seconds() + (end - self.clock.utc()).total_seconds()
            for device in (self.telescope, self.camera):
                if device.get("connected") is not True:
                    raise RuntimeError("device offline")
            self.wait_conditions()
            self.check_camera()
            system = self.telescope.get("equatorialsystem")
            if type(system) is not int or system not in (1, 2):
                raise ValueError("unknown mount equinox")
            for target in plan:
                self.beat()
                if not self.observable(target, target["frames"], before_slew=True):
                    continue
                if not self.prepared:
                    self.check_mount()
                    self.prepared = True
                self.beat()
                self.open_shutter()
                self.beat()
                # Opening and unparking take real time. Re-evaluate just before motion.
                if not self.observable(target, target["frames"], before_slew=True):
                    continue
                ra, dec, _, _ = self.sky.coordinates(target, self.clock.utc(), system)
                self.beat()
                if self.audiostar:
                    self.audiostar.verify(True)
                self.telescope.put("slewtocoordinatesasync", RightAscension=ra, Declination=dec)
                self.log("slew", ra=ra, dec=dec)
                for left in range(target["frames"], 0, -1):
                    if not self.acquire(target, left):
                        break
        finally:
            self.shutdown()
        return self.written

    def at_rest(self):
        if self.telescope.get("slewing") is not False:
            return False
        if self.audiostar:
            return self.audiostar.can_resume and self.audiostar.resting()
        return self.telescope.get("atpark") is True

    def stop_camera(self, interrupted):
        if interrupted:
            # A new process has no exposure flag. Never send AbortExposure
            # during download, or before verifying the camera can abort.
            if self.camera.get("connected") is not True:
                raise RuntimeError("camera offline")
            if self.camera_state() not in (1, 2):
                return
            if self.camera.get("canabortexposure") is not True:
                raise RuntimeError("cannot abort exposure")
        elif not self.exposing:
            return
        self.camera.put("abortexposure")
        self.camera_state(require_idle=True)
        self.exposing = False

    def close_dome(self):
        """The end of a service whose telescope belongs to another program."""
        self.active = False
        self.closing = DomeStop(self.board)
        self.closing.wait(self.clock, self.clock.seconds() + self.cfg["shutdown_s"])
        self.shutdown_ok = self.closing.closed
        self.log(
            "shutdown",
            closed=self.closing.closed,
            restarted=self.closing.restarted,
            errors=[self.closing.error] if self.closing.error else [],
        )
        if not self.shutdown_ok:
            raise RuntimeError(f"closure=False, error={self.closing.error or 'time is up'}")

    def shutdown(self, *, require_resume=False, interrupted=False):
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

        if self.board is None:
            errors.append("dome controller unavailable")
        else:
            self.closing = DomeStop(self.board)
            self.check_closing()
        mount = MountStop(self.telescope, self.audiostar, interrupted=interrupted)
        blocked = False
        if require_resume:
            try:
                mount.check_schedule()
            except Exception as exc:
                blocked = True
                errors.append(f"{exc}, mount untouched, check tracking manually")
        try:
            self.stop_camera(interrupted)
        except Exception as exc:
            errors.append("abort camera: " + str(exc))

        closed = False
        resting = False
        settled = 0
        mount_error = dome_error = ""
        camera_idle = not interrupted
        while self.clock.seconds() < deadline:
            try:
                ready = not blocked and mount.poll()
                settled = settled + 1 if ready else 0
                resting = settled >= 2
                mount_error = ""
            except Exception as exc:
                settled = 0
                resting = False
                if not mount_error:
                    record("mount_shutdown_problem", reason=str(exc))
                mount_error = str(exc)
            if interrupted and camera_idle is not None and (not camera_idle or resting):
                try:
                    camera_idle = self.camera_state() == 0
                except Exception as exc:
                    errors.append("camera state: " + str(exc))
                    # Do not keep querying a broken device at the expense of CLOSE.
                    camera_idle = None
            # Check the physical latch after all potentially slow network calls.
            if self.board is not None:
                self.check_closing()
                closed = self.closing.closed or require_resume and self.closing.unpowered
                if self.closing.error not in ("", dome_error):
                    record("dome_shutdown_problem", reason=self.closing.error)
                dome_error = self.closing.error
            if (closed or self.board is None) and (resting or blocked) and camera_idle is not False:
                if self.clock.seconds() > deadline:
                    errors.append("shutdown confirmation overdue")
                break
            self.clock.wait()
        if dome_error and not closed:
            errors.append("dome: " + dome_error)
        if mount_error:
            errors.append("mount: " + mount_error)
        if mount.stop_error:
            errors.append(mount.stop_error)
        if camera_idle is False:
            errors.append("camera not idle at shutdown deadline")
        state = "stopped" if interrupted else "tracking_off" if self.audiostar else "park"
        record(
            "shutdown",
            closed=self.closing is not None and self.closing.closed,
            restarted=self.closing is not None and self.closing.restarted,
            camera_idle=camera_idle if interrupted else None,
            parked=resting and mount.parked,
            tracking_off=resting if self.audiostar or interrupted and not mount.parked else None,
            errors=errors,
        )
        self.shutdown_ok = closed and resting and not errors
        mount.finish(self.shutdown_ok)
        if not self.shutdown_ok:
            raise RuntimeError(f"closure={closed}, {state}={resting}, errors={errors}")
