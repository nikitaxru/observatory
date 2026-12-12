"""USB-only input demonstrator for a loose, non-wireless RP2040 Pico or Pico H."""

import time

from machine import Pin


def run():
    # Four external 10k pull-downs, as on Station E. No motor outputs.
    pins = [Pin(n, Pin.IN, None) for n in (2, 3, 4, 5)]
    led = Pin(25, Pin.OUT, value=0)
    try:
        while True:
            index, opened, closed, dry = [pin.value() for pin in pins]
            if opened and closed:
                state = "CONFLICT"
            elif not dry:
                state = "WET"
            elif not index:
                state = "AWAY"
            elif opened:
                state = "OPEN"
            elif closed:
                state = "CLOSED"
            else:
                state = "BETWEEN"
            led.value(int(state == "CLOSED"))
            print("INDEX=%d OPEN=%d CLOSED=%d DRY=%d | %s" % (index, opened, closed, dry, state))
            time.sleep_ms(400)
    finally:
        led.off()


if __name__ == "__main__":
    run()
