"""RP2040 ADC0. Capture two PWM periods with hardware pacing, including during POST."""

import sys
import time
from array import array

from machine import mem32
from rp2 import DMA

# RP2040 datasheet §4.9 and §2.5.3.1. Only this sampler owns ADC/FIFO while active.
CS = 0x4004C000
FCS = CS + 8
FIFO = CS + 12
DIV = CS + 16
READY = 1 << 8
START_MANY = 1 << 3
EN = 1
EMPTY = 1 << 8
FIFO_ERRORS = (1 << 10) | (1 << 11)
# Request one DMA transfer per conversion, keep all 12 bits and the error flag.
STREAM = (1 << 24) | (1 << 3) | (1 << 2) | 1
DREQ_ADC = 36
PWM_HZ = 20000
PERIOD = 500000 // PWM_HZ  # 96 ADC clocks at 48 MHz


class AzimuthCurrent:
    def __init__(self):
        if "RP2040" not in getattr(sys.implementation, "_machine", ""):
            raise ValueError("RP2040 ADC required")
        self.data = array("H", [0] * (2 * PERIOD))
        self.first = memoryview(self.data)[:PERIOD]
        self.second = memoryview(self.data)[PERIOD:]
        self.stop_word = array("I", [EN])
        self.transfer = DMA()
        self.halt = DMA()
        self.ctrl = self.transfer.pack_ctrl(
            size=1, inc_read=False, treq_sel=DREQ_ADC, chain_to=self.halt.channel
        )
        # The chained word stops continuous sampling before Python resumes.
        # Otherwise the four-entry FIFO can overflow after a valid transfer.
        self.halt.config(
            read=self.stop_word,
            write=CS,
            count=1,
            ctrl=self.halt.pack_ctrl(inc_read=False, inc_write=False),
        )
        mem32[DIV] = 0

    def read(self):
        if not mem32[CS] & READY or not mem32[FCS] & EMPTY:
            raise OSError("ADC busy")
        mem32[FCS] = STREAM | FIFO_ERRORS
        self.transfer.config(
            read=FIFO, write=self.data, count=len(self.data), ctrl=self.ctrl, trigger=True
        )
        start = time.ticks_us()
        mem32[CS] = EN | START_MANY  # AINSEL=0 (GP26)
        try:
            while self.transfer.active() or mem32[CS] & START_MANY or not mem32[CS] & READY:
                if time.ticks_diff(time.ticks_us(), start) > 5000:
                    raise OSError("ADC timeout")
        finally:
            mem32[CS] = EN
            flags = mem32[FCS]
        if self.transfer.count or self.halt.count or flags & FIFO_ERRORS:
            raise OSError("ADC transfer")
        # A final conversion can be in progress when START_MANY is cleared.
        # Keep DREQ enabled until the FIFO is empty.
        for _ in range(4):
            if mem32[FCS] & EMPTY:
                break
            _ = mem32[FIFO]
        mem32[FCS] = 0
        first = max(self.first)
        second = max(self.second)
        peak = max(first, second)
        if peak > 4095:
            raise OSError("ADC conversion")
        return peak * 3300 // 4095, min(first, second) * 3300 // 4095
