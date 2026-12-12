"""Drive the unmodified MicroPython main loop, including hardware IRQs and ADC."""

import runpy
import sys
from types import SimpleNamespace
from unittest.mock import patch

from firmware import control, encoder, restart, sensors, wire
from sim.recovery import SEARCH, RestartPlant


class EndOfBench(Exception):
    """Stop the firmware loop at the end of virtual time."""


def steady_current(adc, pin):
    """Constant signal on the simplified plant. RP2040js runs the actual DMA."""

    def read():
        mv = adc(pin(26)).read_u16() * 3300 // 65535
        return mv, mv

    return SimpleNamespace(PWM_HZ=20000, AzimuthCurrent=lambda: SimpleNamespace(read=read))


def replay(read_mv, position=1, trip=False, offset=0, fixture=False):
    # A real previous session supplies the one-shot data, no fabricated token.
    prior = RestartPlant()
    prior.advance(2000)
    prior.action("AZ 8")
    ram = prior.memory
    ram[restart.REASON] = 1
    assert ram[restart.MARK]
    pins = {i: 0 for i in range(30)}
    pins.update({5: 1, 6: 1, 7: 1, 8: 1, 9: 1, 11: 1, 13: int(not fixture)})
    irq = {}
    ms, drive, speed, angle = 0, 0, 0, prior.az
    origin = round(angle * 4)
    start = None
    mark = None
    ran = False
    braked_at = None
    stopped = 0
    first_k1 = None

    class Pin:
        IN, OUT, IRQ_FALLING, IRQ_RISING, PULL_UP = 0, 1, 2, 1, 3

        def __init__(self, n, *_, value=None):
            self.n = n
            if value is not None:
                pins[n] = value

        def __call__(self, value=None):
            if value is not None:
                pins[self.n] = value
            return pins[self.n]

        def irq(self, func, **kwargs):
            irq[self.n] = func

    class ADC:
        def __init__(self, pin):
            self.n = pin.n

        def read_u16(self):
            if self.n == 28:
                mv = 926 if start is None or pins[18] else read_mv(ms - start + offset)
            elif self.n == 27:
                mv = 0 if not (drive and pins[18]) else 110 if position else 50
            else:
                mv = 99 if drive and not pins[18] else 0
            return round(mv * 65535 / 3300)

    class PWM:
        def __init__(self, *_args, **_kwargs):
            pass

        def duty_u16(self, d):
            nonlocal drive
            drive = d

    def advance(dt):
        nonlocal speed, angle, ms, position, start, ran, braked_at, first_k1, mark, stopped
        assert dt == 10
        if fixture:
            assert not (drive or pins[18] or pins[19])
        assert not drive or pins[19]
        if drive or pins[18]:
            assert ram[restart.MARK] == 0
        if pins[18]:
            assert pins[2] and abs(speed) < 0.001 and not pins[17]
            if first_k1 is None:
                first_k1 = ms
                assert stopped >= SEARCH["brake_ms"]
            if drive:
                assert pins[10]
                ran = True
                position = max(0.0, position - 0.0025)
        demand = 0
        if drive and not pins[18]:
            assert not pins[10] and not pins[17]
            assert drive <= SEARCH["seek_pwm"] * 65535 // 100
            demand = drive / 65535 * 16
            stopped = 0
        else:
            stopped += dt
        speed += 0.22 * (demand - speed)
        angle -= speed * dt / 1000
        ms += dt
        if angle <= 3 and start is None:
            start = ms
        if start is not None and not demand and braked_at is None:
            braked_at = ms
        if trip and ms == 940:
            # A brief break, restored before the next polling cycle.
            irq[11](None)
        ab = (0, 1, 3, 2)[(round(angle * 4) - origin) % 4]
        for pin, bit in ((0, ab >> 1), (1, ab & 1)):
            if pins[pin] != bit:
                pins[pin] = bit
                irq[pin](None)
        pins[2] = int(abs(angle) <= 1.2)
        pins[3] = int(pins[2] and position >= 1)
        pins[4] = int(pins[2] and position <= 0)
        pins[10] = pins[18]
        if ms >= 10000:
            mark = ram[restart.MARK]
            raise EndOfBench()

    modules = dict(
        machine=SimpleNamespace(
            disable_irq=lambda: 1,
            enable_irq=lambda _: None,
            Pin=Pin,
            ADC=ADC,
            PWM=PWM,
            mem32=ram,
            WDT_RESET=3,
            reset_cause=lambda: 3,
            WDT=lambda **_: SimpleNamespace(feed=lambda: None),
        ),
        micropython=SimpleNamespace(
            alloc_emergency_exception_buf=lambda _: None, kbd_intr=lambda _: None
        ),
        control=control,
        current=steady_current(ADC, Pin),
        sensors=sensors,
        encoder=encoder,
        restart=restart,
        wire=wire,
        sitecfg=SimpleNamespace(config=dict(SEARCH, bench_verified=True)),
        select=SimpleNamespace(
            poll=lambda: SimpleNamespace(register=lambda *_: None, poll=lambda _: False),
            POLLIN=1,
            POLLOUT=4,
        ),
        time=SimpleNamespace(ticks_ms=lambda: ms, ticks_diff=lambda a, b: a - b, sleep_ms=advance),
    )
    machine = SimpleNamespace(
        **dict(vars(sys.implementation), _machine="Raspberry Pi Pico with RP2040")
    )
    with patch.dict(sys.modules, modules), patch.object(sys, "implementation", machine):
        try:
            runpy.run_path("firmware/main.py")
        except EndOfBench:
            pass
    assert not pins[18] and not pins[19] and not drive
    return dict(
        position=position,
        angle=round(angle, 3),
        started=ran,
        relay_ms=first_k1,
        first_stop_ms=braked_at,
        rearmed=bool(mark),
    )
