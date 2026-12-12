"""Guard C plate monitors. Voltages are relative to Station ground."""

import csv
from itertools import product
from pathlib import Path

from hardware.logic import resistance

# R12..R26. check_guard checks each value AND each pin on the exported board.
DIFFERENTIAL = ("1M1", "82k5", "82k5", "1M1", "80k6", "2k32", "412R", "82k5")
REFERENCE = ("88k7", "1k24", "82k5")
BLEED = ("220k", "220k", "15k", "15k")
NETWORK = DIFFERENTIAL + REFERENCE
NOMINAL = tuple(resistance(v) for v in DIFFERENTIAL)
LADDER = tuple(resistance(v) for v in REFERENCE)
NODES = ("a x", "v x", "x 0", "b y", "v hi", "hi y", "y lo", "lo 0")
NODES += ("v high", "high low", "low 0", "a mid_a", "mid_a 0", "b mid_b", "mid_b 0")
BIAS = [
    f"R{i} {pair} {value:g}"
    for i, (pair, value) in enumerate(zip(NODES, map(resistance, NETWORK + BLEED), strict=True), 12)
]


def thresholds(values, vdd, b, offset):
    """Solve for A minus B at each trip point. B is held at the indicated voltage."""
    a_in, up, down, b_in, top, upper, lower, bottom = values
    g1, g2 = 1 / (top + upper), 1 / (lower + bottom)
    y = (b / b_in + g1 * vdd) / (1 / b_in + g1 + g2)
    lo = y * bottom * g2
    hi = y + (vdd - y) * upper * g1

    def trip(ref):
        return a_in * ((1 / a_in + 1 / up + 1 / down) * (ref + offset) - vdd / up) - b

    return trip(lo), trip(hi)


def common_thresholds(values, ladder, vdd, offset):
    """Solve the inverse of the MON_B divider at U5's two reference voltages."""
    b_in, top, upper, lower, bottom = values[3:]
    g1, g2 = 1 / (top + upper), 1 / (lower + bottom)
    _, middle, base = ladder

    def trip(r):
        ref = vdd * r / sum(ladder)
        return b_in * ((1 / b_in + g1 + g2) * (ref + offset) - vdd * g1)

    return trip(base), trip(base + middle)


def bias(pin, loads, meter=10e6):
    """Unloaded J2 with a voltmeter to J1.2, no Station or shutter attached."""
    a, up, down, b, top, upper, lower, bottom = NOMINAL
    if pin == "J2.1":
        series, load = a, sum(loads[:2])
    elif pin == "J2.2":
        series, load = b, sum(loads[2:])
        up, down = top + upper, lower + bottom
    else:
        raise ValueError(pin)
    source = series + up * down / (up + down)
    return 3.3 * down / (up + down) / (1 + source * (1 / meter + 1 / load))


def corners(values):
    return product(*[(r * 0.999, r * 1.001) for r in values])


def simulate():
    # ±3 mV is an engineering budget per comparator including offset and board errors.
    # Each endpoint is tested separately, no correlation between offsets is required.
    rows = []
    for vdd in (3.10, 3.30, 3.45):
        cases = [
            common_thresholds(NOMINAL[:3] + values, ladder, vdd, offset)
            for values in corners(NOMINAL[3:])
            for ladder in corners(LADDER)
            for offset in (-0.003, 0.003)
        ]
        low, high = zip(*cases)
        assert -0.56 < min(low) <= max(low) < -0.10 < 0.12 < min(high) <= max(high) < 0.58
        rows.append(["B-GND", vdd, "", len(cases), min(low), max(low), min(high), max(high)])
    for vdd, b in product((3.10, 3.30, 3.45), (-15, 0, 1.65, 3, 15)):
        cases = [
            thresholds(values, vdd, b, offset)
            for values in corners(NOMINAL)
            for offset in (-0.003, 0.003)
        ]
        low, high = zip(*cases)
        assert -0.45 < min(low) <= max(low) < 0 < min(high) <= max(high) < 2
        if 0 <= b <= 3:
            assert min(high) > 0.98
        rows.append(["A-B", vdd, b, len(cases), min(low), max(low), min(high), max(high)])
    with Path("build/window.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            ["monitor", "v33", "plate_b", "cases", "lo_min", "lo_max", "hi_min", "hi_max"]
        )
        writer.writerows(rows)
    print(
        "Guard C windows",
        sum(row[3] for row in rows),
        "corners, nominal trips V",
        thresholds(NOMINAL, 3.3, 0, 0),
        common_thresholds(NOMINAL, LADDER, 3.3, 0),
    )


def interlock(delay_ms, start_ms, offset_mv=0, *, differential_only=False):
    """Open-drain comparator, /MR, and retriggerable STM811 + LED gate.

    The RC implements a behavioral timeout, not a physical timing capacitor.
    Reset is immediate in this model. Sub-10 us glitch capture is not specified.
    """
    monitor = [f"(v(x)>(v(hi)+{offset_mv}m))", f"(v(x)<(v(lo)-{offset_mv}m))"]
    if not differential_only:
        monitor += [f"(v(y)>(v(high)+{offset_mv}m))", f"(v(y)<(v(low)-{offset_mv}m))"]
    return [
        *(BIAS[: len(DIFFERENTIAL)] if differential_only else BIAS),
        f"Vcommand drive_cmd 0 pulse(0 3.3 {start_ms}m 1u 1u 2 4)",
        "Sq1 v command drive_cmd 0 touch",
        "R9 command 0 1k",
        "R10 command mr 1k",
        "Rpull v mr 10k",
        "Boutside outside 0 v=" + "||".join(monitor),
        ".model sink sw(ron=35 roff=1G vt=0.5 vh=0.01)",
        "Sout mr 0 outside 0 sink",
        "Vone one 0 1",
        f"Rtimer one timer {delay_ms / 0.69314718056:g}k",
        "Ctimer timer 0 1u",
        ".model reset sw(ron=1 roff=100G vt=-1.5 vh=0.05)",
        "Sreset timer 0 0 mr reset",
        "Bready ready 0 v=3*(v(timer)>0.5)",
        "Bcmd cmd 0 v=v(ready)*(v(command)>1.5)",
        "Bnc nc 0 v=v(ready)*(v(mirror)>1.5)",
    ]


if __name__ == "__main__":
    simulate()
