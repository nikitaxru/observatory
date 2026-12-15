"""MicroPython entry point. One loop owns the watchdog and the two bridges."""

import os
import sys
import time

from firmware.f1.board import SPI_PINS, UART_PINS, WIZ_RESET_PIN, Board
from firmware.f1.service import Service
from firmware.f1.settings import calibration
from firmware.f1.site import Site
from firmware.f1.transport import AudioStar, Framed, Usb, usb_step
from firmware.f1.w5500 import Channel, Chip

DOME_PORT = 4001


def ethernet(machine, clock, cfg):
    cs, sck, mosi, miso = SPI_PINS
    pin = machine.Pin
    spi = machine.SPI(1, baudrate=8_000_000, sck=pin(sck), mosi=pin(mosi), miso=pin(miso))
    uid = machine.unique_id()
    mac = bytes(((uid[-6] | 2) & 254,)) + uid[-5:]
    reset = pin(WIZ_RESET_PIN, pin.OPEN_DRAIN, value=1)
    chip = Chip(spi, pin(cs, pin.OUT, value=1), reset, clock, cfg, mac)
    dome = Channel(chip, 0, DOME_PORT)
    meade = Channel(chip, 1, cfg["audiostar_port"])
    tx, rx = UART_PINS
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
    board_id = ("f100" + uid.hex())[-16:]
    print("F1 LAN id", board_id)
    return chip, dome, meade, AudioStar(uart, cfg["audiostar_baud"]), board_id


class Loop:
    """One cycle samples, decides and applies outputs before it advances WDI."""

    def __init__(self, board, default_mode, micropython, select, gc):
        self.board, self.gc = board, gc
        clock, cfg = board.clock, board.cfg
        self.bench = default_mode == "service"
        self.control = Service(cfg) if self.bench else Site(cfg, board.memory)
        board.attach()
        self.usb = self.protocol = self.network = None
        if not self.bench and cfg["ip"]:
            self.network = ethernet(board.machine, clock, cfg)
            self.protocol = Framed(clock, os.urandom, self.network[4])
            self.epoch = self.network[1].epoch
        else:
            self.usb = Usb(sys.stdin, sys.stdout.buffer, select, service=self.bench)
            if not self.bench:
                self.protocol = Framed(clock, os.urandom)
            else:
                print("F1 service, type help")
        if not self.bench:
            micropython.kbd_intr(-1)
        self.watchdog = None if self.bench else board.machine.WDT(timeout=1000)
        self.previous = clock.ticks_ms()
        self.now = 0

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
        if self.bench:
            control.pwm_sync = board.pwm_sync
        control.step(now, readings, raw, encoder, plate, inhibited, diagnostic)
        if self.bench:
            usb_step(self.usb, control, None, None, now)
            aux = control.relays
        else:
            if self.network:
                self.serve(now)
            else:
                usb_step(self.usb, None, control, self.protocol, now)
            aux = int(not control.fault) * 16 + int(control.buzzer(now)) * 32
        board.outputs(control.drive.outputs())
        board.probe(control.plates.phase)
        board.accessory(now, aux)
        board.wdi(control.wdi.step(now, control.clock_on, control.off_level))
        if self.watchdog:
            self.watchdog.feed()
        # Collect with outputs applied and WDI advanced, never inside the next decision.
        self.gc.collect()
        clock.sleep_ms(max(1, 5 - clock.ticks_diff(clock.ticks_ms(), current)))

    def serve(self, now):
        chip, dome, meade, audio, _ = self.network
        control, protocol = self.control, self.protocol
        try:
            link = chip.linked(now)
            dome.poll(link)
            meade.poll(link)
            if self.epoch != dome.epoch:
                control.link_lost()
                protocol.reset()
                self.epoch = dome.epoch
            if dome.connected:
                protocol.poll(dome, control, now)
            audio.poll(meade, now)
        except OSError:
            control.link_lost()
            protocol.reset()


def run(default_mode):
    import gc
    import select

    import esp32
    import machine
    import micropython

    try:
        from f1cfg import config
    except ImportError:
        config = {}
    board = Board(machine, time, calibration(config), esp32.NVS("f1"))
    try:
        loop = Loop(board, default_mode, micropython, select, gc)
        while True:
            loop.cycle()
    finally:
        board.safe()
        micropython.kbd_intr(3)
