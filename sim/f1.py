"""Whole F1 board and DDW dome under the unmodified ESP32-S3 firmware, in simulated time.

The fake begins at the MicroPython hardware API: pins, PWM, ADC, I2C, SPI, UART, PCNT, WDT and
ticks. board.py, site.py and the app.py loop run above it as on the controller. Each physical
step checks the safety invariants and raises Violation at once.
"""

import json
from contextlib import redirect_stdout
from io import StringIO
from math import exp, floor, sqrt
from types import SimpleNamespace

from firmware.f1.app import start
from firmware.f1.board import (
    ADC_PINS,
    AZ_PINS,
    DRIVE_PINS,
    INHIBIT_PIN,
    PROBE_PIN,
    WDI_PIN,
    WIZ_RESET_PIN,
)
from firmware.f1.motion import ROT, SHUT
from firmware.sensors import delta
from firmware.wire import decode, frame

TICKS = 1 << 30
STEP_US = 1000
CS_PIN = 10
PEER = bytes((192, 168, 44, 10))
# hardware/f1/firmware-contract.md: watchdog window 0.20-0.45 s, WD levels, divider scales and
# the NTC divider. hardware/f1/design.md: VM capacitance at -20 % with and without CE2, the J1
# limit for an unreset DLED (its OVP is not specified), the 0.5 mH winding example and the
# two-node bridge heat model. Motor, dome and shutter figures are assumptions, as is is_flag_a:
# kILIS at its 5000 bound lifts IS over the BTS_FAULT threshold near 16.5 A. WD2 drops
# wd_skew_ms after WD1.
PLANT = dict(
    psu_v=12.0,
    ovp_v=13.3,
    source_ohm=0.02,
    local_f=352e-6,
    total_f=2112e-6,
    winding_h=0.5e-3,
    wdi_trip_ms=450,
    wdi_charge_ms=150,
    boot_ms=1200,
    gc_ms=1,
    flash_ms=5,
    trip_a=18.0,
    trip_ms=20,
    ambient_c=50.0,
    bts_mohm=18.0,
    tab_k_per_w=33.2,
    tab_ms=19920,
    junction_k_per_w=1.8,
    tj_max_c=125.0,
    is_flag_a=16.5,
    wd_high_mv=2700,
    wd_low_mv=300,
    wd_skew_ms=0,
    rot_ohm=0.6,
    rot_ke=1.65,
    rot_friction_a=7.0,
    rot_gain=3.0,
    shut_ohm=1.0,
    shut_ke=37.6,
    shut_friction_a=2.5,
    shut_gain=0.5,
    plate_deg=2.0,
    ticks_per_turn=1440,
)
SITE = dict(
    bench_verified=True,
    ticks_per_turn=1440,
    # A step and its coast, about 3.3°, must land inside the 4° of the plates.
    seek_step_ticks=6,
    # The pace commissioning would measure on the model: 1/rot_ke and half of rot_ohm.
    rot_deg_s_per_v=0.606,
    rot_pair_mohm=300,
    ip="192.168.44.20",
    lan_peer="192.168.44.10",
)
# Plate ΔADC midpoints and half-widths at the ±50 µA leakage bound of hardware/f1/plates.py.
SPANS = dict(away=(898, 14), home=(712, 14), closed=(331.5, 6.5))
WATCHED = (DRIVE_PINS[ROT][2], DRIVE_PINS[SHUT][2], PROBE_PIN)
INPUTS = ("cw", "ccw", "open", "close", "b5", "contact")


class Violation(AssertionError):
    """A safety invariant broke. The scenario stops at the offending instant."""


class Reset(Exception):
    """The ESP32 restarts. The firmware call in progress never returns."""


def bound(cls, plant):
    return type(cls.__name__, (cls,), dict(plant=plant))


class Pin:
    IN, OUT, OPEN_DRAIN, PULL_UP, PULL_DOWN = 1, 3, 7, 1, 2

    def __init__(self, number, mode=-1, pull=-1, value=None):
        self.number = number
        self.init(mode, pull, value)

    def init(self, mode=-1, pull=-1, value=None):
        state = self.plant.pins.setdefault(self.number, dict(mode=None, pull=None, value=0))
        if mode != -1:
            state["mode"] = mode
        if pull != -1:
            state["pull"] = pull
        if value is not None:
            self.plant.write(self.number, value)

    def __call__(self, value=None):
        if value is None:
            return self.plant.read(self.number)
        self.plant.write(self.number, value)


class PWM:
    def __init__(self, pin, freq, duty_u16):
        if type(freq) is not int:
            raise TypeError("can't convert float to int")
        self.number = pin.number
        self.plant.periods[self.number] = 1000000 // freq
        self.duty_u16(duty_u16)

    def duty_u16(self, value):
        if type(value) is not int:
            raise TypeError("can't convert float to int")
        self.plant.pwm[self.number] = value
        self.plant.check_outputs()


