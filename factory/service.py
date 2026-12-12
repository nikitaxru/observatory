"""Shared MicroPython USB protocol for the two isolated bench devices."""

import sys
import time


def mask(pins):
    return sum(pin() << bit for bit, pin in enumerate(pins))


def millivolts(adcs):
    result = []
    for adc in adcs:
        adc.read_u16()  # Discard the first conversion after switching channels.
        result.append(sum(adc.read_u16() for _ in range(16)) * 3300 // (16 * 65535))
    return result


def serve(device, machine):
    import json
    import select

    from wire import decode, frame

    uid = machine.unique_id().hex()
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    watchdog = machine.WDT(timeout=500)
    active = None
    last = -1
    last_rx = time.ticks_ms()
    line = ""
    try:
        while True:
            # No feeding in an active DUT pulse. A stalled host cannot hold ARM.
            watchdog.feed()
            if not poll.poll(10):
                if active is not None and time.ticks_diff(time.ticks_ms(), last_rx) > 1500:
                    device.release()
                    active = None
                continue
            ch = sys.stdin.read(1)
            if ch != "\n":
                line += ch
                if len(line) > 128:
                    raise ValueError("length")
                continue
            try:
                token, seq, role, command, args = json.loads(decode(line.encode()))
                if role != device.role or type(seq) is not int or len(token) != 16:
                    raise ValueError("identity")
                if command == "hello" and seq == 0:
                    device.release()
                    data = uid
                    active = token
                elif active is None or token != active or seq != last + 1:
                    raise ValueError("session")
                elif command == "release":
                    device.release()
                    active = None
                    data = []
                else:
                    data = device.execute(command, args)
                last_rx = time.ticks_ms()
                last = seq
                reply = [token, seq, role, command, data]
                sys.stdout.write(frame(json.dumps(reply)).decode())
            except (ValueError, TypeError, IndexError):
                device.release()
                active = None
                sys.stdout.write(frame("ERROR").decode())
            line = ""
    finally:
        device.release()
