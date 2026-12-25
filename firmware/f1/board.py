"""Pin mapping for F1 and bounded ADC/I²C transfers on MicroPython ESP32-S3."""

from firmware.f1.motion import ROT, SHUT

DRIVE_PINS = ((21, 16, 47), (42, 41, 15))
ADC_PINS = (1, 8, 2, 4, 5)
WDI_PIN = 48
INHIBIT_PIN = 6
PROBE_PIN = 38
AZ_PINS = (39, 40)
SPI_PINS = (10, 12, 11, 13)
WIZ_RESET_PIN = 14
UART_PINS = (17, 18)
# A text kept in flash, such as the last fault, is cut to this many bytes.
TEXT_BYTES = 32
# ODR marks a configured MCP23017 and keeps INTA on TP29 active low under R334. A chip reset on
# its own clears it.
IOCON = 0x04


class Memory:
    """Flags that must outlive a restart or a power loss, in an ESP32 NVS namespace.

    Writes wait for flush(), which the loop calls after the outputs: a flash erase can take tens
    of ms and must not hold back a cut. A key that cannot be read comes back as None. A failed
    write stays queued and shows in error, and the next set() tries it again. get() answers what
    flash held at boot or what a commit since confirmed.
    """

    def __init__(self, open_nvs):
        self.writes, self.flashed, self.error, self.stalled = {}, {}, 0, False
        try:
            self.nvs = open_nvs()
        except OSError as error:
            self.nvs, self.error = None, error.args[0]

    def get(self, key):
        if key not in self.flashed:
            self.flashed[key] = None if self.nvs is None else self.found(self.nvs.get_i32, key)
        return self.flashed[key]

    def set(self, key, value):
        self.writes[key], self.stalled = value, False

    def text(self, key):
        buffer = bytearray(TEXT_BYTES)
        length = None if self.nvs is None else self.found(self.nvs.get_blob, key, buffer)
        return bytes(buffer[: length or 0]).decode()

    def set_text(self, key, value):
        self.set(key, value.encode()[:TEXT_BYTES])

    def saved(self, key):
        return key not in self.writes

    def flush(self):
        if not self.writes or self.stalled:
            return
        if self.nvs is None:
            # The namespace did not open at boot: nothing is written and the writes stay unsaved.
            self.stalled = True
            return
        try:
            for key, value in self.writes.items():
                write = self.nvs.set_blob if isinstance(value, bytes) else self.nvs.set_i32
                write(key, value)
            self.nvs.commit()
        except OSError as error:
            # The loop and its status stay up. The writes wait in RAM for the next set().
            self.error, self.stalled = error.args[0], True
            return
        self.flashed.update(self.writes)
        self.writes, self.error = {}, 0

    def found(self, read, *args):
        try:
            return read(*args)
        except OSError as error:
            # ESP_ERR_NVS_NOT_FOUND is a key never written. Any other error shows in the status.
            if error.args[0] != -0x1102:
                self.error = error.args[0]
            return None


class MCP23017:
    """INTA reaches only TP29. The loop reads the BTS_FAULT capture with the inputs every cycle.

    read() packs the pendant and contacts active in bits 0-5, BTS_FAULT in bit 6, its captured
    rising edge in bit 7 and ROT_CONNECTED in bit 8.
    """

    ADDR = 0x20

    def __init__(self, bus):
        self.bus = bus
        self.last = None
        self.set_outputs(0, 0)
        self.write(0x00, 0x7F)
        self.write(0x01, 0x40)
        # Interrupt on any change of GPA6. INTCAP keeps the level of the first change only.
        self.write(0x08, 0)
        self.write(0x04, 0x40)
        self.write(0x0A, IOCON)

    def write(self, register, *values):
        self.bus.writeto_mem(self.ADDR, register, bytes(values))

    def set_outputs(self, port_a, port_b):
        if (port_a, port_b) != self.last:
            self.write(0x14, port_a, port_b)
            self.last = (port_a, port_b)

    def read(self):
        # IOCON to GPIOB in one transfer, so the capture is read before the live level.
        data = self.bus.readfrom_mem(self.ADDR, 0x0A, 10)
        if data[0] != IOCON:
            # Directions, OLAT and the BTS_FAULT capture are back at reset: start over.
            raise OSError("MCP23017 reset")
        flags, _, captured, _, port_a, port_b = data[4:]
        return (
            ~port_a & 0x3F | port_a & 0x40 | (flags & captured & 0x40) << 1 | (port_b & 0x40) << 2
        )


