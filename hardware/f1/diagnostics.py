"""Check the Rev 8 motor selector, ROT presence detector and ADC ranges."""

import argparse
import math
from itertools import product
from pathlib import Path

from check import netlist
from watchdog import quantity


def verify_panel(nodes):
    """Check the two steady throws against the native netlist."""

    def terminals(ref):
        return [net for (part, _), net in sorted(nodes.items()) if part == ref]

    for selector, reverser, load, pcb in (
        ("SW25", "SW26", "X2", ("ROT_A", "ROT_B")),
        ("SW28", "SW27", "X3", ("PL_A", "PL_B")),
    ):
        common, automatic, manual = (terminals(selector)[i : i + 2] for i in (0, 2, 4))
        if common != terminals(load) or automatic != list(pcb) or manual != terminals(reverser)[2:]:
            raise ValueError(f"Incorrect {selector} harness connections")
        if len(set(common + automatic + manual)) != 6:
            raise ValueError(f"{selector} does not isolate both conductors")
        if terminals(reverser)[:2] != ["VM_MAN_FUSED", "PGND"]:
            raise ValueError(f"{reverser} is not protected by F6 and ALL STOP")
    print(
        "Panel: both selector throws isolate both PCB terminals in MANUAL; verify contact overlap on hardware"
    )


def rot_corners(items):
    pull_a, pull_b, top, bottom, ref_a, ref_b = (
        quantity(items[f"R{i}"][0]) for i in range(900, 906)
    )
    off, on = [], []
    tolerance = (0.99, 1.01)
    # BAV199: <= 80 nA per diode even at 150 °C and 75 V. Allow both
    # leakage currents and TLV1704 input bias (20 nA) in either direction.
    input_leak_bound = (2 * 80 + 20) * 1e-9
    for scale in product(tolerance, repeat=6):
        ra, rb, rt, rd, rh, rl = (
            r * factor
            for r, factor in zip((pull_a, pull_b, top, bottom, ref_a, ref_b), scale, strict=True)
        )
        for supply, forward, la, lb, offset, input_leak in product(
            (3.135, 3.465),
            (0.12, 0.45),
            (-50e-6, 50e-6),
            (-50e-6, 50e-6),
            (-5.5e-3, 5.5e-3),
            (-input_leak_bound, input_leak_bound),
        ):
            source = supply - forward
            threshold = supply * rl / (rh + rl) + offset
            for load, readings in ((10e6, off), (0.2, on), (10, on)):
                g_a, g_b, g_motor = 1 / ra, 1 / rb + 1 / (rt + rd), 1 / load
                a_feed = source / ra + la
                b_feed = lb + input_leak * rd / (rt + rd)
                b = ((g_a + g_motor) * b_feed + g_motor * a_feed) / (
                    (g_a + g_motor) * (g_b + g_motor) - g_motor**2
                )
                sense = b * rd / (rt + rd) + input_leak * rt * rd / (rt + rd)
                margin = sense - threshold
                readings.append((sense, margin))
    if max(x[1] for x in off) >= 0 or min(x[1] for x in on) <= 0:
        raise ValueError("ROT presence windows overlap")
    print(
        f"ROT at 65 °C: {len(off) + len(on)} corners, open <= {max(x[0] for x in off):.3f} V, "
        f"0.2–10 Ω >= {min(x[0] for x in on):.3f} V; "
        f"margins {-max(x[1] for x in off):.3f}/{min(x[1] for x in on):.3f} V"
    )
    shift = input_leak_bound * 1.01 / (1 / bottom + 1 / (top + pull_b))
    print(
        f"ROT: aggregate leakage shifts sense by <= {shift * 1e3:.1f} mV; "
        f"probe <= {3.465 / (0.99 * pull_a + 0.99 * pull_b) * 1e3:.3f} mA without output leakage; "
        f"clamp source <= {16 / (0.99 * top) * 1e3:.3f}/{30 / (0.99 * top) * 1e3:.3f} mA at +16/−30 V"
    )


def usb_backfeed_budget(items):
    """Bound the known resistor-fed sources, with ideal zero-drop input clamps."""

    def ohms(ref):
        return quantity(items[ref][0])

    drive_series = [f"R{i}" for i in range(40, 46)]
    sources = sum(3.465 / (0.99 * ohms(ref)) for ref in (*drive_series, "R809", "R810", "R904"))
    sources += 3.465 / (0.99 * (ohms("R9") + ohms("R11")))
    sources += 16 / (0.99 * ohms("R902"))
    bleeder = 1.01 / (1 / ohms("R8") + 1 / ohms("R12"))
    remaining = 0.20 / bleeder - sources
    if remaining <= 0:
        raise ValueError("resistor-fed sources exceed the V5 backfeed budget")
    print(
        f"USB-only: modeled sources <= {sources * 1e3:.3f} mA / V5 <= {sources * bleeder:.3f} V "
        f"before D1 and other semiconductor leakage; remaining budget {remaining * 1e3:.3f} mA"
    )


