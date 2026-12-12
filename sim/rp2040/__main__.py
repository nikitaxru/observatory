"""Run the production and test firmware under the official MicroPython RP2 interpreter."""

import csv
import json
import select
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from factory import service as factory_service
from factory.runner import Link
from factory.spec import Vector, supply_errors
from factory.spec import diagnose as check_vector
from firmware.restart import MAGIC
from firmware.sensors import delta
from firmware.wire import ABORT, decode, frame
from host.encoder import capture, diagnose
from host.links import Board, secured
from sim.recovery import SEARCH

from .images import OUT, flash, prepare


class Port:
    """A pySerial-shaped connection to the virtual USB endpoint, in virtual time."""

    def __init__(self, process):
        self.process = process
        self.timeout = 1
        self.delay = 0
        self.event = ""
        self.samples = []
        self.buffered = None

    def write(self, data):
        cmd = dict(data=data.decode(), delay=self.delay, event=self.event)
        self.process.stdin.write(json.dumps(cmd) + "\n")
        self.process.stdin.flush()
        self.delay = 180
        self.event = ""
        return len(data)

    def receive(self):
        if not select.select([self.process.stdout], [], [], 90)[0]:
            raise TimeoutError("virtual Pico stalled")
        line = self.process.stdout.readline()
        if not line:
            raise OSError("virtual Pico exited")
        return json.loads(line)

    def read_until(self, size):
        if self.buffered is not None:
            line, self.buffered = self.buffered, None
            return line[:size]
        state = self.receive()
        self.samples.append(state)
        if state["latency"] > self.timeout * 1000:
            raise TimeoutError(f"USB response took {state['latency']} ms")
        return state["line"].encode()[:size]

    readline = read_until

    def hang(self):
        self.event = "hang"
        self.write(b"")
        return self.receive()

    def metrics(self):
        first, *later = self.samples
        last = self.samples[-1]
        return dict(
            exchanges=len(self.samples),
            startup_ms=round(first["latency"], 2),
            reply_max_ms=round(max((s["latency"] for s in later), default=0), 2),
            sample_gap_max_ms=round(last["maxGap"], 2),
            adc_cycles=last["samples"],
            drive_ms=last["driveMs"],
        )


@contextmanager
def pico(role="station", **initial):
    with tempfile.TemporaryDirectory() as directory:
        image = Path(directory) / "littlefs.img"
        flash(image, role, lan=initial.get("lan", False))
        args = ["node", "sim/rp2040/pico.mjs", str(image), role, json.dumps(initial)]
        with subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as proc:
            try:
                yield Port(proc)
            except BaseException:
                proc.kill()
                raise
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if proc.returncode:
            raise RuntimeError(f"virtual {role} exited with {proc.returncode}")


def wait(board, ready, permit=True):
    for _ in range(60):
        status = board.exchange(permit)
        if ready(status):
            return status
    raise TimeoutError(status)


def dry_soak():
    """Withdraw a previously earned permit and observe requalification over USB."""
    with pico() as port:
        board = Board(port)
        wait(board, lambda s: s["permit"])
        assert not board.exchange(False)["permit"]
        assert not board.exchange(True)["permit"]
        first = port.samples[-1]
        sent = first["ms"] - first["latency"]
        required = SEARCH["dry_ms"]
        port.delay = int(0.85 * required - first["latency"])
        assert not board.exchange(True)["permit"]
        inhibited = port.samples[-1]["ms"] - sent
        assert 0 < inhibited < required
        status = wait(board, lambda s: s["permit"])
        granted = port.samples[-1]["ms"] - sent
        assert granted >= required and secured(status)
        assert not any(s["armed"] or s["selected"] for s in port.samples)
        return dict(
            required_ms=required, denied_ms=round(inhibited, 2), allowed_ms=round(granted, 2)
        )