class ADC:
    """ESP32-S3 calibrated ranges: 0 dB ends at 850 mV and 11 dB at 2900 mV."""

    ATTN_0DB, ATTN_11DB = 0, 3

    def __init__(self, pin, atten):
        self.number = pin.number
        self.init(atten)

    def init(self, atten):
        self.top = 0.85 if atten == self.ATTN_0DB else 2.9

    def read_uv(self):
        self.plant.advance(10)
        return min(self.plant.adc(self.number), int(self.top * 1e6))


class Quadrature:
    table = (0, 1, -1, 2, -1, 0, 2, 1, 1, 2, 0, -1, 2, -1, 1, 0)

    def __init__(self, initial):
        self.prev = initial
        self.count = 0
        self.edges_a = self.edges_b = 0
        self.error = False

    def edge(self, state):
        # Monotonic counters retain activity even when +1 and -1 cancel before the next poll.
        changed = self.prev ^ state
        if changed & 2:
            self.edges_a = (self.edges_a + 1) & 0xFFFFFF
        if changed & 1:
            self.edges_b = (self.edges_b + 1) & 0xFFFFFF
        change = self.table[self.prev * 4 + state]
        self.prev = state
        if change == 2:
            self.error = True
        else:
            self.count = (self.count + change) & 0xFFFFFF


class Unit:
    """ESP32 PCNT: x4 quadrature or rising edges of one input. Creating it enables pull-ups."""

    def __init__(self, plant, pins):
        self.numbers = [pin.number for pin in pins]
        for number in self.numbers:
            plant.pins[number]["pull"] = Pin.PULL_UP
        self.quadrature = Quadrature(plant.ab) if len(pins) == 2 else None
        self.count = 0

    def edge(self, previous, state):
        if self.quadrature is not None:
            self.quadrature.edge(state)
            self.count = self.quadrature.count
        elif AZ_PINS.index(self.numbers[0]) == 0:
            self.count += state >> 1 and not previous >> 1
        else:
            self.count += state & 1 and not previous & 1

    def value(self):
        return self.count


