"""Service image for U1 only. Requires the physical jig strap and detached loads."""

import time

if __name__ == "__main__":
    from service import DUT, mask, millivolts
else:
    from .service import DUT, mask, millivolts


class Device:
    role = DUT

    def __init__(self, machine, clock=time):
        self.clock = clock
        self.machine = machine
        pin = machine.Pin
        self.arm = pin(19, pin.OUT, value=0)
        self.pwm = pin(16, pin.OUT, value=0)
        self.select = pin(18, pin.OUT, value=0)
        self.direction = pin(17, pin.OUT, value=0)
        self.strobe = pin(14, pin.OUT, value=0)
        self.strap = pin(13, pin.IN, pin.PULL_UP)
        self.j1_lost = pin(15, pin.IN, pin.PULL_UP)
        self.tripped = bool(self.strap())
        self.strap.irq(self.trip, trigger=pin.IRQ_RISING, hard=True)
        self.power_fault = False
        self.j1_lost.irq(self.release_on_loss, trigger=pin.IRQ_RISING, hard=True)
        self.inputs = [pin(i, pin.IN, None) for i in range(12)]
        self.adcs = [machine.ADC(pin(i)) for i in (26, 27, 28)]

    def trip(self, _):
        self.tripped = True
        self.release()

    def release_on_loss(self, _):
        self.power_fault = True
        self.release()

    def release(self):
        self.arm(0)
        self.pwm(0)
        self.select(0)
        self.direction(0)
        self.strobe(0)

    def probe_step(self):
        # Measure the interval between crossings. This cancels the fixture's
        # IRQ latency. Keep the sampling loop free of allocations on RP2040.
        adc = self.adcs[2]
        read = adc.read_u16
        ticks, diff = self.clock.ticks_us, self.clock.ticks_diff
        before = millivolts((adc,))[0]
        low = high = gap = last = 0
        start = ticks()
        self.strobe(1)
        while last < 4000:
            raw = read()
            elapsed = diff(ticks(), start)
            if elapsed - last > gap:
                gap = elapsed - last
            last = elapsed
            if not low and raw >= 5958:  # 300 mV on the nominal 3.3 V scale
                low = elapsed
            if raw >= 12909:  # 650 mV
                high = elapsed
                break
        self.clock.sleep_ms(12)
        return [before, low, high, gap, millivolts((adc,))[0]]

    def execute(self, command, args):
        if self.tripped or self.strap():
            raise ValueError("fixture absent")
        if command == "power":
            lost = self.j1_lost()
            if lost:
                # A new sequence can only start from a verified off state.
                self.power_fault = False
            return [lost]
        step = command == "probe_step" and args is None
        if step:
            args = 0
        elif command != "pulse" or type(args) is not int or not 0 <= args < 16:
            raise ValueError("pulse")
        try:
            irq = self.machine.disable_irq()
            try:
                if self.tripped or self.strap():
                    raise ValueError("strap")
                if self.power_fault or self.j1_lost():
                    raise ValueError("J1 power lost")
                self.direction((args >> 1) & 1)
                self.select((args >> 2) & 1)
                self.pwm(args & 1)
                self.arm(args >> 3)
            finally:
                self.machine.enable_irq(irq)
            self.clock.sleep_ms(3)
            if step:
                sample = self.probe_step()
            else:
                self.strobe(1)
                sample = [mask(self.inputs)] + millivolts(self.adcs)
                self.clock.sleep_ms(12)
            self.strobe(0)
        finally:
            self.release()
        if self.tripped or self.strap():
            raise ValueError("strap removed")
        if self.power_fault or self.j1_lost():
            raise ValueError("J1 power interrupted")
        return sample


if __name__ == "__main__":
    import machine
    import micropython
    from service import serve

    micropython.alloc_emergency_exception_buf(128)
    serve(Device(machine), machine)