def watchdog():
    with pico() as port:
        board = Board(port)
        first = wait(board, lambda s: s["permit"])
        assert secured(first) and first["self_test"] == "passed"
        assert not port.samples[-1]["armed"]
        board.exchange(True, "OPEN")
        wait(board, lambda s: s["shutter"] == "open" and not s["busy"])
        assert port.samples[-1]["position"] == 1
        board.exchange(True, "AZ 30")
        status = wait(board, lambda s: s["az"] > 4)
        assert status["mode"] == "rotate"
        stopped = port.hang()
        assert stopped["reason"] == 1 and stopped["scratch"][0] == MAGIC
        assert stopped["angle"] > status["az"] and stopped["position"] == 1
        result = dict(
            before_reset=port.metrics(),
            saved_ticks=stopped["scratch"][2],
            reset_angle_deg=round(stopped["angle"], 3),
        )
    with pico(**stopped) as port:
        board = Board(port)
        closed = wait(board, secured, False)
        assert closed["position"]["source"] == "watchdog"
        assert not closed["permit"]
        state = port.samples[-1]
        assert state["position"] == 0 and abs(state["angle"]) <= 1.2
        assert state["selected"] and state["armed"] and not any(state["outputs"])
        result.update(
            after_reset=port.metrics(), restored_angle_deg=round(state["angle"], 3), closed=True
        )
    return result


def interrupted_open(event):
    with pico() as port:
        board = Board(port)
        wait(board, lambda s: s["permit"])
        board.exchange(True, "OPEN")
        wait(board, lambda s: s["mode"] == "travel")
        if event in ("heartbeat", "bad_crc"):
            # Delay the next good heartbeat past the lease while drive is active.
            port.delay = 3000
            port.event = event
        else:
            # An entire low pulse fits between polls. The next USB command
            # still requests permission, so only the controller can protect.
            port.event = event
        status = board.exchange(True)
        assert status["protect"] and not status["permit"] and not secured(status)
        if event in ("dry", "mains"):
            assert status["inputs"][event] == 1
        wait(board, secured)
        assert port.samples[-1]["position"] == 0
        return dict(**port.metrics(), closed=True)


def lan_outage():
    # RP2040js returns zeroes for the external flash ID. Never a valid site config.
    with pico(lan=True) as port:
        board = Board(port, pico_id="0" * 16)
        port.delay = 2000
        assert not board.exchange(False)["permit"]
        wait(board, lambda s: s["permit"])
        board.exchange(True, "OPEN")
        wait(board, lambda s: s["mode"] == "travel")
        assert board.exchange(True)["busy"]
        port.delay = 12000
        port.event = "lan_outage"
        new = Board(port, pico_id="0" * 16)
        outage = port.samples[-1]["outage"]
        assert 2000 < outage["offAfter"] < 2600 and outage["closedBeforeReconnect"]
        state = new.exchange(False)
        assert secured(state) and not state["permit"]
        return dict(**port.metrics(), **outage)


def blocked_usb():
    result = {}
    for event in ("blocked_tx", "blocked_rain"):
        with pico() as port:
            board = Board(port)
            wait(board, lambda s: s["permit"])
            board.exchange(True, "OPEN")
            if event == "blocked_tx":
                wait(board, lambda s: s["shutter"] == "open" and not s["busy"])
                board.exchange(True, "AZ 35")
                wait(board, lambda s: s["az"] > 4)
                port.event = "pause_tx"
                brief = board.exchange(True)
                resumed = port.samples[-1]
                assert brief["permit"] and not brief["protect"] and brief["mode"] == "rotate"
                assert resumed["outage"]["txHoldMs"] > 30 and resumed["latency"] < 200
                result["pause_tx"] = dict(
                    hold_ms=round(resumed["outage"]["txHoldMs"], 2),
                    reply_ms=round(resumed["latency"], 2),
                )
            else:
                wait(board, lambda s: s["mode"] == "travel")
            port.event = event
            # Leave a second old-session permit in the OUT queue during the fault.
            port.write(b"".join(frame(f"{board.session},{next(board.seq)},1,") for _ in range(2)))
            partial = port.receive()
            outage = partial["outage"]
            stopped = outage["beforeRead"]
            assert outage["txHoldMs"] > 9900 and 0 < outage["stopMs"] < 250
            if event == "blocked_rain":
                assert 0 <= outage["rainMs"] < 100
            assert not any(stopped["outputs"]) and stopped["maxGap"] < 100
            assert stopped["position"] == 0 and abs(stopped["angle"]) <= 1.2
            assert partial["line"].encode().endswith(ABORT)
            try:
                decode(partial["line"].encode())
            except ValueError:
                pass
            else:
                raise AssertionError("truncated response passed CRC")
            # On reconnect the driver first drains the cancelled prefix. Any
            # response to the old permit would precede the new handshake.
            port.buffered = partial["line"].encode()
            fresh = Board(port)
            status = fresh.exchange(False)
            assert secured(status) and not status["permit"]
            result[event] = dict(
                closed=True,
                stop_ms=round(outage["stopMs"], 2),
                rain_to_stop_ms=None if outage["rainMs"] is None else round(outage["rainMs"], 2),
                hold_ms=round(outage["txHoldMs"], 2),
                sample_gap_max_ms=round(stopped["maxGap"], 2),
                discarded_bytes=len(partial["line"]),
            )
    return result


