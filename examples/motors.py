"""M2 only. One attended DC pulse, behind physical STOP, HOLD, timer and ballast.

Do not use with the M1 harness, the observatory drives or any installed controller.
Manual REPL invocation only. Timing on the MCU is not a safety limit.
"""

# Only these four pins may drive the jig. All other digital pins are read back.
OUTPUT = {"PWM": 21, "ARM": 47, "SELECT": 15, "DIR": 16}
INPUT = {
    "SAFE": 4,
    "KEY": 5,
    "INDEX": 6,
    "PROOF": 7,
    "MIRROR": 8,
    "AZ_OK": 9,
    "SH_OK": 14,
    "AZ_PWM": 42,
    "SH_PWM": 38,
    "DIR_Q": 39,
    "COIL_EN": 40,
    "DRIVES_OK": 41,
}
COMMANDS = ("AZ+", "AZ-", "SH+", "SH-")
PULSE_MS = 180
# 100 milliohm, gain 20 V/V. Voltage in mV, current in mA.
MV_PER_MA = 2
TRIP_MA = 220


class Fixture:
    def __init__(self):
        from time import sleep_ms, ticks_diff, ticks_ms

        from machine import ADC, Pin

        self.sleep = sleep_ms
        self.now = ticks_ms
        self.elapsed = ticks_diff
        self.pins = {key: Pin(num, Pin.OUT, value=0) for key, num in OUTPUT.items()}
        self.pins.update({key: Pin(num, Pin.IN, None) for key, num in INPUT.items()})
        self.adc = [ADC(Pin(num), atten=ADC.ATTN_11DB) for num in (1, 2)]

    def read(self, name):
        return self.pins[name].value()

    def set(self, name, value):
        if name not in OUTPUT:
            raise ValueError(name)
        self.pins[name].value(value)

    def millivolts(self):
        return tuple(sum(a.read_uv() for _ in range(8)) // 8000 for a in self.adc)


def require(ok, code):
    if not ok:
        raise ValueError(code)


def stop(hw):
    for name in ("PWM", "ARM", "SELECT", "DIR"):
        hw.set(name, 0)


def pulse(hw, command):
    """Require a new physical HOLD after a valid command. Never switch axes live."""
    stop(hw)
    try:
        require(command in COMMANDS, "M00 command")
        axis = int(command.startswith("SH"))
        direction = int(command.endswith("+"))
        read = hw.read

        def outputs(off=True):
            require(
                read("AZ_PWM") == (0 if off else 1 - axis)
                and read("SH_PWM") == (0 if off else axis),
                "M04 PWM",
            )

        def ready():
            require(read("SAFE") and read("KEY") and (not axis or read("INDEX")), "M02 permit")
            require(read("AZ_OK") and read("SH_OK") and read("DRIVES_OK"), "M03 trip")

        def relay(on):
            require(
                read("COIL_EN") == on and read("PROOF") == on and read("MIRROR") == 1 - on, "M05 K1"
            )

        def zero():
            values = hw.millivolts()
            require(all(1580 <= mv <= 1720 for mv in values), "M06 zero")
            return values

        hw.sleep(60)
        require(
            not (read("SAFE") or read("AZ_OK") or read("SH_OK") or read("DRIVES_OK")),
            "M01 power already present",
        )
        outputs()
        relay(0)
        zero()
        require(read("KEY") and (not axis or read("INDEX")), "M02 permit")
        print("M2", command, "press and hold S2 once (5 s timeout)")
        start = hw.now()
        while not read("SAFE"):
            require(hw.elapsed(hw.now(), start) < 5000, "M07 no HOLD")
            require(read("KEY") and (not axis or read("INDEX")), "M02 permit")
            outputs()
            hw.sleep(2)
        powered = hw.now()
        hw.sleep(120)
        ready()
        relay(0)
        outputs()
        hw.set("SELECT", axis)
        hw.set("DIR", direction)
        hw.sleep(100)
        ready()
        relay(axis)
        outputs()
        baseline = zero()
        require(hw.elapsed(hw.now(), powered) < 400, "M08 timing")
        hw.set("ARM", 1)
        hw.sleep(3)
        ready()
        relay(axis)
        outputs()
        require(read("DIR_Q") == direction, "M09 direction")
        count = total = peak = other_peak = 0
        start = hw.now()
        hw.set("PWM", 1)
        try:
            while hw.elapsed(hw.now(), start) < PULSE_MS:
                hw.sleep(2)
                ready()
                relay(axis)
                outputs(False)
                require(read("DIR_Q") == direction, "M09 direction")
                mv = hw.millivolts()
                current = (mv[axis] - baseline[axis]) / MV_PER_MA
                other = abs(mv[1 - axis] - baseline[1 - axis]) / MV_PER_MA
                peak = max(peak, abs(current))
                other_peak = max(other_peak, other)
                require(peak < TRIP_MA and other_peak < 20, "M10 current")
                require(current * (2 * direction - 1) >= -15, "M11 polarity")
                total += current
                count += 1
        finally:
            hw.set("PWM", 0)
            hw.set("ARM", 0)
        duration = hw.elapsed(hw.now(), start)
        outputs()
        # Keep the shutter relay closed during normal braking. The external
        # shunt still sees winding current while the bridge's CS does not.
        brake_start = hw.now()
        brake_peak = 0
        while hw.elapsed(hw.now(), brake_start) < 140:
            ready()
            relay(axis)
            outputs()
            mv = hw.millivolts()
            brake_peak = max(brake_peak, abs(mv[axis] - baseline[axis]) / MV_PER_MA)
            other = abs(mv[1 - axis] - baseline[1 - axis]) / MV_PER_MA
            other_peak = max(other_peak, other)
            require(brake_peak < TRIP_MA and other_peak < 20, "M10 current")
            hw.sleep(2)
        ready()
        relay(axis)
        outputs()
        stopped = hw.millivolts()
        require(all(abs(a - b) < 40 for a, b in zip(stopped, baseline)), "M12 residual")
        hw.set("SELECT", 0)
        hw.sleep(100)
        outputs()
        relay(0)
        require(count >= 8 and PULSE_MS <= duration <= PULSE_MS + 40, "M08 timing")
        average = total / count
        print(
            "M2",
            command,
            "avg mA",
            average,
            "peak sampled mA",
            peak,
            "brake sampled mA",
            brake_peak,
            "other mA",
            other_peak,
            "samples",
            count,
            "ms",
            duration,
        )
        require(average * (2 * direction - 1) >= 10, "M13 no current or wrong polarity")
        while read("SAFE"):
            require(hw.elapsed(hw.now(), powered) < 2100, "M14 K0 timeout")
            outputs()
            hw.sleep(5)
        outputs()
        require(1100 <= hw.elapsed(hw.now(), powered) <= 2100, "M14 K0 interval")
        print("Electrical pulse complete. Release S2. Confirm shaft travel and direction manually.")
        return average
    finally:
        stop(hw)


def run():
    from bench_ports import interfaces

    hw = Fixture()
    try:
        command = input("M2 ONLY. NO DOME. S2 released. AZ+ / AZ- / SH+ / SH-: ").strip()
        if command in COMMANDS and input("12V limited, 39R, shafts clear. Type M2: ") == "M2":
            require(not hw.read("SAFE"), "M01 power already present")
            interfaces()
            result = pulse(hw, command)
            interfaces()
            return result
    finally:
        stop(hw)
