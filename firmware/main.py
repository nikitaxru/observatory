"""Raspberry Pi Pico, MicroPython RP2. See docs/commissioning.md before connecting any actuator."""

import json
import select
import sys
import time

import micropython
from control import Core
from current import PWM_HZ, AzimuthCurrent
from encoder import connect
from machine import ADC, PWM, WDT, Pin, disable_irq, enable_irq
from wire import ABORT, LanReceiver, Receiver, Reply, frame

arm = Pin(19, Pin.OUT, value=0)
select_k = Pin(18, Pin.OUT, value=0)
direction = Pin(17, Pin.OUT, value=0)
pwm = PWM(Pin(16), freq=PWM_HZ, duty_u16=0)

ticket = None


def run():
    global ticket
    from sitecfg import config

    if config.get("bench_verified") is not True:
        raise ValueError("uncommissioned")
    hint, watchdog = None, False
    key = None
    if config.get("recovery_verified") is True:
        import machine
        from restart import Ticket

        if "RP2040" not in getattr(sys.implementation, "_machine", ""):
            raise ValueError("RP2040 watchdog registers required")
        ticket = Ticket(machine.mem32)
        watchdog = machine.reset_cause() == machine.WDT_RESET
        hint = ticket.take(config["ticks"], watchdog)
        key = Pin(11, Pin.IN)
    c = Core(config, hint, watchdog)
    mark = Pin(12, Pin.IN, None) if c.marks else None
    test = Pin(13, Pin.IN, Pin.PULL_UP)
    # Q1 sinks this node only with external power. USB alone still runs Pico.
    j1_lost = Pin(15, Pin.IN, Pin.PULL_UP)
    read_encoder = connect()
    interlock_lost = False
    invalidate = ticket.clear if ticket is not None else None

    def inhibit(_):
        nonlocal interlock_lost
        arm(0)
        interlock_lost = True
        if invalidate is not None:
            invalidate()

    supply_trip = False

    def lose_supply(pin):
        nonlocal supply_trip
        inhibit(pin)
        supply_trip = True

    j1_lost.irq(lose_supply, trigger=Pin.IRQ_RISING, hard=True)
    if j1_lost():
        lose_supply(j1_lost)

    names = ("index", "opened", "closed", "dry", "mains", "safe", "az_ok", "sh_ok", "proof")
    pins = [Pin(i, Pin.IN) for i in range(2, 11)]
    # Local servicing requires the TEST strap and an open safety circuit at
    # power-up. Latch the fault even if both return high before the first poll.
    fixture = not test()
    service = fixture and not pins[5]()
    if fixture:
        c.fail("fixture_present")
    if not service:
        # A stray USB interrupt character must not escape into the REPL and
        # clear the one-shot recovery ticket while the shutter is open.
        micropython.kbd_intr(-1)
    # Catch short SAFE and driver fault pulses even without watchdog recovery.
    for pin in (pins[5], pins[6], pins[7], key):
        if pin is not None:
            pin.irq(inhibit, trigger=Pin.IRQ_FALLING, hard=True)
    # INDEX changes normally during azimuth travel. AUX should only switch
    # while disarmed. Keep an edge even if the level recovers between polls.
    armed = selector_edge = index_gap = False

    def selector_changed(pin):
        nonlocal selector_edge
        selector_edge = True
        if armed:
            inhibit(pin)

    def index_lost(pin):
        nonlocal index_gap
        index_gap = True
        if c.relay:
            inhibit(pin)

    pins[8].irq(selector_changed, trigger=Pin.IRQ_RISING | Pin.IRQ_FALLING, hard=True)
    pins[0].irq(index_lost, trigger=Pin.IRQ_FALLING, hard=True)
    # Unlike SAFE, losing DRY or MAINS must still allow a powered closure.
    weather_edge = False

    def request_closure(_):
        nonlocal weather_edge
        weather_edge = True

    for pin in (pins[3], pins[4]):
        pin.irq(request_closure, trigger=Pin.IRQ_FALLING, hard=True)
    ADC(Pin(26))  # Select analogue function before the first GP26 burst.
    sh, probe = ADC(Pin(27)), ADC(Pin(28))
    az = AzimuthCurrent()
    adc_failed = False
    # Select once at boot. A service fixture always owns USB. Never merge streams.
    lan = not fixture and config.get("lan") is True and not Pin(22, Pin.IN, Pin.PULL_UP)()
    if lan:
        import os

        from machine import UART, unique_id

        board_id = unique_id().hex()
        source = output = UART(
            1, 230400, tx=Pin(20), rx=Pin(21), timeout=0, timeout_char=0, rxbuf=256, txbuf=2048
        )
        rx = LanReceiver(time, os.urandom)
    else:
        source, output = sys.stdin, sys.stdout.buffer
        rx = Receiver()
    poll = select.poll()
    poll.register(source, select.POLLIN)
    tx = Reply(output, select)
    partial = ""
    now = time.ticks_ms()
    wdt = None if service else WDT(timeout=1000)
    while True:
        weather, cmd = None, ""
        if lan:
            rx.expired()  # Latch expiry even across a MicroPython tick counter wrap.
        for _ in range(72):
            if tx.data is not None or not poll.poll(0):
                break
            ch = source.read(1)
            if not ch:
                break
            if lan:
                ch = chr(ch[0])
            if ch == "\x03":
                # Revoke the permit locally and discard the entire line.
                # SAFE and driver faults still take precedence over closure.
                weather_edge = True
                partial = None
                break
            if ch == "\n":
                if partial:
                    try:
                        cmd, weather = rx.read(partial.encode())
                    except (ValueError, UnicodeError):
                        pass
                partial = ""
                break
            if partial is not None:
                partial = partial + ch if len(partial) < 72 else None
        sample = {n: p() for n, p in zip(names, pins)}
        sample["j1_ok"] = not j1_lost()
        if not sample["j1_ok"]:
            lose_supply(j1_lost)
        if key is not None:
            sample["key"] = key()
        if mark is not None:
            sample["mark"] = not mark()
        sample["ticks"], sample["bad_encoder"], _, edges_a, edges_b = read_encoder()
        sample["edges"] = (edges_a + edges_b) & 0xFFFFFF
        if not adc_failed:
            try:
                sample["az_mv"], sample["az_repeat_mv"] = az.read()
                shutter = [sh.read_u16() for _ in range(8)]
                sample["sh_mv"] = max(shutter) * 3300 // 65535
                sample["sh_floor_mv"] = min(shutter) * 3300 // 65535
                sample["probe_mv"] = sum(probe.read_u16() for _ in range(8)) * 3300 // 524280
            except OSError:
                arm(0)
                c.fail("current_adc")
                # Never reuse a stalled ADC. Retain the DMA buffers until reset.
                adc_failed = True
        previous = disable_irq()
        changed = selector_edge
        lost_index = index_gap
        selector_edge = index_gap = False
        edge_pending = weather_edge
        weather_edge = False
        enable_irq(previous)
        if changed:
            sample["selector_edge"] = True
        if lost_index:
            sample["index_gap"] = True
        if edge_pending:
            sample["weather_edge"] = True
        t = time.ticks_ms()
        tx_lost = tx.started is not None and time.ticks_diff(t, tx.started) >= 200
        if tx_lost:
            # Terminate the incomplete line when the reader returns. Discard
            # permits queued under the old session and require a new handshake.
            tx.queue(ABORT, None)
            rx = LanReceiver(time, os.urandom) if lan else Receiver()
        # The production image must not arm in an installed test fixture.
        # Check the service strap during POST only. It is not an E-stop.
        if c.self_test == "pending" and not test():
            c.fail("fixture_present")
        if interlock_lost and not c.error:
            c.fail("j1_power" if supply_trip else "interlock_edge")
        was_selected = c.relay
        c.step(time.ticks_diff(t, now), sample, cmd, False if tx_lost else weather)
        now = t
        if not c.duty:
            arm(0)
            armed = False
            pwm.duty_u16(0)
        if ticket is not None:
            ticket.save(c)
        direction(int(c.direction > 0))
        if c.duty:
            pwm.duty_u16(c.duty * 65535 // 100)
        # Never overwrite an already handled trip with a stale drive request.
        previous = disable_irq()
        try:
            # Before the first SELECT write PROOF must still be low. Its
            # commanded rising edge is expected only on a later cycle.
            if c.relay and (index_gap or not pins[0]()):
                inhibit(None)
            elif c.relay and not was_selected and (selector_edge or pins[8]()):
                inhibit(None)
            elif c.duty and (selector_edge or pins[8]() != c.relay):
                inhibit(None)
            if not interlock_lost:
                select_k(int(c.relay))
                if c.duty:
                    armed = True
                    arm(1)
        finally:
            enable_irq(previous)
        if interlock_lost:
            arm(0)
            armed = False
            pwm.duty_u16(0)
            select_k(0)
            if not c.error:
                c.fail("j1_power" if supply_trip else "interlock_edge")
            if invalidate is not None:
                invalidate()
        if weather is not None:
            packet = c.snapshot()
            packet.update(seq=rx.last, session=rx.session, inputs=sample)
            if lan:
                packet.update(pico_id=board_id, token=rx.challenge())
            tx.queue(frame(json.dumps(packet)), t)
        tx.pump()
        if wdt is not None:
            wdt.feed()
        # Account for time spent transmitting instead of adding it to the delay.
        time.sleep_ms(max(1, 10 - time.ticks_diff(time.ticks_ms(), t)))


try:
    run()
finally:
    arm(0)
    pwm.duty_u16(0)
    select_k(0)
    if ticket is not None:
        ticket.clear()
    micropython.kbd_intr(3)
