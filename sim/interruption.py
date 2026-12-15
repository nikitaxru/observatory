"""Kill a scheduler mid-exposure. Keep the virtual dome and both Alpaca devices alive."""

import json
import multiprocessing
import tempfile
from contextlib import ExitStack
from pathlib import Path

from host import program
from host.audiostar import AudioStar
from host.links import Alpaca, Board, secured
from host.session import Session

from .audiostar import PROFILE, AudioStarLab
from .network_demo import loopback
from .simulator import EmulatedPort


class RemoteLab:
    """Only the virtual clock, weather and simulated USB wire cross the pipe."""

    def __init__(self, pipe):
        self.pipe = pipe
        self.wait()

    def request(self, value):
        self.pipe.send(value)
        answer, self.time, self.stamp = self.pipe.recv()
        return answer

    def wait(self):
        self.request("wait")

    def seconds(self):
        return self.time

    def utc(self):
        return self.stamp

    def snapshot(self, trip):
        return self.request(("weather", trip))

    def write(self, data):
        self.reply = self.request(data)
        return len(data)

    def read_until(self, size):
        return self.reply[:size]


def worker(pipe, plan, root, cfg):
    clock = RemoteLab(pipe)
    board = Board(clock)
    scope, camera = Alpaca(cfg["telescope"]), Alpaca(cfg["camera"])
    audio = AudioStar.for_site(scope, cfg)
    stop = program.Stop()

    def factory():
        return Session(
            board, (scope, camera, None, clock), cfg, root, clock, audiostar=audio, stop=stop
        )

    with program.owner(root), ExitStack() as stack:
        stop.install(stack)
        try:
            program.run(plan, root, factory, lambda _: clock.wait())
        except InterruptedError:
            assert stop.requested
            pipe.send("stopped")


def interrupt(lab, plan, root, cfg, graceful):
    ctx = multiprocessing.get_context("spawn")
    peer, child = ctx.Pipe()
    proc = ctx.Process(target=worker, args=(child, plan, root, cfg))
    wire = EmulatedPort(lab.plant)
    stopping = False
    with peer, child:
        proc.start()
        child.close()
        try:
            for _ in range(2000):
                if not peer.poll(15):
                    raise TimeoutError("scheduler did not request the next sample")
                message = peer.recv()
                if message == "stopped":
                    proc.join(5)
                    assert stopping and proc.exitcode == 0
                    return
                if not stopping and "startexposure" in lab.commands:
                    assert lab.get("camerastate") == 2 and lab.get("tracking")
                    assert lab.plant.c.shutter == "open" and not lab.plant.c.home
                    if not graceful:
                        proc.kill()
                        proc.join(5)
                        assert proc.exitcode and proc.exitcode < 0
                        return
                    proc.terminate()
                    stopping = True
                if message == "wait":
                    result = lab.wait()
                elif isinstance(message, bytes):
                    wire.write(message)
                    result = wire.read_until(2048)
                else:
                    kind, trip = message
                    assert kind == "weather"
                    result = lab.weather.snapshot(trip)
                peer.send((result, lab.seconds(), lab.utc()))
            raise TimeoutError("no exposure")
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join(5)
            proc.close()


def scenario(downtime_ms):
    plan = json.loads(Path("examples/program.example.json").read_text())
    plan[0]["targets"][0].update(seconds=120, frames=1)
    lab = AudioStarLab()
    with tempfile.TemporaryDirectory() as root, loopback(lab, root, {"audiostar": PROFILE}) as make:
        s = make()
        cfg = dict(s.cfg, telescope=s.telescope.url, camera=s.camera.url, usb="virtual-board")
        graceful = downtime_ms is None
        interrupt(lab, plan, root, cfg, graceful)
        record = next((Path(root) / "windows").glob("*.json"))
        before = lab.commands.index("startexposure") + 1
        closed = None
        if not graceful:
            lab.plant.advance(downtime_ms, None)
            assert json.loads(record.read_text())["state"] == "running"
            assert lab.get("tracking") and lab.get("camerastate") == 2
            closed = secured(lab.plant.c.snapshot())
            assert closed == (downtime_ms == 45000)

        def reconnect():
            # New USB session and fresh Meade driver state. The broker is unavailable.
            board = Board(EmulatedPort(lab.plant))
            scope, camera = Alpaca(cfg["telescope"]), Alpaca(cfg["camera"])
            return Session(
                board,
                (scope, camera, None, None),
                cfg,
                root,
                lab,
                audiostar=AudioStar.for_site(scope, cfg),
            )

        with program.owner(root):
            for attempt in (1, 2):
                try:
                    program.startup(plan, root, cfg, lab, reconnect)
                except RuntimeError as exc:
                    expected = (
                        "interrupted observation stopped"
                        if not graceful and attempt == 1
                        else "inspect interrupted"
                    )
                    if expected not in str(exc):
                        raise
                else:
                    raise AssertionError("interrupted window allowed a restart")
        final = json.loads(record.read_text())
        assert final["state"] == ("failed" if graceful else "interrupted") and final["shutdown_ok"]
        assert lab.commands[before:] == ["abortexposure", "tracking"]
        assert not lab.get("tracking") and lab.get("camerastate") == 0
        assert secured(lab.plant.c.snapshot())
        assert lab.commands.count("startexposure") == 1
        assert not list(Path(root).glob("*.fits")) and not list(Path(root).glob("*.part"))
        return dict(
            signal="SIGTERM" if graceful else "SIGKILL",
            downtime_ms=downtime_ms,
            closed_before_restart=closed,
            camera_idle=True,
            tracking=False,
            closed=True,
            state=final["state"],
            stop_commands=lab.commands[before:],
            exposures=1,
            restart_blocked=True,
        )


if __name__ == "__main__":
    results = [scenario(ms) for ms in (None, 1000, 45000)]
    Path("build/interruption.json").write_text(
        json.dumps(dict(simulation=True, scenarios=results), indent=2) + "\n"
    )
    print(
        "Scheduler killed during exposure, both restarts stopped the mount and camera, closed, no replay"
    )