class Clock:
    """MicroPython time over the plant's microsecond counter. ticks_ms wraps 20 s in."""

    def __init__(self, plant):
        self.plant = plant

    def ticks_ms(self):
        return (self.plant.us // 1000 - 20000) % TICKS

    def ticks_us(self):
        self.plant.advance(50)
        return self.plant.us % TICKS

    def ticks_diff(self, a, b):
        return (a - b + TICKS // 2) % TICKS - TICKS // 2

    def sleep_ms(self, ms):
        self.plant.advance(ms * 1000)

    def sleep_us(self, us):
        self.plant.advance(us)


class Expander:
    """MCP23017 at 0x20 by the Rev 8 map. INTA ends at TP29, so a GPA6 change waits in INTF/INTCAP.

    GPA7 and GPB7 address U56. Its output settles 5 ms after a change and the first conversion
    after that still holds the previous channel.
    """

    def __init__(self, plant):
        self.plant = plant
        self.nack_reads = self.nack_writes = 0
        self.reset()

    def reset(self):
        self.registers = dict.fromkeys(range(0x16), 0)
        self.registers.update({0x00: 0xFF, 0x01: 0xFF})
        self.selected_at, self.conversions, self.held_mv = 0, 0, 0

    def writeto_mem(self, address, register, data):
        if address != 0x20 or self.nack_writes:
            self.nack_writes = max(0, self.nack_writes - 1)
            raise OSError(19)
        before = self.channel()
        for offset, value in enumerate(data):
            self.registers[register + offset] = value
        if self.channel() != before:
            self.selected_at, self.conversions = self.plant.us, 0

    def readfrom_mem(self, address, register, length):
        if address != 0x20 or self.nack_reads:
            self.nack_reads = max(0, self.nack_reads - 1)
            raise OSError(19)
        assert register == 0x0A and length == 10
        registers = self.registers
        flags, captured, iocon = registers[0x0E], registers[0x10], registers[0x0A]
        registers[0x0E] = 0
        return bytes(
            (iocon, iocon, registers[0x0C], registers[0x0D], flags, 0, captured, 0, *self.ports())
        )

    def ports(self):
        plant = self.plant
        pins_a = sum(1 << bit for bit, name in enumerate(INPUTS) if name not in plant.held)
        pins_a |= 0x40 * plant.driver_flag()
        pins_b = 0x40 * plant.rot_connected()
        return [
            pins & self.registers[iodir] | self.registers[olat] & ~self.registers[iodir] & 0xFF
            for pins, iodir, olat in ((pins_a, 0x00, 0x14), (pins_b, 0x01, 0x15))
        ]

    def edge(self, level):
        if self.registers[0x04] & 0x40 and not self.registers[0x0E] & 0x40:
            self.registers[0x0E] = 0x40
            self.registers[0x10] = self.ports()[0] & ~0x40 | 0x40 * level

    def interrupt_level(self):
        """TP29, I2C_INT_N under R334. ODR overrides INTPOL; an active driver follows INTPOL."""
        active_high = self.registers[0x0A] & 0x06 == 0x02
        return bool(self.registers[0x0E]) == active_high

    def channel(self):
        driven = [
            self.registers[olat] & ~self.registers[iodir] & 0x80
            for iodir, olat in ((0, 0x14), (1, 0x15))
        ]
        return bool(driven[0]) | bool(driven[1]) << 1

    def diagnostic(self):
        if self.plant.us - self.selected_at >= 5000:
            self.conversions += 1
        if self.conversions >= 2:
            self.held_mv = self.plant.diagnostic(self.channel())
        return self.held_mv

    def outputs(self):
        return self.registers[0x15] & ~self.registers[0x01] & 0x3F


class Flash:
    """ESP32 NVS namespace: i32 and blob keys survive resets and power loss once committed."""

    def __init__(self, plant):
        self.plant = plant
        self.stored, self.pending = {}, {}

    def get_i32(self, key):
        values = dict(self.stored, **self.pending)
        if key not in values:
            raise OSError(-0x1102, "ESP_ERR_NVS_NOT_FOUND")
        return values[key]

    def set_i32(self, key, value):
        if self.plant.faults["nvs"] == "full":
            raise OSError(-0x1105, "ESP_ERR_NVS_NOT_ENOUGH_SPACE")
        self.pending[key] = value

    def get_blob(self, key, buffer):
        value = self.get_i32(key)
        buffer[: len(value)] = value
        return len(value)

    set_blob = set_i32

    def commit(self):
        self.plant.advance(self.plant.figures["flash_ms"] * 1000)
        self.stored.update(self.pending)
        self.pending = {}


class Wiz:
    """W5500 behind SPI: common block, two TCP sockets and their 2 KB rings.

    RSTn has R81 10 kΩ and C39 1 µF. A low pulse of at least 500 µs resets the chip, which answers
    11 ms after release (RC rise and PLL lock). A hung chip ignores SPI until that reset.
    """

    def __init__(self, plant):
        self.plant = plant
        self.link = True
        self.hung = False
        self.header, self.address = False, 0
        self.held_since, self.ready_at, self.resets = None, 0, 0
        self.reset()

    def reset(self):
        self.common = bytearray(0x40)
        self.common[0x39] = 4
        self.sockets = [
            dict(regs=bytearray(0x30), state=0, tx=bytearray(2048), rx=bytearray(2048), out=b"")
            for _ in range(2)
        ]

    def hold(self, low):
        us = self.plant.us
        if low:
            self.held_since = us
        elif self.held_since is not None:
            if us - self.held_since >= 500:
                self.reset()
                self.hung, self.ready_at = False, us + 11000
                self.resets += 1
            self.held_since = None

    def silent(self):
        return (
            self.plant.faults["w5500"]
            or self.hung
            or self.held_since is not None
            or self.plant.us < self.ready_at
        )

    def select(self, active):
        self.header = None if active else False

    def write(self, data):
        if self.silent():
            return
        if self.header is None:
            self.header = data[2]
            self.address = data[0] << 8 | data[1]
            data = data[3:]
        for byte in data:
            self.store(self.header >> 3, self.address, byte)
            self.address += 1

    def read(self, length):
        if self.silent():
            return bytes(length)
        start, self.address = self.address, self.address + length
        return bytes(self.load(self.header >> 3, start + i) for i in range(length))

    def socket(self, block):
        return self.sockets[(block - 1) // 4], (block - 1) % 4

    def store(self, block, address, byte):
        if block == 0:
            if address == 0 and byte & 0x80:
                self.reset()
            else:
                self.common[address] = byte
            return
        socket, kind = self.socket(block)
        if kind == 1:
            socket["tx"][address % 2048] = byte
        elif address == 0x01:
            self.execute(socket, byte)
        elif address == 0x02:
            socket["regs"][2] &= ~byte
        else:
            socket["regs"][address] = byte

    def load(self, block, address):
        if block == 0:
            return self.common[address] | (address == 0x2E and self.link)
        socket, kind = self.socket(block)
        if kind == 2:
            return socket["rx"][address % 2048]
        regs = socket["regs"]
        if address == 0x03:
            return socket["state"]
        if address in (0x20, 0x21):
            return (2048).to_bytes(2, "big")[address - 0x20]
        if address in (0x26, 0x27):
            used = (self.word(regs, 0x2A) - self.word(regs, 0x28)) % 65536
            return used.to_bytes(2, "big")[address - 0x26]
        return regs[address] if address != 0x01 else 0

    @staticmethod
    def word(regs, address):
        return regs[address] << 8 | regs[address + 1]

    def execute(self, socket, command):
        regs = socket["regs"]
        if command == 0x01 and regs[0] & 0x0F == 1:
            socket["state"] = 0x13
        elif command == 0x02:
            socket["state"] = 0x14
        elif command == 0x10:
            socket["state"] = 0
        elif command == 0x20:
            start, end = self.word(regs, 0x22), self.word(regs, 0x24)
            length = (end - start) % 65536
            socket["out"] += bytes(socket["tx"][(start + i) % 2048] for i in range(length))
            regs[0x22:0x24] = regs[0x24:0x26]
            regs[2] |= 0x10

    def connect(self, index):
        socket = self.sockets[index]
        if socket["state"] != 0x14 or not self.link:
            return False
        socket["state"], socket["out"] = 0x17, b""
        socket["regs"][0x0C:0x10] = PEER
        return True

    def send(self, index, data):
        socket = self.sockets[index]
        regs = socket["regs"]
        end = self.word(regs, 0x2A)
        for offset, byte in enumerate(data):
            socket["rx"][(end + offset) % 2048] = byte
        regs[0x2A:0x2C] = ((end + len(data)) % 65536).to_bytes(2, "big")

    def established(self, index):
        return self.sockets[index]["state"] == 0x17

    def hang_up(self, index):
        if self.established(index):
            self.sockets[index]["state"] = 0x1C


class Handset:
    """AudioStar on the UART: answers :GR# with a fixed right ascension."""

    def __init__(self):
        self.pending = self.reply = b""

    def write(self, data):
        self.pending += data
        if b"#" in self.pending:
            command, _, self.pending = self.pending.partition(b"#")
            self.reply += b"12:34:56#" if command == b":GR" else b""
        return len(data)

    def any(self):
        return len(self.reply)

    def read(self, count):
        data, self.reply = self.reply[:count], self.reply[count:]
        return data


class Server:
    """The observatory PC on socket 0: one framed request per period, LAN token echoed."""

    def __init__(self, plant):
        self.plant = plant
        self.online = True
        self.sessions = 0
        self.queue, self.replies = [], []
        self.status = self.session = self.sent = None
        self.due = self.heard = 0

    def step(self, now):
        wiz = self.plant.wiz
        if self.session is not None and not wiz.established(0):
            self.session = None
        if not self.online:
            return
        if self.session is None:
            if wiz.connect(0):
                self.plant.note("server connected")
                self.sessions += 1
                self.session, self.seq, self.token = "f1%06x" % self.sessions, 0, None
                self.request(now, f"{self.session},0,0,", "")
            return
        socket = wiz.sockets[0]
        if b"\n" in socket["out"]:
            line, _, socket["out"] = socket["out"].partition(b"\n")
            self.status = json.loads(decode(line))
            self.token = self.status["token"]
            self.replies.append((self.sent[1], self.status["reply"]))
            self.sent, self.heard = None, now
        elif self.sent is not None and now - self.sent[0] > 500:
            self.plant.note(f"server timed out waiting for {self.sent[1] or 'status'}")
            wiz.hang_up(0)
        elif self.sent is None and now >= self.due:
            command = self.queue.pop(0) if self.queue else ""
            self.seq += 1
            body = f"{self.session},{self.seq},1,{self.token},{command}"
            self.request(now, body, command)

    def request(self, now, body, command):
        self.plant.wiz.send(0, frame(body))
        self.sent, self.due = (now, command), now + 1000


class Plant:
    """F1 with its four BTS7960B, the DDW dome and the 12 V supply, stepped every millisecond."""

    def __init__(self, **figures):
        self.figures = dict(PLANT, **figures)
        self.us = self.stepped = 0
        self.clock = Clock(self)
        self.expander, self.wiz, self.handset = Expander(self), Wiz(self), Handset()
        self.held, self.trace, self.regen = set(), [], []
        self.az = 0.0
        self.speed = [0.0, 0.0]
        self.shutter = 0.0
        self.wheel = 0.0
        self.amps = [0.0, 0.0]
        self.rot_split = (0.0, 0.0)
        self.psu = True
        self.all_stop = False
        self.selector, self.reverse = ["board", "board"], [0, 0]
        self.vm = self.figures["psu_v"]
        self.sensor = [dict(stuck=False, offset_a=0.0, sign=1) for _ in (ROT, SHUT)]
        self.ntc = [dict(fault="", offset_k=0.0) for _ in (ROT, SHUT)]
        self.faults = dict(
            dead_a=False,
            dead_b=False,
            cable=False,
            slip=0.0,
            jam=False,
            open_motor=False,
            watchdog=False,
            wd_stuck=None,
            wd_switch=None,
            driver=None,
            open_rot=False,
            open_shut=False,
            plates=False,
            nvs=None,
            spi=False,
            uart=False,
            w5500=False,
        )
        self.leak_ua = 0
        self.plate_span = None
        self.pause_ms = 0
        self.over = [0, 0]
        self.tab = [0.0, 0.0]
        self.hct = self.flag = False
        self.wd = [False, False]
        self.wdi_edge = self.wdi_run = -(10**12)
        self.enabled = [False, False]
        self.direction = [0, 0]
        self.flash = Flash(self)
        self.esp_reset()

    def note(self, text):
        self.trace.append((self.us // 1000, text))

    def esp_reset(self):
        self.pins, self.pwm, self.periods, self.units = {}, {}, {}, []
        self.wdt = None
        self.flash.pending = {}
        self.q = floor(self.wheel * self.figures["ticks_per_turn"] / 360)
        self.ab = self.levels()

    def machine(self):
        return SimpleNamespace(
            Pin=bound(Pin, self),
            PWM=bound(PWM, self),
            ADC=bound(ADC, self),
            I2C=lambda *_, **__: self.expander,
            SPI=self.spi,
            UART=self.uart,
            Encoder=lambda _, a, b, **__: self.unit(a, b),
            Counter=lambda _, pin, **__: self.unit(pin),
            WDT=self.arm,
            reset=self.soft_reset,
            unique_id=lambda: b"\x24\x6f\x28\x01\x02\x03",
        )

    def spi(self, *_, **__):
        if self.faults["spi"]:
            raise OSError(19, "ENODEV")
        return self.wiz

    def uart(self, *_, **__):
        if self.faults["uart"]:
            raise OSError(19, "ENODEV")
        return self.handset

    def open_flash(self):
        if self.faults["nvs"] == "open":
            raise OSError(-0x1101, "ESP_ERR_NVS_NOT_INITIALIZED")
        return self.flash

    def unit(self, *pins):
        self.units.append(Unit(self, pins))
        self.sense()
        return self.units[-1]

    def arm(self, timeout):
        self.wdt = [timeout * 1000, self.us]
        return SimpleNamespace(feed=lambda: self.wdt.__setitem__(1, self.us))

    def level(self, number):
        state = self.pins.get(number)
        return bool(state and state["mode"] == Pin.OUT and state["value"])

    def write(self, number, value):
        state = self.pins[number]
        previous, state["value"] = state["value"], int(bool(value))
        if number == CS_PIN:
            self.wiz.select(not value)
        elif number == WIZ_RESET_PIN:
            if state["mode"] != Pin.OPEN_DRAIN:
                raise Violation("W5500 RSTn driven push-pull")
            self.wiz.hold(not value)
        elif number == WDI_PIN and state["value"] != previous:
            if self.us - self.wdi_edge > self.figures["wdi_trip_ms"] * 1000:
                self.wdi_run = self.us
            self.wdi_edge = self.us
        elif number in WATCHED:
            self.check_outputs()

    def read(self, number):
        if number in AZ_PINS:
            return self.ab >> (1 - AZ_PINS.index(number)) & 1
        if number == INHIBIT_PIN:
            return int(self.psu and not self.hct)
        if number in self.pwm:
            period = self.periods[number]
            return int(self.us % period < self.pwm[number] * period // 65536)
        return self.pins[number]["value"]

    def adc(self, number):
        channel = ADC_PINS.index(number)
        if channel == 2:
            volts = self.vm * 10 / 110
        elif channel == 3:
            volts = self.plates() / 1000
        elif channel == 4:
            volts = self.expander.diagnostic() / 1000
        else:
            sensor = self.sensor[channel]
            amps = 0.0 if sensor["stuck"] else sensor["sign"] * self.amps[channel]
            acs = min(5.0, max(0.0, 2.5 + 0.1 * (amps + sensor["offset_a"])))
            volts = acs * 13.3 / 23.3
        return int(volts * 1e6)

    def diagnostic(self, channel):
        if channel >= 2:
            return self.figures["wd_high_mv" if self.wd[channel - 2] else "wd_low_mv"]
        ntc = self.ntc[channel]
        if ntc["fault"]:
            return 3300 if ntc["fault"] == "open" else 143
        kelvin = self.figures["ambient_c"] + self.tab[channel] + ntc["offset_k"] + 273.15
        ohms = 10000 * exp(3430 * (1 / kelvin - 1 / 298.15))
        return 3300 * (ohms + 1000) / (ohms + 23000)

    def driver_flag(self):
        # A BTS in fault sources IS with INH high. Near the trip IS follows the load over the threshold.
        faulted = self.faults["driver"]
        if faulted is not None and self.hct and self.level(DRIVE_PINS[faulted][2]):
            return True
        return any(
            self.enabled[axis] and abs(self.amps[axis]) >= self.figures["is_flag_a"]
            for axis in (ROT, SHUT)
        )

    def rot_connected(self):
        # The comparator sees J3 through the winding only while the ROT bridge sits at INH=0.
        inh = self.hct and self.level(DRIVE_PINS[ROT][2])
        return self.selector[ROT] == "board" and not inh and not self.faults["open_rot"]

    def hand(self, axis):
        direction = self.reverse[axis]
        return direction != 0 and self.vm > 0, float(direction > 0), float(direction < 0)

    def at_home(self):
        return abs(delta(self.az)) <= self.figures["plate_deg"]

    def plates(self):
        if any(self.enabled):
            return 3100
        if self.vm < 5:
            return 200 + self.level(PROBE_PIN) * 100
        if self.plate_span is not None:
            span = self.plate_span
        else:
            manual = self.selector[SHUT] == "manual"
            away = manual or not self.at_home() or self.faults["plates"]
            state = "away" if away else "closed" if self.shutter <= 0 else "home"
            middle, half = SPANS[state]
            span = middle + self.leak_ua / 50 * half
        return 200 + self.level(PROBE_PIN) * span

    def levels(self):
        state = (0, 1, 3, 2)[self.q % 4]
        a, b = state >> 1, state & 1
        faults, pulls = self.faults, [self.pins.get(n, {}).get("pull") for n in AZ_PINS]
        a |= faults["dead_a"] or faults["cable"] or pulls[0] == Pin.PULL_UP
        b |= faults["dead_b"] or faults["cable"] or pulls[1] == Pin.PULL_UP
        return a << 1 | b

    def sense(self):
        state = self.levels()
        if state != self.ab:
            for unit in self.units:
                unit.edge(self.ab, state)
            self.ab = state

    def bridge(self, axis):
        # Without the watchdog the pull-downs hold IN and INH low. A BTS in fault floats its output.
        if not self.psu or not self.hct or self.faults["driver"] == axis:
            return 0, 0.0, 0.0
        rpwm, lpwm, en = DRIVE_PINS[axis]
        return self.level(en), self.pwm.get(rpwm, 0) / 65535, self.pwm.get(lpwm, 0) / 65535

    def check_outputs(self, bridges=None):
        enabled = [self.level(DRIVE_PINS[axis][2]) for axis in (ROT, SHUT)]
        if all(enabled):
            raise Violation("both bridges enabled")
        if not self.hct:
            return
        if self.level(PROBE_PIN) and any(enabled):
            raise Violation("plates probed with a bridge enabled")
        for axis, (en, right, left) in enumerate(bridges or map(self.bridge, (ROT, SHUT))):
            if en and self.selector[axis] == "manual":
                raise Violation(f"axis {axis} bridge enabled with its selector on hand")
            if en and right == left == 0 and (abs(self.amps[axis]) > 0.5 or self.speed[axis]):
                raise Violation(f"axis {axis} braking with EN high and both PWM low")
            direction = (right > left) - (left > right)
            if en and direction and self.direction[axis] == -direction and self.enabled[axis]:
                raise Violation(f"axis {axis} reversed without coasting")
            if en and direction * self.speed[axis] < -1e-3:
                raise Violation(f"axis {axis} driven against its motion")
            if axis == SHUT and en and direction and not self.at_home():
                raise Violation("shutter driven away from HOME")

    def advance(self, us):
        self.us += us
        while self.us - self.stepped >= STEP_US:
            self.stepped += STEP_US
            self.physics(STEP_US / 1e6)

    def physics(self, dt):
        f = self.figures
        alive = (
            self.psu
            and not self.faults["watchdog"]
            and self.us - self.wdi_run >= f["wdi_charge_ms"] * 1000
        )
        self.wd = [
            alive
            and self.us - self.wdi_edge <= (f["wdi_trip_ms"] + f["wd_skew_ms"] * n) * 1000
            or self.psu
            and self.faults["wd_stuck"] == n
            for n in (0, 1)
        ]
        alive = all(wd or self.faults["wd_switch"] == n for n, wd in enumerate(self.wd))
        if alive != self.hct:
            self.note("watchdog enables HCT" if alive else "watchdog cuts the bridges")
            if alive and any(self.level(DRIVE_PINS[axis][2]) for axis in (ROT, SHUT)):
                raise Violation("WDI resumed while the firmware still commanded EN")
        self.hct = alive
        bridges = [self.bridge(ROT), self.bridge(SHUT)]
        for axis, (en, right, left) in enumerate(bridges):
            if self.enabled[axis] and not en:
                self.dump(axis)
            self.enabled[axis] = bool(en)
            direction = (right > left) - (left > right)
            self.direction[axis] = direction or self.direction[axis]
        self.rotate(dt, *bridges[ROT])
        self.travel(dt, *bridges[SHUT])
        self.heat(dt)
        load = abs(self.amps[ROT]) + abs(self.amps[SHUT])
        self.vm = (f["psu_v"] - f["source_ohm"] * load) * self.psu * (not self.all_stop)
        flag = self.driver_flag()
        if flag != self.flag:
            self.flag = flag
            self.expander.edge(flag)
        for axis in (ROT, SHUT):
            over = self.hct and abs(self.amps[axis]) > f["trip_a"]
            self.over[axis] = self.over[axis] + 1 if over else 0
            if self.over[axis] > f["trip_ms"]:
                raise Violation(f"axis {axis} above {f['trip_a']} A for {self.over[axis]} ms")
        self.check_outputs(bridges)
        if self.wdt and self.us - self.wdt[1] > self.wdt[0]:
            self.restart("ESP32 WDT reset")

    def heat(self, dt):
        f = self.figures
        for axis in (ROT, SHUT):
            watts = self.amps[axis] ** 2 * f["bts_mohm"] / 1000
            rise = watts * f["tab_k_per_w"]
            self.tab[axis] = rise + (self.tab[axis] - rise) * exp(-dt * 1000 / f["tab_ms"])
            tj = f["ambient_c"] + self.tab[axis] + watts * f["junction_k_per_w"]
            if tj > f["tj_max_c"]:
                raise Violation(f"axis {axis} bridge at {tj:.1f} °C")

    def rotate(self, dt, en, right, left):
        f, faults = self.figures, self.faults
        board = self.selector[ROT] == "board"
        if not board:
            en, right, left = self.hand(ROT)
        volts = self.vm * (right - left)
        emf = f["rot_ke"] * self.speed[ROT]
        one = (volts - emf) / f["rot_ohm"] if en and not faults["open_rot"] else 0.0
        self.rot_split = (one, 0.0 if faults["open_motor"] else one)
        motor = sum(self.rot_split)
        self.amps[ROT] = motor * board
        self.speed[ROT] = self.mechanics(
            self.speed[ROT], motor, f["rot_friction_a"], f["rot_gain"] * dt, faults["jam"]
        )
        moved = self.speed[ROT] * dt
        self.az = (self.az + moved) % 360
        self.wheel += moved * (1 - faults["slip"])
        target = floor(self.wheel * f["ticks_per_turn"] / 360)
        while self.q != target:
            self.q += 1 if target > self.q else -1
            self.sense()
        self.sense()

    def travel(self, dt, en, right, left):
        f = self.figures
        board = self.selector[SHUT] == "board"
        if not board:
            en, right, left = self.hand(SHUT)
        volts = self.vm * (right - left)
        stop = self.shutter >= 1 and volts > 0 or self.shutter <= 0 and volts < 0
        broken = self.faults["open_shut"] or self.faults["plates"]
        blocked = stop or broken or not self.at_home()
        emf = f["shut_ke"] * self.speed[SHUT]
        motor = (volts - emf) / f["shut_ohm"] if en and not blocked else 0.0
        self.amps[SHUT] = motor * board
        self.speed[SHUT] = self.mechanics(
            self.speed[SHUT], motor, f["shut_friction_a"], f["shut_gain"] * dt, blocked
        )
        self.shutter = min(1.0, max(0.0, self.shutter + self.speed[SHUT] * dt))

    @staticmethod
    def mechanics(speed, amps, friction, gain, held):
        if held or not speed and abs(amps) <= friction:
            return 0.0
        drag = friction if speed > 0 or not speed and amps > 0 else -friction
        result = speed + gain * (amps - drag)
        return 0.0 if result * speed < 0 else result

    def dump(self, axis):
        f = self.figures
        windings = self.rot_split if axis == ROT else (self.amps[SHUT],)
        energy = 0.5 * f["winding_h"] * sum(amps * amps for amps in windings)
        local, j1 = (sqrt(f["psu_v"] ** 2 + 2 * energy / c) for c in (f["local_f"], f["total_f"]))
        self.regen.append((self.us // 1000, axis, round(local, 2), round(j1, 2)))
        if local > 12.5:
            self.note(f"EN dropped under load: VM {local:.2f} V, J1 {j1:.2f} V")
        if self.psu and j1 >= f["ovp_v"]:
            self.note(f"PSU OVP latched at {j1:.2f} V")
            self.power(False)

    def power(self, on):
        self.psu = on
        if not on:
            self.vm = 0.0
            self.expander.reset()
            self.wiz.reset()
            self.restart("supply lost")

    def soft_reset(self):
        if any(self.level(DRIVE_PINS[axis][2]) for axis in (ROT, SHUT)):
            raise Violation("machine.reset with a bridge enabled")
        if any(socket["regs"][2] & 0x10 for socket in self.wiz.sockets):
            raise Violation("machine.reset before the firmware saw SEND_OK")
        self.restart("machine.reset")

    def restart(self, reason):
        self.note(reason)
        self.esp_reset()
        raise Reset(reason)

    def collect(self):
        self.advance((self.figures["gc_ms"] + self.pause_ms) * 1000)
        self.pause_ms = 0


class Dome:
    """The plant, the firmware in it and the PC, advanced one firmware cycle at a time."""

    def __init__(self, config=None, **figures):
        self.plant = Plant(**figures)
        self.config = dict(SITE, **(config or {}))
        self.server = Server(self.plant)
        self.loop = self.seen = None
        self.boot_at = self.booted_at = self.local_at = 0
        self.frozen_until = 0
        self.gc = SimpleNamespace(collect=self.plant.collect)

    @property
    def site(self):
        return self.loop.control if self.loop else None

    def boot(self):
        plant = self.plant
        micropython = SimpleNamespace(kbd_intr=lambda _: None)
        with redirect_stdout(StringIO()) as console:
            self.loop = start(
                "site",
                plant.machine(),
                plant.clock,
                plant.open_flash,
                micropython,
                None,
                self.gc,
                lambda: SimpleNamespace(config=self.config),
            )
        self.booted_at = plant.us // 1000
        plant.note("firmware started: " + console.getvalue().strip())

    def cycle(self):
        plant = self.plant
        try:
            if self.loop is None:
                plant.advance(5000)
                if plant.psu and plant.us >= self.boot_at:
                    self.boot()
            elif plant.us < self.frozen_until:
                plant.advance(5000)
            else:
                self.loop.cycle()
                self.observe()
        except Reset:
            self.down()
        self.server.step(plant.us // 1000)

    def down(self):
        self.loop, self.frozen_until = None, 0
        self.boot_at = self.plant.us + self.plant.figures["boot_ms"] * 1000

    def reset(self):
        try:
            self.plant.restart("ESP32 reset")
        except Reset:
            self.down()

    def brownout(self, ms):
        try:
            self.plant.power(False)
        except Reset:
            self.down()
        self.run(ms)
        self.plant.psu = True
        self.plant.note("supply back")

    def observe(self):
        site = self.site
        self.check_link(site)
        seen = (site.fault, site.glitch, site.goal, site.drive.axis, site.shutter, site.by_hand)
        if seen != self.seen:
            self.seen = seen
            fault, glitch, goal, axis, shutter, by_hand = seen
            moving = {None: "idle", ROT: "rotating", SHUT: "shutter moving"}[axis]
            self.plant.note(
                f"goal={goal} {moving} shutter={shutter} az={self.azimuth()}"
                + (" turned by hand" if by_hand else "")
                + (f" fault={fault}" if fault else "")
                + (f" glitch={glitch}" if glitch else "")
            )

    def check_link(self, site):
        plant, cfg = self.plant, site.cfg
        now = plant.us // 1000
        if "b5" in plant.held or plant.all_stop or "manual" in plant.selector:
            self.local_at = now
        if site.fault or plant.shutter <= 0:
            return
        limit = cfg["lease_ms"] + cfg["seek_timeout_ms"] + 10000
        silent = now - max(self.server.heard, self.booted_at, self.local_at)
        if self.server.heard > self.booted_at and silent > limit:
            raise Violation(f"shutter open {silent} ms after the link went silent")
        if site.left_open and silent > cfg["boot_close_ms"] + cfg["boot_warn_ms"] + limit:
            raise Violation(f"shutter open {silent} ms after a reboot without the server")

    def azimuth(self):
        angle = self.site.az.angle() if self.site else None
        return "?" if angle is None else f"{angle:.1f}"

    def run(self, ms):
        end = self.plant.us + ms * 1000
        while self.plant.us < end:
            self.cycle()

    def until(self, test, ms):
        end = self.plant.us + ms * 1000
        while not test():
            if self.plant.us >= end:
                raise AssertionError("timed out\n" + self.timeline(12))
            self.cycle()

    def start(self):
        """Boot until the watchdog check passed, ROT reads connected and both NTC were read."""

        def ready():
            site = self.site
            return (
                site is not None
                and site.guard.phase is None
                and site.rot_ready
                and all(site.sampled)
                and not any(site.drive.hot)
            )

        self.until(ready, 10000)

    def switch(self, axis, position):
        """Selectors move with ALL STOP open and the dome still, as the contract asks."""
        plant = self.plant
        plant.all_stop = True
        self.until(lambda: not any(plant.speed), 20000)
        plant.selector[axis] = position
        plant.all_stop = False

    def command(self, command, ms=3000):
        count = len(self.server.replies)
        self.server.queue.append(command)

        def answers():
            return [reply for sent, reply in self.server.replies[count:] if sent == command]

        self.until(answers, ms)
        return answers()[0]

    def freeze(self, ms):
        self.frozen_until = self.plant.us + ms * 1000

    def timeline(self, last=None):
        lines = [f"{ms / 1000:9.3f} s  {text}" for ms, text in self.plant.trace]
        return "\n".join(lines[-last:] if last else lines)


def night(dome):
    """Open at HOME, visit three azimuths, track in small steps, return HOME and close."""
    dome.start()
    dome.run(1500)
    assert dome.command("OPEN") == "ok"
    dome.until(lambda: dome.site.shutter == "open" and not dome.site.goal, 30000)
    for target in (60, 150, 300):
        assert dome.command(f"AZ {target}") == "ok"
        dome.until(lambda: not dome.site.goal and not dome.site.drive.axis, 90000)
    for step in range(3):
        assert dome.command(f"AZ {303 + 3 * step}") == "ok"
        dome.until(lambda: not dome.site.goal, 20000)
        dome.run(2000)
    assert dome.command("HOME") == "ok"
    dome.until(lambda: dome.site.docked and not dome.site.goal, 120000)
    assert dome.command("CLOSE") == "ok"
    dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 30000)


if __name__ == "__main__":
    dome = Dome()
    night(dome)
    print(dome.timeline())
