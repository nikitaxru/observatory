"""MicroPython. Use only with the isolated 3.3 V F0 logic fixture, never a controller."""

# GPIO order also fixes the resistor rows on the patch board and header B4..B19.
DRIVE = ("SAFE", "KEY", "INDEX", "PROOF", "MIRROR", "AZ_OK", "SH_OK", "SELECT", "DIR", "PWM", "ARM")
READ = ("AZ_PWM", "SH_PWM", "DIR_Q", "COIL_EN", "DRIVES_OK")
GPIO = (4, 5, 6, 7, 8, 9, 14, 15, 16, 21, 35, 36, 37, 39, 40, 41)
# WeAct N8R8, RGB on IO48. IO35..37 are reserved by Octal PSRAM.
M1_GPIO = GPIO[:10] + (47, 42, 38) + GPIO[13:]


def exercise(sample):
    """Independent expected levels. Each call to sample must allow signals to settle."""
    count = 0

    def check(state, rotation=0, shutter=0):
        nonlocal count
        expected = (
            rotation,
            shutter,
            state["DIR"],
            state["SAFE"] & state["KEY"] & state["INDEX"] & state["SELECT"],
            state["AZ_OK"] & state["SH_OK"],
        )
        actual = sample(state)
        count += 1
        if actual != expected:
            print("Step", count, state)
            print("Expected", expected, "read", actual)
            raise ValueError(
                "F0 mismatch: "
                + " ".join(name for name, a, b in zip(READ, expected, actual) if a != b)
            )

    # Set all permissives at ARM=PWM=0 before each rising edge. Check both directions.
    for mask in range(512):
        s = {name: (mask >> i) & 1 for i, name in enumerate(DRIVE[:9])}
        s.update(ARM=0, PWM=0)
        sample(s)  # DIR_Q still reflects the previous edge.
        s["ARM"] = 1
        check(s)
        s["PWM"] = 1
        common = s["SAFE"] & s["KEY"] & s["AZ_OK"] & s["SH_OK"]
        az = common and not s["SELECT"] and s["MIRROR"] and not s["PROOF"]
        sh = common and s["SELECT"] and s["INDEX"] and s["PROOF"] and not s["MIRROR"]
        check(s, int(az), int(sh))
        s["PWM"] = 0
        check(s)
        s["ARM"] = 0
        check(s)

    for sh in (0, 1):
        for trip in ("SAFE", "KEY", "PROOF", "MIRROR", "AZ_OK", "SH_OK", "SELECT", "INDEX"):
            if not sh and trip == "INDEX":
                continue
            s = {name: 1 for name in DRIVE}
            s.update(SELECT=sh, PROOF=sh, MIRROR=1 - sh, PWM=0, ARM=0)
            sample(s)
            s["ARM"] = 1
            check(s)
            s["PWM"] = 1
            check(s, 1 - sh, sh)
            s[trip] ^= 1
            check(s)
            s[trip] ^= 1
            check(s)  # Restoring a contact must not restart a drive.
            s["ARM"] = 0
            check(s)
            s["ARM"] = 1
            check(s)  # ARM during PWM must not latch a permit.
            s.update(ARM=0, PWM=0)
            check(s)
            s["ARM"] = 1
            check(s)
            s["PWM"] = 1
            check(s, 1 - sh, sh)
            s["DIR"] = 0
            # A changed request must not change DIR_Q mid-cycle.
            actual = sample(s)
            count += 1
            if actual != (1 - sh, sh, 1, sh, 1):
                raise ValueError("DIR hold or drive failed at step " + str(count))
            s.update(ARM=0, PWM=0)
            sample(s)
    return count


def check_adc(state, readings):
    # Sanity check at nominal 3.30 V only, not a precision calibration.
    for channel, mv in zip(("AZ", "SH"), readings):
        target = 1650
        if state == channel + "+":
            target += 141
        if state == channel + "-":
            target -= 141
        if abs(mv - target) > 60:
            raise ValueError("E05 check " + channel + " ADC and polarity")