def adc_corners(items):
    pull = quantity(items["R911"][0])
    floor = quantity(items["R912"][0])
    readings = {}
    atten3_max, atten3_error = 2.90, 0.050
    atten0_max, atten0_error = 0.85, 0.005
    ntc_reread, ntc_invalid = 0.80, 2.85
    for t in (-30, 0, 25, 50, 85, 100, 125, 130):
        nominal = 10_000 * math.exp(3430 * (1 / (t + 273.15) - 1 / 298.15))
        corners = []
        for rail, r25, beta, upper, lower, leakage in product(
            (3.135, 3.465),
            (0.99, 1.01),
            (0.97, 1.03),
            (0.99, 1.01),
            (0.99, 1.01),
            (-0.75e-6, 0.75e-6),
        ):
            r_ntc = r25 * 10_000 * math.exp(3430 * beta * (1 / (t + 273.15) - 1 / 298.15))
            r_low = r_ntc + floor * lower
            r_high = pull * upper
            corners.append((rail / r_high + leakage) / (1 / r_high + 1 / r_low))
        readings[t] = min(corners), max(corners)
        lo, hi = readings[t]
        if lo > atten3_max or hi + atten3_error >= ntc_invalid:
            adc = "cold/invalid possible; reject overrange"
        else:
            error = atten0_error if hi + atten3_error < ntc_reread else atten3_error
            adc = f"{lo - error:.3f}–{hi + error:.3f} V including ADC error"
        print(
            f"NTC {t:4d} °C: {3.3 * (nominal + floor) / (pull + nominal + floor):.3f} V nominal; "
            f"{lo:.3f}–{hi:.3f} V at pin; {adc}"
        )
    open_min = 3.135 - 0.75e-6 * pull * 1.01
    if not (
        readings[130][0] > atten0_error
        and ntc_reread + atten3_error <= atten0_max + 1e-9
        and readings[50][1] + atten3_error < ntc_reread
        and readings[0][1] + atten3_error < ntc_invalid < atten3_max < open_min
    ):
        raise ValueError("NTC range switching or open-circuit guard invalid")
    top = quantity(items["R907"][0])
    bottom = quantity(items["R908"][0])
    lows, highs = [], []
    low_leak_limits = []
    for a, b, leak in product((0.99, 1.01), (0.99, 1.01), (-0.75e-6, 0.75e-6)):
        up, down = top * a, bottom * b
        # 0.85 V is a screening assumption at roughly 5 mA; 5 µA is a
        # test budget for D902, not a guaranteed maximum at elevated T.
        lows.append((0.85 / up + leak + 5e-6) / (1 / up + 1 / down) + atten3_error)
        low_leak_limits.append(
            tuple(
                (threshold - atten3_error) * (1 / up + 1 / down) - 0.85 / up - leak
                for threshold in (1.0, 1.2)
            )
        )
        highs.extend((v / up + leak) / (1 / up + 1 / down) for v in (4.70, 5.25))
    if max(lows) >= 1.0 or min(highs) - atten3_error <= 2.25 or max(highs) > 3.135:
        raise ValueError("WD1/WD2 ADC thresholds invalid")
    leak_1, leak_12 = map(min, zip(*low_leak_limits, strict=True))
    print(
        f"WD1/WD2: LOW <= {max(lows):.3f} V with screening assumptions; "
        f"HIGH at pin {min(highs):.3f}–{max(highs):.3f} V, upper end may clip; "
        f"D902 leakage budget {leak_1 * 1e6:.1f}/{leak_12 * 1e6:.1f} µA at LOW thresholds 1.0/1.2 V"
    )


def fault_flag(items):
    """Check push-pull comparators through the Schmitt OR and output limiter."""
    input_r = max(quantity(items["R564"][0]), quantity(items["R574"][0])) * 1.01
    output_r = quantity(items["R918"][0]) * 1.01
    margins = []
    for rail in (3.135, 3.465):
        # Conservative bounds around the TI VT tables at VCC=3 and 4.5 V.
        high = 0.8 * rail - 5e-6 * input_r
        low = 0.25 + 5e-6 * input_r
        margins.append(
            (high - 0.70 * rail, 0.24 * rail - low, rail - 0.1 - output_r * 1e-6 - 0.8 * rail)
        )
    guards = tuple(map(min, zip(*margins, strict=True)))
    if min(guards) <= 0:
        raise ValueError(f"common BTS flag has insufficient logic margin: {guards}")
    print(
        f"BTS flag OR: input HIGH/LOW margins {guards[0]:.3f}/{guards[1]:.3f} V, "
        f"MCP HIGH margin {guards[2]:.3f} V"
    )


def verify(xml):
    nodes, items = netlist(xml)
    verify_panel(nodes)
    rot_corners(items)
    usb_backfeed_budget(items)
    adc_corners(items)
    fault_flag(items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    verify(parser.parse_args().xml)
