"""One attempt to stop a telescope. The dome closes independently and asks until confirmed."""

import time
from datetime import datetime, timezone

from .links import Rejected, secured, unpowered


class Clock:
    def utc(self):
        return datetime.now(timezone.utc)

    def seconds(self):
        return time.monotonic()

    def wait(self):
        time.sleep(0.2)


class DomeStop:
    """CLOSE until confirmed. A lost session is replaced, a latched fault gets one restart."""

    def __init__(self, board):
        self.board = board
        self.status = {}
        self.asked = self.restarted = self.done = False
        self.closed = self.unpowered = False
        self.error = ""

    def poll(self):
        """Take one fresh sample. A dome problem must not hold up the telescope or the camera."""
        self.closed = self.unpowered = False
        try:
            self.step()
            self.error = ""
        except Exception as exc:
            self.error = str(exc)

    def wait(self, clock, deadline):
        while not self.closed and clock.seconds() < deadline:
            self.poll()
            clock.wait()

    def step(self):
        if not self.board.live:
            self.asked = False
            self.board.reconnect()
        command = "" if self.asked else "CLOSE"
        self.status = self.board.request(False, command)
        fault = self.status["fault"]
        if fault:
            if not self.restarted:
                self.restarted = True  # also when the reply is lost
                self.restarted = self.board.request(False, "RESTART")["reply"] == "ok"
                self.board.live = not self.restarted
            raise RuntimeError("controller: " + fault)
        self.unpowered = unpowered(self.status)
        if command and self.status["reply"] != "ok":
            raise Rejected(command, self.status["reply"])
        self.closed = secured(self.status)
        self.done |= self.closed
        # A hand on the selector ends a close. Until one is confirmed, ask for it again.
        self.asked = self.done or self.status["busy"]


class MountStop:
    def __init__(self, telescope, audiostar, *, interrupted=False):
        self.telescope = telescope
        self.audio = audiostar
        self.interrupted = interrupted
        self.parked = False
        self.abort_sent = False
        self.stop_sent = False
        self.stop_error = None

    def check_schedule(self):
        # A Park that requires a manual restart would strand the telescope before
        # the first window. Only the explicitly commissioned profile avoids Park.
        if self.audio:
            self.audio.capabilities()
            if not self.audio.can_resume:
                if self.telescope.get("tracking") is not True:
                    raise RuntimeError("AudioStar: no verified standby in this process")
                self.audio.verify(True)
        else:
            if self.telescope.get("canunpark") is not True:
                raise RuntimeError("manual unpark required")
            if self.telescope.get("canpark") is not True:
                raise RuntimeError("automatic parking unavailable")

    def poll(self):
        """Return one fresh rest sample. Set sent flags before a possibly lost ACK."""
        if self.interrupted and self.telescope.get("connected") is not True:
            raise RuntimeError("mount offline during recovery")
        moving = self.telescope.get("slewing")
        if type(moving) is not bool:
            raise ValueError("invalid Slewing reply")
        if moving:
            if not (self.abort_sent or self.stop_sent):
                self.abort_sent = True
                self.telescope.put("abortslew")
            return False

        parked = self.telescope.get("atpark")
        if type(parked) is not bool:
            raise ValueError("invalid AtPark reply")
        self.parked = parked
        if not self.audio and not self.interrupted:
            if not parked and not self.stop_sent:
                self.stop_sent = True
                self.telescope.put("park")
            return parked

        if parked:
            if not self.audio:
                return True
            raise RuntimeError("AudioStar parked, manual unpark required")
        tracking = self.telescope.get("tracking")
        if type(tracking) is not bool:
            raise ValueError("invalid Tracking reply")
        if not tracking:
            if self.audio:
                self.audio.verify(False)
            return True
        if not self.stop_sent:
            self.stop_sent = True
            try:
                if self.audio:
                    self.audio.stop()
                elif self.telescope.get("cansettracking") is True:
                    self.telescope.put("tracking", Tracking="false")
                else:
                    raise RuntimeError("cannot stop tracking without a new slew")
            except Exception as exc:
                # An observed stop alone cannot prove the driver saved the mode.
                self.stop_error = "tracking stop: " + str(exc)
        return False

    def finish(self, confirmed):
        if self.audio:
            self.audio.can_resume = (
                not self.interrupted and confirmed and (self.stop_sent or self.audio.can_resume)
            )