def expect_fault(operation, error):
    try:
        operation()
    except (ValueError, RuntimeError) as exc:
        if error not in str(exc):
            raise
    else:
        raise AssertionError(f"missing fault {error}")


def interlock(event="trip", fault="interlock_edge"):
    # Boot docked and open. A sub-sample SAFE break must latch during closure.
    with pico(position=1) as port:
        board = Board(port)
        wait(board, lambda s: s["mode"] == "travel", False)
        port.event = event
        expect_fault(lambda: board.exchange(False), fault)
        at_trip = port.samples[-1]
        expect_fault(lambda: board.exchange(False), fault)
        last = port.samples[-1]
        assert last["armed"] and not any(last["outputs"])
        assert last["driveMs"] == at_trip["driveMs"] and last["scratch"][0] == 0
        return dict(**port.metrics(), inhibited=True)


def j1_power():
    with pico(usbOnly=True, position=1) as port:
        expect_fault(lambda: Board(port), "j1_power")
        port.event = "j1_on"
        port.delay = 1300
        expect_fault(lambda: Board(port), "j1_power")
        sample = port.samples[-1]
        assert not sample["armed"] and not sample["selected"] and not sample["driveMs"]
    return dict(usb_only_inhibited=True, glitch=interlock("j1_loss", "j1_power"))


def encoder_bounce():
    return interlock("bounce", "rotation_during_shutter")


def startup():
    result = {}
    for signal in ("index", "proof"):
        with pico(position=0.45, startupCase=signal) as port:
            board = Board(port)
            state = wait(board, lambda s: s["mode"] in ("engage", "travel"), False)
            sample = port.samples[-1]
            assert state["self_test"] == "passed" and sample["selected"]
            assert sample["transitionAt"] < sample["gapAt"] < sample["selectedAt"]
            dwell = sample["selectedAt"] - sample["gapAt"]
            assert dwell >= 150, sample
            result[signal + "_to_select_ms"] = round(dwell, 2)
    with pico(position=0.45, startupCase="unlocked") as port:
        expect_fault(lambda: wait(Board(port), secured, False), "dsr_or_probe")
        last = port.samples[-1]
        assert last["transitionAt"] and not last["selected"] and not last["armed"]
        result["unlocked_inhibited"] = True
    return result


def selector():
    with pico(beforeSelect=True) as port:
        board = Board(port)
        wait(board, lambda s: s["permit"])
        expect_fault(lambda: board.exchange(True, "OPEN"), "interlock_edge")
        sample = port.samples[-1]
        assert sample["gapAt"] and not sample["selected"] and not sample["armed"]
        assert not any(sample["outputs"][2:]) and sample["scratch"][0] == 0
    with pico(position=1, probeAttached=True) as port:
        board = Board(port)
        expect_fault(lambda: wait(board, lambda s: s["mode"] == "travel", False), "probe_coupling")
        last = port.samples[-1]
        assert last["selected"] and not last["armed"] and last["driveMs"] == 0
    # A late J8 return must not be treated as an already confirmed endpoint.
    with pico(position=1, guardMs=590) as port:
        board = Board(port)
        wait(board, lambda s: s["mode"] == "verify", False)
        assert not secured(board.exchange(False))
        wait(board, secured, False)
        assert port.samples[-1]["position"] == 0
    with pico(position=1, guardMs=5000) as port:
        board = Board(port)
        wait(board, lambda s: s["mode"] == "verify", False)
        expect_fault(lambda: wait(board, secured, False), "endpoint_unconfirmed")
        assert not any(port.samples[-1]["outputs"])
    return dict(
        before_select_inhibited=True,
        attached_inhibited=True,
        delayed_ms=590,
        missing_inhibited=True,
        aux=interlock("aux_drop"),
        index=interlock("index_drop"),
    )