def interfaces():
    from time import sleep_ms

    from machine import ADC, UART, Pin, SoftSPI

    cs = Pin(10, Pin.OUT, value=1)
    spi = SoftSPI(baudrate=200000, polarity=0, phase=0, sck=Pin(12), mosi=Pin(11), miso=Pin(13))

    def read(address):
        cs.value(0)
        try:
            spi.write(bytes((0, address, 0)))  # common registers, read, VDM
            return spi.read(1)[0]
        finally:
            cs.value(1)

    try:
        for _ in range(10):
            if read(0x39) != 4:
                raise ValueError("E01 W5500 VERSIONR")
        print("W5500 SPI OK, PHY link:", read(0x2E) & 1)
    finally:
        spi.deinit()

    serial = UART(1, baudrate=9600, tx=17, rx=18, timeout=250, timeout_char=30)
    try:
        sleep_ms(50)
        serial.read()
        for pattern in (b"U\xaa\x00\xff", b"F0-TEST"):
            serial.write(pattern)
            if serial.read(len(pattern)) != pattern:
                raise ValueError("E02 RS loopback")
        print("RS loopback OK")
    finally:
        serial.deinit()
    readings = []
    for channel in (1, 2):
        adc = ADC(Pin(channel), atten=ADC.ATTN_11DB)
        sleep_ms(10)
        value = sum(adc.read_uv() for _ in range(32)) // 32000
        readings.append(value)
        print("ADC", channel, "mV", value, "- compare with meter")
    return readings


def coupled(sample, healthy):
    # Observe the real comparator outputs without ever driving them.
    s = {name: 0 for name in DRIVE}
    for sh in (0, 1):
        s.update(SAFE=1, KEY=1, INDEX=1, SELECT=sh, PROOF=sh, MIRROR=1 - sh, DIR=sh)
        sample(s)
        s["ARM"] = 1
        sample(s)
        s["PWM"] = 1
        observed = sample(s)
        expected = (int(healthy and not sh), int(healthy and sh), sh, sh, int(healthy))
        if observed != expected:
            print("Expected", expected, "read", observed)
            raise ValueError("E03 coupled logic")
        s.update(ARM=0, PWM=0)
        sample(s)


def run(profile="F0"):
    if profile not in ("F0", "M1"):
        raise ValueError("Unknown fixture")
    pins = M1_GPIO if profile == "M1" else GPIO
    from time import sleep_ms

    from machine import Pin

    mode = input("Isolated fixture only. NO DRIVES, NO HANDSET. L ONLY / CHAIN: ")
    if mode not in ("L ONLY", "CHAIN"):
        return
    outputs = {}
    sense = {}
    try:
        for name, pin in zip(DRIVE + READ, pins):
            if name in READ or (mode == "CHAIN" and name in ("AZ_OK", "SH_OK")):
                sense[name] = Pin(pin, Pin.IN, Pin.PULL_DOWN if name in READ else None)
            else:
                outputs[name] = Pin(pin, Pin.OUT, value=0)

        def sample(state):
            for name in ("PWM", "ARM"):
                if not state[name]:
                    outputs[name].value(0)
            for name in DRIVE:
                if name in outputs:
                    outputs[name].value(state[name])
            sleep_ms(2)
            return tuple(sense[name].value() for name in READ)

        if mode == "L ONLY":
            print("L OK, steady samples:", exercise(sample))
        else:
            state = input("Input stimulus ZERO / AZ+ / AZ- / SH+ / SH-: ")
            if state not in ("ZERO", "AZ+", "AZ-", "SH+", "SH-"):
                return
            readings = interfaces()
            for channel in ("AZ", "SH"):
                name = channel + "_OK"
                if sense[name].value() != int(not state.startswith(channel)):
                    raise ValueError("E04 " + name)
            coupled(sample, state == "ZERO")
            check_adc(state, readings)
            print("CHAIN OK:", state, "- compare with meter, check PHY separately")
    finally:
        for name in ("PWM", "ARM") + DRIVE:
            if name in outputs:
                outputs[name].value(0)
        for pin in outputs.values():
            pin.init(Pin.IN, Pin.PULL_DOWN)