class Board:
    def __init__(self, machine, clock, cfg, open_nvs):
        self.machine, self.clock, self.cfg = machine, clock, cfg
        self.memory = Memory(open_nvs)
        pin = machine.Pin
        self.en = [pin(group[2], pin.OUT, value=0) for group in DRIVE_PINS]
        self.wdi = pin(WDI_PIN, pin.OUT, value=0)
        # BRIDGE_OE_N through a divider: high while V5 is present means the watchdog holds HCT off.
        self.inhibit = pin(INHIBIT_PIN, pin.IN, None)
        self.probe = pin(PROBE_PIN, pin.OUT, value=0)
        self.issued = (0, 0)
        # Enable the GPIO input path before LEDC connects its separate output path.
        self.pwm_pins = [
            tuple(pin(number, pin.IN, None) for number in group[:2]) for group in DRIVE_PINS
        ]
        self.pwm = [
            tuple(machine.PWM(channel, freq=cfg["pwm_hz"], duty_u16=0) for channel in group)
            for group in self.pwm_pins
        ]
        self.pwm_sync = False
        self.az_a, self.az_b = [pin(number, pin.IN, None) for number in AZ_PINS]
        self.adc = [machine.ADC(pin(number), atten=machine.ADC.ATTN_11DB) for number in ADC_PINS]
        # ESP-IDF rounds the timeout down to 10 ms ticks: below 20 ms a sound read times out.
        self.bus = machine.I2C(0, sda=pin(7), scl=pin(9), freq=100000, timeout=20000)
        self.io = None
        self.i2c_retry = 0
        self.channel = self.selected = self.selected_at = 0

    def inputs(self, now):
        try:
            if self.io is None and now >= self.i2c_retry:
                self.io = MCP23017(self.bus)
                self.selected, self.selected_at = 0, self.clock.ticks_ms()
            if self.io is not None:
                return self.io.read()
        except OSError:
            self.io, self.i2c_retry = None, now + 500
        return None

    def diagnostic(self):
        """GPIO5 behind U56: settle after an address change, drop the first sample, keep the next."""
        settled = self.clock.ticks_diff(self.clock.ticks_ms(), self.selected_at)
        if self.io is None or settled < self.cfg["diag_settle_ms"]:
            return None
        adc = self.adc[4]
        adc.read_uv()
        mv = adc.read_uv() // 1000
        if self.selected < 2 and mv < self.cfg["ntc_fine_mv"]:
            # The hot end of an NTC moves 1.6-3 mV/K, inside the 11 dB error.
            adc.init(atten=self.machine.ADC.ATTN_0DB)
            adc.read_uv()
            mv = adc.read_uv() // 1000
            adc.init(atten=self.machine.ADC.ATTN_11DB)
        sample = self.selected, mv
        self.channel = (self.selected + 1) % 4
        return sample

    def accessory(self, now, value):
        """False when the write failed: the expander is lost from this cycle on."""
        # DIAG_SEL0 is GPA7 and DIAG_SEL1 is GPB7, next to the accessory outputs on GPB0-5.
        try:
            if self.io is not None:
                self.io.set_outputs((self.channel & 1) << 7, value | (self.channel & 2) << 6)
                if self.selected != self.channel:
                    self.selected, self.selected_at = self.channel, self.clock.ticks_ms()
        except OSError:
            self.io, self.i2c_retry = None, now + 500
            return False
        return True

    def attach(self):
        self.encoder = self.machine.Encoder(0, self.az_a, self.az_b, phases=4, filter_ns=1000)
        self.a_counter = self.machine.Counter(1, self.az_a, filter_ns=1000)
        self.b_counter = self.machine.Counter(2, self.az_b, filter_ns=1000)
        # ESP-IDF PCNT enables pull-ups. The 50 µA AZ phototransistors cannot pull them below VIL.
        for pin in (self.az_a, self.az_b):
            pin.init(pin.IN, None)

    def encoder_state(self):
        # Each PCNT unit latches its own register. Sampling counters separately never clears an edge.
        return (
            self.encoder.value() & 0xFFFFFF,
            self.a_counter.value() & 0xFFFFFF,
            self.b_counter.value() & 0xFFFFFF,
        )

    def outputs(self, demand):
        if demand[ROT] and demand[SHUT]:
            demand = (0, 0)
        if demand == self.issued:
            return
        for axis, duty in enumerate(demand):
            if not duty or self.issued[axis] * duty <= 0:
                self.en[axis](0)
        for axis, duty in enumerate(demand):
            previous = self.issued[axis]
            if previous == duty:
                continue
            if duty == 0 or previous * duty <= 0:
                for channel in self.pwm[axis]:
                    channel.duty_u16(0)
            if duty:
                # Fractional ramp steps give a float duty, and duty_u16 takes only an int.
                self.pwm[axis][duty < 0].duty_u16(int(abs(duty) * 65535 // 100))
        for axis, duty in enumerate(demand):
            if duty and self.issued[axis] * duty <= 0:
                self.en[axis](1)
        self.issued = demand

    def safe(self):
        self.wdi(0)
        for enable in self.en:
            enable(0)
        for pair in self.pwm:
            for channel in pair:
                channel.duty_u16(0)
        self.issued = (0, 0)
        self.probe(0)
        self.accessory(0, 0)

    def current_window(self, axis):
        duty = self.issued[axis]
        clock = self.clock
        period = 1000000 // self.cfg["pwm_hz"]
        pin = self.pwm_pins[axis][duty < 0]
        if 10 <= abs(duty) <= 90:
            start = clock.ticks_us()
            previous = pin()
            while clock.ticks_diff(clock.ticks_us(), start) < period * 2:
                level = pin()
                if level and not previous:
                    self.pwm_sync = True
                    break
                previous = level
        adc = self.adc[axis]
        start = clock.ticks_us()
        values = [adc.read_uv()]
        while clock.ticks_diff(clock.ticks_us(), start) < period:
            clock.sleep_us(21)
            values.append(adc.read_uv())
        return values

    def sample(self, axis):
        vm = self.adc[2].read_uv() * self.cfg["vm_multiplier"] // 1000
        currents, peaks, raw = [], [], []
        valid = True
        self.pwm_sync = False
        for channel in (ROT, SHUT):
            adc = self.adc[channel]
            if channel == axis and self.issued[channel]:
                values = self.current_window(channel)
            else:
                values = [adc.read_uv()]
            low, high = self.cfg["current_adc_uv"]
            valid = valid and min(values) >= low and max(values) <= high
            zero = self.cfg["current_zero_uv"][channel]
            slope = self.cfg["current_uv_per_amp"][channel]
            sign = self.cfg["current_sign"][channel]
            mean = sum(values) // len(values)
            raw.append(mean)
            currents.append(sign * (mean - zero) * 1000 // slope)
            peaks.append(max(abs(min(values) - zero), abs(max(values) - zero)) * 1000 // slope)
        return vm, tuple(currents), tuple(peaks), tuple(raw), valid
