"""M2 logic tests using an independent model of external permits and measured currents."""

import io
import unittest
from contextlib import redirect_stdout

from examples import motors


class Rig:
    def __init__(self, fault="", gate=None):
        self.fault = fault
        self.gate = gate
        self.t = 0
        self.armed = False
        self.pulses = []
        self.level = dict.fromkeys(motors.OUTPUT, 0)
        self.direction = 0

    def now(self):
        return self.t

    @staticmethod
    def elapsed(now, start):
        return now - start

    def sleep(self, ms):
        self.t += ms

    def levels(self):
        x = self.level.copy()
        enabled = 100 <= self.t < 1600
        if self.fault == "stop_braking" and self.pulses and not x["PWM"]:
            enabled = False
        if self.fault == "early":
            enabled = True
        if self.fault == "weld" and self.t >= 100:
            enabled = True
        if self.fault == "no_button" or (self.fault == "stop" and self.t >= 350):
            enabled = False
        sh = x["SELECT"]
        key = self.fault != "key"
        index = self.fault != "index"
        coil = enabled and sh and key and index
        ok = enabled and not (self.fault == "trip" and self.t >= 350)
        x.update(
            SAFE=int(enabled),
            KEY=int(key),
            INDEX=int(index),
            PROOF=int(coil),
            MIRROR=int(not coil or self.fault == "mirror"),
            AZ_OK=int(ok),
            SH_OK=int(enabled),
        )
        if self.gate:
            return self.gate(x, (int(self.armed and not sh), int(self.armed and sh)))
        active = int(self.armed and x["ARM"] and x["PWM"] and ok)
        x.update(COIL_EN=int(coil), DRIVES_OK=int(ok), AZ_PWM=active * (1 - sh), SH_PWM=active * sh)
        return x

    def read(self, name):
        if name == "DIR_Q":
            return self.direction ^ (self.fault == "dir" and self.level["ARM"])
        if name == "SH_PWM" and self.fault == "short" and self.level["PWM"]:
            return 1
        return self.levels()[name]

    def set(self, name, value):
        if name not in motors.OUTPUT:
            raise AssertionError(name)
        if name == "ARM" and value:
            x = self.levels()
            self.armed = x["DRIVES_OK"] and not x["PWM"] and x["KEY"]
            self.direction = x["DIR"]
        if name == "PWM" and value:
            self.pulses.append((self.level["SELECT"], self.direction))
        self.level[name] = value

    def millivolts(self):
        if self.fault == "zero":
            return (0, 1650)
        mv = [1650, 1650]
        if self.level["PWM"]:
            if self.fault == "interrupt":
                raise KeyboardInterrupt
            a = self.level["SELECT"]
            mv[a] += (2 * self.direction - 1) * {"reversed": -140, "open": 0, "excess": 480}.get(
                self.fault, 140
            )
            if self.fault == "cross":
                mv[1 - a] = 1800
        elif self.fault == "brake" and self.pulses:
            mv[0] = 1830
        elif self.fault == "brake_spike" and self.pulses and self.t < 520:
            mv[0] = 1150
        return tuple(mv)


class MotorTest(unittest.TestCase):
    def test_each_manual_command(self):
        for command in motors.COMMANDS:
            hw = Rig()
            with redirect_stdout(io.StringIO()):
                result = motors.pulse(hw, command)
            self.assertEqual(result, 70 if command[-1] == "+" else -70)
            self.assertEqual(hw.pulses, [(int(command.startswith("SH")), int(command[-1] == "+"))])
            self.assertFalse(any(hw.level.values()))

    def test_no_command_and_no_false_permit(self):
        for fault, code in (
            ("early", "M01"),
            ("no_button", "M07"),
            ("key", "M02"),
            ("index", "M02"),
            ("mirror", "M05"),
            ("dir", "M09"),
            ("zero", "M06"),
            ("bad", "M00"),
        ):
            hw = Rig(fault)
            with self.subTest(fault=fault), redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, code):
                    motors.pulse(hw, "ALL" if fault == "bad" else "SH+")
                self.assertFalse(hw.pulses)
                self.assertFalse(any(hw.level.values()))

    def test_no_retry_on_fault(self):
        for fault, code in (
            ("stop", "M02"),
            ("trip", "M03"),
            ("reversed", "M11"),
            ("open", "M13"),
            ("cross", "M10"),
            ("excess", "M10"),
            ("short", "M04"),
            ("weld", "M14"),
            ("brake", "M12"),
            ("brake_spike", "M10"),
            ("stop_braking", "M02"),
        ):
            hw = Rig(fault)
            with self.subTest(fault=fault), redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, code):
                    motors.pulse(hw, "AZ+")
                self.assertEqual(hw.pulses, [(0, 1)])
                self.assertFalse(any(hw.level.values()))

    def test_interrupt(self):
        hw = Rig("interrupt")
        with self.assertRaises(KeyboardInterrupt), redirect_stdout(io.StringIO()):
            motors.pulse(hw, "SH-")
        self.assertFalse(any(hw.level.values()))
