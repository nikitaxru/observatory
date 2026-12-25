"""MicroPython entry point. One loop owns the watchdog and the two bridges."""

import os
import sys
import time

from firmware.f1.board import SPI_PINS, UART_PINS, WIZ_RESET_PIN, Board
from firmware.f1.service import Service
from firmware.f1.settings import DOME_PORT, configured
from firmware.f1.site import Site
from firmware.f1.transport import AudioStar, Framed, Usb, usb_step
from firmware.f1.w5500 import Channel, Chip


def ethernet(machine, cfg, now):
    cs, sck, mosi, miso = SPI_PINS
    pin = machine.Pin
    spi = machine.SPI(1, baudrate=8_000_000, sck=pin(sck), mosi=pin(mosi), miso=pin(miso))
    uid = machine.unique_id()
    mac = bytes(((uid[-6] | 2) & 254,)) + uid[-5:]
    reset = pin(WIZ_RESET_PIN, pin.OPEN_DRAIN, value=1)
    chip = Chip(spi, pin(cs, pin.OUT, value=1), reset, cfg, mac, now)
    dome = Channel(chip, 0, DOME_PORT)
    meade = Channel(chip, 1, cfg["audiostar_port"])
    board_id = ("f100" + uid.hex())[-16:]
    print("F1 LAN id", board_id)
    return chip, dome, meade, board_id


def audiostar(machine, cfg):
    tx, rx = UART_PINS
    pin = machine.Pin
    uart = machine.UART(
        1,
        baudrate=cfg["audiostar_baud"],
        tx=pin(tx),
        rx=pin(rx),
        timeout=0,
        timeout_char=0,
        txbuf=256,
        rxbuf=512,
    )
    return AudioStar(uart, cfg["audiostar_baud"])