def wheel_slip():
    result = []
    for initial, target, gap in ((16, 344, 3.75), (344, 16, -2.25)):
        with pico(slipDeg=gap) as port:
            board = Board(port)
            wait(board, lambda s: s["permit"])
            board.exchange(True, "OPEN")
            wait(board, lambda s: s["shutter"] == "open" and not s["busy"])
            board.exchange(True, f"AZ {initial}")
            before = wait(board, lambda s: not s["busy"])
            port.event = "wheel_slip"
            unseen = board.exchange(True)
            assert unseen["az"] == before["az"] and not unseen["position"]["review"]
            board.exchange(True, f"AZ {target}")
            closed = wait(board, secured)
            state = port.samples[-1]
            pos = closed["position"]
            assert pos["source"] == "index_disagreement" and pos["review"]
            assert not closed["permit"] and not any(state["outputs"]) and state["position"] == 0
            assert abs(pos["correction_deg"] - gap) <= 0.5
            residual = delta(state["angle"] - closed["az"])
            assert abs(residual) <= 0.5
            result.append(
                dict(
                    slip_deg=gap,
                    correction_deg=pos["correction_deg"],
                    residual_deg=round(residual, 3),
                )
            )
    return result


def rotation_current():
    result = {}
    for settle in (2, 6, 10):
        with pico(settleUs=settle) as port:
            board = Board(port)
            wait(board, lambda s: s["permit"])
            board.exchange(True, "AZ 11")
            moved = wait(board, lambda s: not s["busy"])
            data = port.samples[-1]["current"]
            assert abs(moved["az"] - 11) <= 0.75
            assert data["periods"] > 100 and data["active"] and data["low"]
            assert data["active"] + data["low"] == data["periods"] * 25
            assert data["missed"] == 0
            result[f"{settle}us"] = data
    return result


def current_faults():
    result = {}
    for event, error in (
        ("az_disconnected", "lost_az_current"),
        ("single_period", "lost_az_current"),
        ("az_overload", "overcurrent"),
        ("adc_invalid", "current_adc"),
        ("adc_stall", "current_adc"),
    ):
        with pico() as port:
            board = Board(port)
            wait(board, lambda s: s["permit"])
            board.exchange(True, "AZ 11")
            active = wait(board, lambda s: s["inputs"]["az_mv"] > 0)
            assert active["inputs"]["az_repeat_mv"] > 0
            moving = port.samples[-1]
            port.event = event
            expect_fault(lambda: board.exchange(True, "CLOSE"), error)
            stopped = port.samples[-1]
            expect_fault(lambda: board.exchange(True), error)
            last = port.samples[-1]
            assert not last["selected"] and not last["scratch"][0]
            assert not last["outputs"][3] and not last["outputs"][0]
            assert last["driveMs"] == stopped["driveMs"]
            result[event] = dict(fault=error, extra_drive_ms=stopped["driveMs"] - moving["driveMs"])
    return result


def breadboard():
    # Bit positions from most to least significant: INDEX, OPEN, CLOSED, DRY.
    expected = (
        "WET AWAY WET AWAY WET AWAY CONFLICT CONFLICT "
        "WET BETWEEN WET CLOSED WET OPEN CONFLICT CONFLICT"
    ).split()
    with pico("breadboard") as port:
        for value, label in enumerate(expected):
            mask = port.event = f"{value:04b}"
            port.write(b"")
            state = port.receive()
            bits = "".join(c for c in state["line"] if c in "01")
            assert bits == mask and state["line"].strip().endswith("| " + label), state
            assert state["led"] == (mask == "1011") and not any(state["outputs"])
    return dict(combinations=len(expected), led_on="1011")


