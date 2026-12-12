"""One attempt to stop a telescope. The dome must keep closing independently."""


class MountStop:
    def __init__(self, telescope, audiostar):
        self.telescope = telescope
        self.audio = audiostar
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
        if not self.audio:
            if not parked and not self.stop_sent:
                self.stop_sent = True
                self.telescope.put("park")
            return parked

        if parked:
            raise RuntimeError("AudioStar parked, manual unpark required")
        tracking = self.telescope.get("tracking")
        if type(tracking) is not bool:
            raise ValueError("invalid Tracking reply")
        if not tracking:
            self.audio.verify(False)
            return True
        if not self.stop_sent:
            self.stop_sent = True
            try:
                self.audio.stop()
            except Exception as exc:
                # An observed stop alone cannot prove the driver saved the mode.
                self.stop_error = "tracking stop: " + str(exc)
        return False

    def finish(self, confirmed):
        if self.audio:
            self.audio.can_resume = confirmed and (self.stop_sent or self.audio.can_resume)