class Loop:
    """One cycle samples, decides and applies outputs before it moves WDI or serves the network."""

    def __init__(self, board, default_mode, micropython, select, gc, watchdog, problem=""):
        self.board, self.gc, self.watchdog = board, gc, watchdog
        clock, cfg = board.clock, board.cfg
        self.bench = default_mode == "service"
        self.control = Service(cfg) if self.bench else Site(cfg, board.memory, problem)
        board.attach()
        self.usb = self.protocol = self.network = self.audio = None
        self.retry = self.epoch = 0
        self.lan = not self.bench and bool(cfg["ip"])
        if self.lan:
            self.connect(0)
        else:
            self.usb = Usb(sys.stdin.buffer, sys.stdout.buffer, select, service=self.bench)
            if not self.bench:
                self.protocol = Framed(clock, os.urandom)
            else:
                print("F1 service, type help")
        if not self.bench:
            micropython.kbd_intr(-1)
        self.previous = clock.ticks_ms()
        self.now = 0

    def connect(self, now):
        # A failed SPI or UART start leaves the local loop running and is tried again each second.
        board, self.retry = self.board, now + 1000
        try:
            if self.network is None:
                self.network = ethernet(board.machine, board.cfg, now)
                self.protocol = Framed(board.clock, os.urandom, self.network[3])
                self.epoch = self.network[1].epoch
            self.audio = audiostar(board.machine, board.cfg)
        except OSError:
            pass

    def cycle(self):
        board, control, clock = self.board, self.control, self.board.clock
        current = clock.ticks_ms()
        self.now += clock.ticks_diff(current, self.previous)
        self.previous = current
        now = self.now
        readings = board.sample(control.drive.axis)
        raw = board.inputs(now)
        encoder = board.encoder_state()
        plate = board.adc[3].read_uv() // 1000
        diagnostic = board.diagnostic()
        # GPIO6 after the WD sample: a WD already seen low must already show there.
        inhibited = board.inhibit()
        restarting = not self.bench and control.restart
        if restarting:
            # Bridges and WDI stay off until the reply has left. The ESP32 watchdog is not fed,
            # so the board restarts within a second even if the reply never leaves.
            board.safe()
        else:
            self.apply(now, readings, raw, encoder, plate, inhibited, diagnostic)
        self.exchange(now)
        if restarting and self.replied():
            board.machine.reset()
        # The one long step: a flash write blocks for tens of ms and waits for the bridges off.
        started = clock.ticks_ms()
        if control.drive.axis is None:
            board.memory.flush()
        if not self.bench:
            control.blocked_ms = clock.ticks_diff(clock.ticks_ms(), started)
        if self.lan and (self.network is None or self.audio is None) and now >= self.retry:
            self.connect(now)
        self.gc.collect()
        clock.sleep_ms(max(1, 5 - clock.ticks_diff(clock.ticks_ms(), current)))

    def apply(self, now, readings, raw, encoder, plate, inhibited, diagnostic):
        board, control = self.board, self.control
        if self.bench:
            control.pwm_sync = board.pwm_sync
            aux = control.relays
        else:
            aux = int(not control.fault) * 16 + int(control.buzzer(now)) * 32
        if not board.accessory(now, aux):
            # A NACK on the write loses the expander as a failed read does: the decisions and the
            # commands served in this cycle already see the inputs gone.
            raw = None
        control.step(now, readings, raw, encoder, plate, inhibited, diagnostic)
        board.outputs(control.drive.outputs())
        board.probe(control.plates.phase)
        board.wdi(control.wdi.step(now, control.clock_on, control.off_level))
        if self.watchdog:
            self.watchdog.feed()

    def exchange(self, now):
        control = self.control
        # The network and the UART come after the outputs: a slow transfer never holds back a cut.
        if self.bench:
            usb_step(self.usb, control, None, None, now)
        elif self.lan:
            self.serve(now)
        else:
            usb_step(self.usb, None, control, self.protocol, now)
        # A cut by command, Ctrl+C or a lost host reaches EN before the reply and the GC.
        self.board.outputs(control.drive.outputs())
        if self.usb is not None:
            self.usb.tx.pump()

    def replied(self):
        if self.lan:
            return self.protocol.pending is None and not self.network[1].waiting
        return self.usb.tx.data is None

    def serve(self, now):
        if self.network is None:
            return
        chip, dome, meade, _ = self.network
        control, protocol, audio = self.control, self.protocol, self.audio
        try:
            link = chip.linked(now)
            dome.poll(link)
            if self.epoch != dome.epoch:
                control.link_lost()
                protocol.reset()
                self.epoch = dome.epoch
            if dome.connected:
                protocol.poll(dome, control, now)
        except OSError:
            control.link_lost()
            protocol.reset()
            return
        if audio is None:
            return
        try:
            meade.poll(link)
            audio.poll(meade, now)
        except OSError:
            # The telescope socket and UART come after the dome and never hold port 4001 back.
            # The bridge drops its bytes and starts over.
            audio.epoch = None


def start(default_mode, machine, clock, open_nvs, micropython, select, gc, load):
    """The ESP32 watchdog and low EN come before flash, SPI or the settings can fail."""
    watchdog = None if default_mode == "service" else machine.WDT(timeout=1000)
    cfg, problem = configured(load)
    if problem:
        print("F1 /f1cfg.py rejected, defaults in use:", problem)
    board = Board(machine, clock, cfg, open_nvs)
    return Loop(board, default_mode, micropython, select, gc, watchdog, problem)


def run(default_mode):
    import gc
    import select

    import esp32
    import machine
    import micropython

    def load():
        try:
            os.stat("/f1cfg.py")
        except OSError:
            return None
        import f1cfg

        return f1cfg

    loop = start(
        default_mode, machine, time, lambda: esp32.NVS("f1"), micropython, select, gc, load
    )
    try:
        while True:
            loop.cycle()
    finally:
        loop.board.safe()
        micropython.kbd_intr(3)
