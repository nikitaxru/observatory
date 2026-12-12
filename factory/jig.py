"""Reference Pico. Stimulate input headers and capture actual logic on J5, J6, J7."""

import time

if __name__ == "__main__":
    from service import JIG, RELEASE_PROBE, mask, millivolts
else:
    from .service import JIG, RELEASE_PROBE, mask, millivolts


class Fixture:
    role = JIG

    def __init__(self, machine, clock=time):
        self.clock = clock
        pin = self.pin = machine.Pin
        # External normally-open bench supply switch, with a physical pulldown.
        self.supply = pin(13, pin.OUT, value=0)
        self.drivers = [pin(i, pin.IN, None) for i in range(12)]
        self.cs = [pin(i, pin.IN, None) for i in (19, 20)]
        self.probe = [pin(i, pin.IN, None) for i in (21, 22)]
        self.outputs = [pin(i, pin.IN, pin.PULL_DOWN) for i in (12, 15, 16, 17, 18)]
        self.rails = [machine.ADC(pin(i)) for i in (26, 27, 28)]
        self.strobe = pin(14, pin.IN, pin.PULL_DOWN)
        self.captured = self.start = self.duration = 0
        self.edges = 0
        self.live = False
        self.step = False
        self.strobe.irq(self.capture, trigger=pin.IRQ_RISING | pin.IRQ_FALLING, hard=True)

    def capture(self, pin):
        # Hard IRQ, no allocation. Both edges must belong to this vector.
        if self.edges == 0 and pin():
            if self.step:
                self.probe[0](1)  # OPEN_DRAIN releases the 220 ohm leg.
            p = self.outputs
            self.captured = p[0]() | p[1]() << 1 | p[2]() << 2 | p[3]() << 3 | p[4]() << 4
            self.start = self.clock.ticks_us()
            self.edges = 1
        elif self.edges == 1 and not pin():
            self.duration = self.clock.ticks_diff(self.clock.ticks_us(), self.start)
            self.edges = 2
        else:
            self.edges = -1

    def release(self):
        self.idle()
        self.supply(0)

    def idle(self):
        self.live = False
        self.step = False
        for pin in self.drivers + self.cs + self.probe:
            pin.init(self.pin.IN, None)

    def measure(self):
        return [v * 2 for v in millivolts(self.rails)] + [mask(self.outputs)]

    def execute(self, command, args):
        if command == "supply" and not self.live and not self.strobe():
            if type(args) is not int or args not in (0, 1):
                raise ValueError("supply")
            self.idle()
            self.supply(args)
            self.clock.sleep_ms(150)
            return self.measure()
        if command == "read" and self.live:
            if self.edges != 2 or self.strobe() or not 8000 <= self.duration <= 50000:
                raise ValueError("invalid sample strobe")
            self.live = False
            return [self.captured, mask(self.outputs), self.duration]
        if command != "set" or self.live or self.strobe() or not self.supply():
            raise ValueError("not at rest")
        bits, currents, contact = args
        if not (0 <= bits < 4096 and 0 <= currents < 4 and 0 <= contact <= RELEASE_PROBE):
            raise ValueError("stimulus")
        self.idle()
        for i, pin in enumerate(self.drivers):
            level = (bits >> i) & 1
            # Low-true open collectors vs. high-true dry contacts.
            if level != int(i in (0, 1, 8, 9)):
                pin.init(self.pin.OUT, value=level)
        for i, pin in enumerate(self.cs):
            pin.init(self.pin.OUT, value=(currents >> i) & 1)
        if contact == RELEASE_PROBE:
            self.probe[0].init(self.pin.OPEN_DRAIN, None, value=0)
        elif contact:
            self.probe[contact - 1].init(self.pin.OUT, value=0)
        self.clock.sleep_ms(10)
        self.step = contact == RELEASE_PROBE
        self.edges = 0
        self.live = True
        return self.measure()


if __name__ == "__main__":
    import machine
    import micropython
    from service import serve

    micropython.alloc_emergency_exception_buf(128)
    serve(Fixture(machine), machine)