def survey():
    result = {}
    with pico("survey") as port:

        class Stream:
            def read_until(self, size):
                # Advance the virtual input source without sending USB bytes.
                port.event = event
                port.write(b"")
                return port.read_until(size)

        for event in ("cw", "ccw", "only_a", "only_b"):
            lines = capture(Stream(), 0.15)
            report = diagnose(csv.DictReader(lines))
            cycles = report["samples"] - 1
            assert report["edges_a"] == (0 if event == "only_b" else 2 * cycles)
            assert report["edges_b"] == (0 if event == "only_a" else 2 * cycles)
            if event.startswith("only"):
                assert report["result"] == event and report["ticks"] == 0
            else:
                assert report["result"] == "quadrature" and report["direction"] == event
            result[event] = report
        assert not any(s["armed"] or s["selected"] or any(s["outputs"]) for s in port.samples)
    return result


def fixture():
    with pico(fixture=True) as port:
        expect_fault(lambda: Board(port), "fixture_present")
        assert not port.samples[-1]["armed"] and not port.samples[-1]["selected"]
        return dict(**port.metrics(), inhibited=True)


def maintenance():
    with pico(fixture=True, service=True) as port:
        expect_fault(lambda: Board(port), "fixture_present")
        port.event = "restore"
        port.delay = 1300
        expect_fault(lambda: Board(port), "fixture_present")
        assert not port.samples[-1]["armed"] and not port.samples[-1]["selected"]
        port.write(b"\x03\n")
        console = port.receive()
        assert "KeyboardInterrupt" in console["line"] and not any(console["outputs"])
        return dict(inhibited=True, console=True)


def service():
    with pico("dut") as port:
        dut = Link(port, factory_service.DUT)
        assert len(dut.call("hello")) == 16
        assert dut.call("power") == [1]
        port.event = "j1_on"
        assert dut.call("power") == [0]
        inputs, az, sh, probe = dut.call("pulse", 15)
        assert (inputs, az, sh) == (2, 0, 0) and 39 <= probe <= 100
        sample = port.samples[-1]
        assert 8 <= sample["pulseMs"] <= 50 and not any(sample["outputs"])
        assert sample["armed"] and sample["selected"]
        port.event = "probe_step"
        transient = dut.call("probe_step")
        assert not any(port.samples[-1]["outputs"])
        port.event = "remove"
        expect_fault(lambda: dut.call("pulse", 15), "fixture absent")
        assert dut.call("release") == []
        result = dict(dut=port.metrics(), strobe_ms=round(sample["pulseMs"], 3))
    with pico("jig") as port:
        jig = Link(port, factory_service.JIG)
        assert len(jig.call("hello")) == 16
        *rails, idle = jig.call("supply", 0)
        assert not supply_errors(rails, False) and idle == 0
        *rails, idle = jig.call("supply", 1)
        assert not supply_errors(rails) and idle == 0
        *rails, idle = jig.call("set", [2, 0, 1])
        assert not supply_errors(rails) and idle == 0
        port.event = "strobe"
        mask, idle, duration = jig.call("read")
        assert mask == 2 and not idle and 11500 <= duration <= 12500
        step = Vector("probe-release", contact=factory_service.RELEASE_PROBE)
        jig.call("set", [0, 0, step.contact])
        port.event = "probe_release"
        capture = jig.call("read")
        assert not check_vector(step, transient, capture), (transient, capture)
        result.update(probe_step=transient)
        assert jig.call("release") == []
        result.update(jig=port.metrics(), captured_us=duration)
    return result


def run():
    if not __debug__:
        raise SystemExit("Assertions required for emulator tests")
    result = dict(simulation=True, result="INCOMPLETE", runtime="RPI_PICO-20260824-v1.29.0")
    OUT.mkdir(exist_ok=True, parents=True)
    path = OUT / "result.json"
    path.write_text(json.dumps(result))
    prepare()
    for test in (
        startup,
        breadboard,
        lan_outage,
        dry_soak,
        selector,
        j1_power,
        service,
        rotation_current,
        current_faults,
        survey,
        encoder_bounce,
        fixture,
        maintenance,
        blocked_usb,
        wheel_slip,
        interlock,
        watchdog,
    ):
        result[test.__name__] = test()
        print(test.__name__, result[test.__name__], flush=True)
    for event in ("heartbeat", "bad_crc", "mains", "dry", "interrupt"):
        result[event] = interrupted_open(event)
        print(event, result[event], flush=True)
    result["result"] = "PASS"
    path.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    run()
