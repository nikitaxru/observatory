"""RP2040 encoder input shared by normal operation and passive commissioning."""


def connect():
    import micropython
    from machine import Pin, disable_irq, enable_irq
    from sensors import Quadrature

    micropython.alloc_emergency_exception_buf(128)
    a, b = Pin(0, Pin.IN, None), Pin(1, Pin.IN, None)
    quad = Quadrature((a() << 1) | b())

    def edge(_):
        quad.edge((a() << 1) | b())

    def read():
        # Copy the same instant for both counts and the latched fault.
        # Allocate the result only after restoring interrupts.
        irq = disable_irq()
        try:
            count = quad.count
            error = quad.error
            ab = quad.prev
            edges_a = quad.edges_a
            edges_b = quad.edges_b
        finally:
            enable_irq(irq)
        return count, error, ab, edges_a, edges_b

    for pin in (a, b):
        pin.irq(edge, trigger=Pin.IRQ_FALLING | Pin.IRQ_RISING, hard=True)
    return read
