"""Execute the deployed MicroPython entry point with virtual pins and USB."""

import io
import json
import runpy
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from firmware import control, encoder, sensors, wire
from sim.pico import EndOfBench, steady_current
from sim.simulator import SIM, Plant


class HAL(unittest.TestCase):
    def test_pico_entrypoint(self):
        self.run_entry()

    def test_production_firmware_in_fixture_cannot_arm(self):
        self.run_entry(fixture=True)

    def test_physical_service_latches_with_both_inputs_only(self):
        self.run_entry(fixture=True, service=True)

    def test_serial_interrupt_discards_frame_and_closes(self):
        self.run_entry(phase="interrupt")

    def test_blocked_reader_without_watchdog_recovery(self):
        self.run_entry(phase="stalled")

    def test_trip_between_samples_without_recovery(self):
        for pin in (2, 7, 8, 9, 10, 15):
            for phase in ("between", "write"):
                with self.subTest(pin=pin, phase=phase):
                    self.run_entry(pin, phase)

    def test_feedback_gap_after_poll_prevents_first_selector_write(self):
        for pin in (2, 10):
            with self.subTest(pin=pin):
                self.run_entry(pin, "select")

    def test_weather_pulse_between_reads_reverses_opening_safely(self):
        for pin in (5, 6):
            for phase in ("between", "write"):
                with self.subTest(pin=pin, phase=phase):
                    self.run_entry(pin, phase)

    def run_entry(self, trip=None, phase=None, fixture=False, service=False):
        p = Plant()
        # Isolate electrical I/O and the 10 ms loop. The firmware itself owns its state.
        states = {0: 0, 1: 0, 2: 1, 3: 0, 4: 1, 5: 1, 6: 1, 7: 1, 8: 1, 9: 1, 10: 0}
        states[13] = int(not fixture)
        states[15] = 0
        states[7] = int(not service)
        elapsed = 0
        duty = 0
        wdt = []
        interrupt_chars = []
        source = io.StringIO()
        sink = io.StringIO()
        sink.buffer = SimpleNamespace(write=lambda data, i, n: sink.write(data[i : i + n].decode()))
        commands = []
        irq = {}
        tripped = False
        weather_loss = trip in (5, 6)

        def short_break():
            nonlocal tripped
            states[trip] ^= 1
            irq[trip](None)
            states[trip] ^= 1
            tripped = True
            if not weather_loss:
                self.assertEqual(states[19], 0)

        class Pin:
            IN = 0
            OUT = 1
            PULL_UP = 3
            IRQ_FALLING = 2
            IRQ_RISING = 1

            def __init__(self, n, *args, value=None):
                self.n = n
                if n == 13:
                    assert args == (self.IN, self.PULL_UP)
                if value is not None:
                    states[n] = value

            def __call__(self, value=None):
                if value is not None:
                    if phase == "select" and self.n == 17 and value and not tripped:
                        short_break()
                    if phase == "select" and self.n == 18 and value:
                        raise AssertionError("SELECT rose after a feedback gap")
                    if self.n == 19 and value and tripped and not weather_loss:
                        raise AssertionError("ARM rose after IRQ")
                    states[self.n] = value
                return states[self.n]

            def irq(self, callback, **kwargs):
                assert kwargs["hard"]
                if self.n >= 2:
                    edge = self.IRQ_RISING if self.n == 15 else self.IRQ_FALLING
                    if self.n == 10:
                        edge |= self.IRQ_RISING
                    assert kwargs["trigger"] == edge
                irq[self.n] = callback

        class ADC:
            def __init__(self, pin):
                self.pin = pin

            def read_u16(self):
                mv = {
                    26: 0,
                    27: 0 if not duty else 50 if (states[3] if states[17] else states[4]) else 110,
                    28: 930 if states[18] else 65,
                }[self.pin.n]
                return round(mv * 65535 / 3300)

        class PWM:
            def __init__(self, *args, **kwargs):
                pass

            def duty_u16(self, d):
                nonlocal duty
                duty = d
                if d and phase == "write" and not tripped and elapsed >= 3100:
                    short_break()

        def advance(ms):
            nonlocal elapsed, source
            elapsed += ms
            if phase == "stalled":
                if elapsed == 3010:
                    self.assertTrue(duty and states[17])
                if elapsed == 3210:
                    self.assertFalse(duty)
                if elapsed == 5790:
                    self.assertEqual(p.position, 0)
                    self.assertFalse(duty)
            if fixture:
                self.assertFalse(duty or states[18] or states[19])
                if elapsed == 100:
                    states[13] = 1  # Removing a fixture cannot clear the latched fault.
                    states[7] = 1
            states[10] = states[18]
            if duty:
                self.assertTrue(states[19] and states[18] and states[2])
                p.position = max(0, min(1, p.position + (0.0025 if states[17] else -0.0025)))
                states[3] = int(p.position >= 1)
                states[4] = int(p.position <= 0)
                if phase == "between" and not tripped and elapsed >= 3100:
                    short_break()
            if elapsed % 200 == 0 and elapsed <= 8000:
                seq = elapsed // 200 - 1
                msg = "OPEN" if elapsed == 2200 else ""
                commands.append(msg)
                raw = wire.frame(f"deadbeef,{seq},{int(seq > 0)},{msg}").decode()
                if phase == "stalled" and elapsed >= 6000:
                    seq = (elapsed - 6000) // 200
                    raw = wire.frame(f"deadbead,{seq},0,").decode()
                if phase == "interrupt" and elapsed == 3200:
                    # The suffix looks like a valid command and must be discarded.
                    raw = "broken\x03" + wire.frame("deadbeef,900,1,OPEN").decode() + raw
                source = io.StringIO(raw)
            if elapsed >= 17000:
                raise EndOfBench()

        clock = SimpleNamespace(
            ticks_ms=lambda: elapsed, ticks_diff=lambda a, b: a - b, sleep_ms=advance
        )
        poll = SimpleNamespace(
            register=lambda *args: None,
            poll=lambda ms: source.tell() < len(source.getvalue()),
            ipoll=lambda ms: (
                [] if phase == "stalled" and 3010 <= elapsed < 5800 else [(sink.buffer, 4)]
            ),
        )
        modules = dict(
            machine=SimpleNamespace(
                disable_irq=lambda: 1,
                enable_irq=lambda previous: self.assertEqual(previous, 1),
                Pin=Pin,
                ADC=ADC,
                PWM=PWM,
                WDT=lambda **k: SimpleNamespace(feed=lambda: wdt.append(elapsed)),
            ),
            micropython=SimpleNamespace(
                alloc_emergency_exception_buf=lambda _: None, kbd_intr=interrupt_chars.append
            ),
            control=control,
            current=steady_current(ADC, Pin),
            sensors=sensors,
            encoder=encoder,
            wire=wire,
            sitecfg=SimpleNamespace(config=dict(SIM, bench_verified=True)),
            select=SimpleNamespace(poll=lambda: poll, POLLIN=1, POLLOUT=4),
            time=clock,
        )
        stdin = SimpleNamespace(read=lambda n: source.read(n))
        with (
            patch.dict(sys.modules, modules),
            patch.object(sys, "stdin", stdin),
            patch.object(sys, "stdout", sink),
        ):
            with self.assertRaises(EndOfBench):
                runpy.run_path("firmware/main.py")
        lines = sink.getvalue().encode().splitlines(keepends=True)
        if phase == "stalled":
            self.assertTrue(lines[14].endswith(wire.ABORT))
            self.assertEqual(len(lines.pop(14)), 128 + len(wire.ABORT))
        packets = [json.loads(wire.decode(line)) for line in lines]
        if phase == "stalled":
            self.assertEqual([p["seq"] for p in packets], [*range(14), *range(11)])
            self.assertTrue(all(p["session"] == "deadbead" for p in packets[14:]))
            self.assertTrue(packets[-1]["shutter_confirmed"])
            self.assertEqual(packets[-1]["shutter"], "closed")
        else:
            self.assertEqual(len(packets), len(commands))
        self.assertEqual(interrupt_chars, [3] if service else [-1, 3])
        if service:
            self.assertFalse(wdt)
        else:
            self.assertGreater(len(wdt), 1600)
        if fixture:
            self.assertTrue(all(v["self_test"] == "failed" for v in packets))
            self.assertTrue(all(v["fault"] == "fixture_present" for v in packets))
            self.assertFalse(any(v["permit"] for v in packets))
        elif weather_loss or phase == "interrupt":
            self.assertEqual(tripped, weather_loss)
            self.assertTrue(any(v["protect"] for v in packets))
            self.assertFalse(any(v["shutter"] == "open" for v in packets))
            self.assertTrue(packets[-1]["shutter_confirmed"])
            self.assertEqual(packets[-1]["shutter"], "closed")
            self.assertEqual(p.position, 0)
        elif trip:
            self.assertTrue(tripped)
            self.assertEqual(packets[-1]["fault"], "j1_power" if trip == 15 else "interlock_edge")
            self.assertFalse(packets[-1]["shutter_confirmed"])
            if phase == "select":
                self.assertEqual(p.position, 0)
            else:
                self.assertTrue(0 < p.position < 1)
        elif phase != "stalled":
            self.assertEqual(packets[-1]["shutter"], "open")
            self.assertEqual(p.position, 0)
        self.assertFalse(states[19] or states[18] or duty)
