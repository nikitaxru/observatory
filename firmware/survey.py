"""Standalone, read-only survey. Use instead of main.py with power stages unplugged."""

HEADER = (
    "format,seq,ms,ticks,bad,ab,edges_a,edges_b,index,opened,closed,dry,mains,"
    "safe,az_ok,sh_ok,proof,key,mark,j1_lost,probe_mv"
)
FORMAT = "DDW3"


def run():
    import time

    from encoder import connect
    from machine import ADC, Pin

    # Keep the pins low throughout the test. Physically isolate power stages.
    for gp in (19, 16, 18, 17):
        Pin(gp, Pin.OUT, value=0)
    read_encoder = connect()
    inputs = [Pin(gp, Pin.IN) for gp in range(2, 12)]
    hall = Pin(12, Pin.IN, Pin.PULL_UP)
    j1_lost = Pin(15, Pin.IN, Pin.PULL_UP)
    probe = ADC(Pin(28))
    print(HEADER)
    prev = time.ticks_ms()
    elapsed = seq = 0
    while True:
        now = time.ticks_ms()
        elapsed += time.ticks_diff(now, prev)
        prev = now
        ticks, error, ab, edges_a, edges_b = read_encoder()
        levels = [pin() for pin in inputs]
        mv = sum(probe.read_u16() for _ in range(8)) * 3300 // 524280
        row = [FORMAT, seq, elapsed, ticks, int(error), ab, edges_a, edges_b]
        row.extend(levels)
        row.extend((int(not hall()), j1_lost(), mv))
        print(",".join(str(value) for value in row))
        seq += 1
        time.sleep_ms(20)


if __name__ == "__main__":
    run()
