"""Shared MicroPython USB protocol for the two isolated bench devices."""

import json
import sys
import time

if sys.implementation.name == "micropython":
    from wire import decode, frame
else:
    from firmware.wire import decode, frame


REVISION = "E"
PROCEDURE = "e2"
DUT = "dut-" + PROCEDURE
JIG = "jig-" + PROCEDURE
RELEASE_PROBE = 3


def mask(pins):
    return sum(pin() << bit for bit, pin in enumerate(pins))


def millivolts(adcs):
    result = []
    for adc in adcs:
        adc.read_u16()  # Discard the first conversion after switching channels.
        result.append(sum(adc.read_u16() for _ in range(16)) * 3300 // (16 * 65535))
    return result


class Protocol:
    """Exactly one outstanding command per USB link. Reset on a damaged frame."""

    def __init__(self, device, uid):
        self.device = device
        self.uid = uid
        self.active = None
        self.last = -1
        self.failed = False

    def reset(self):
        self.device.release()
        self.active = None

    def receive(self, raw):
        try:
            if len(raw.rstrip(b"\r\n")) > 128:
                raise ValueError("length")
            token, seq, role, command, args = json.loads(decode(raw))
            if (
                role != self.device.role
                or type(seq) is not int
                or not isinstance(token, str)
                or len(token) != 16
            ):
                raise ValueError("identity")
            if command == "hello" and seq == 0:
                self.reset()
                data = self.uid
                self.active = token
                self.failed = False
            elif self.active is None or token != self.active or seq != self.last + 1:
                raise ValueError("session")
            elif command == "release":
                self.reset()
                data = []
            elif self.failed:
                raise ValueError("reconnect")
            else:
                try:
                    data = self.device.execute(command, args)
                except (ValueError, TypeError, IndexError) as exc:
                    self.device.release()
                    self.failed = True
                    data = {"error": str(exc)}
            self.last = seq
            return frame(json.dumps([token, seq, role, command, data]))
        except (ValueError, TypeError, IndexError):
            self.reset()
            return frame("ERROR")


def serve(device, machine):
    import select

    protocol = Protocol(device, machine.unique_id().hex())
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    watchdog = machine.WDT(timeout=500)
    last_rx = time.ticks_ms()
    line = ""
    try:
        while True:
            # A partial frame must not keep the previous stimulus alive.
            watchdog.feed()
            if protocol.active is not None and time.ticks_diff(time.ticks_ms(), last_rx) > 1500:
                protocol.reset()
                line = ""
            if not poll.poll(10):
                continue
            ch = sys.stdin.read(1)
            if ch != "\n":
                line += ch
                if len(line) > 128:
                    raise ValueError("length")
                continue
            reply = protocol.receive(line.encode())
            last_rx = time.ticks_ms()
            sys.stdout.write(reply.decode())
            line = ""
    finally:
        protocol.reset()
