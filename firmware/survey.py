"""Standalone, read-only survey. Use instead of main.py with power stages unplugged."""

import time

import micropython
from machine import ADC, Pin
from sensors import Quadrature

# Physical disconnection is essential. Deassert all 4 control pins before sampling.
outputs = [Pin(gp, Pin.OUT, value=0) for gp in (19, 16, 18, 17)]
micropython.alloc_emergency_exception_buf(128)
a, b = Pin(0, Pin.IN), Pin(1, Pin.IN)
quad = Quadrature((a() << 1) | b())


def edge(_):
    quad.edge((a() << 1) | b())


for p in (a, b):
    p.irq(edge, trigger=Pin.IRQ_FALLING | Pin.IRQ_RISING, hard=True)
inputs = [Pin(gp, Pin.IN) for gp in range(2, 12)]
hall = Pin(12, Pin.IN, Pin.PULL_UP)  # No false mark when the Hall channel is unpopulated.
probe = ADC(Pin(28))
print("ms,ticks,bad,index,opened,closed,dry,mains,safe,az_ok,sh_ok,proof,key,mark,probe_mv")
prev = time.ticks_ms()
elapsed = 0
while True:
    now = time.ticks_ms()
    elapsed += time.ticks_diff(now, prev)
    prev = now
    mv = sum(probe.read_u16() for _ in range(8)) * 3300 // 524280
    row = [elapsed, quad.count, int(quad.error)] + [pin() for pin in inputs] + [int(not hall()), mv]
    print(",".join(str(value) for value in row))
    time.sleep_ms(20)
