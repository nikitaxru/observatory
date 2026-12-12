"""Acceptance criteria independent of the as-routed interlock implementation."""

from dataclasses import dataclass
from itertools import product

from firmware.sensors import probe

from .service import RELEASE_PROBE

INPUTS = "A B INDEX OPEN CLOSED DRY MAINS SAFE AZ_OK SH_OK PROOF KEY".split()
OUTPUTS = "J5.2/AZ_PWM J6.2/SH_PWM J5.3/DIR J6.3/DIR J7.2/COIL_EN".split()
CS_TEST_MV = (780, 905)
CONTACTS = ("away", "locked", "unlocked")
RISE_US = (410, 845)
RAILS = (("J2.1/IR", 4600, 5250), ("J4.1/V33", 3100, 3500), ("U1.39/VSYS", 4200, 5250))


@dataclass(frozen=True)
class Vector:
    name: str
    inputs: int = 0
    drive: int = 0
    currents: int = 0
    contact: int = 0


def vectors():
    yield Vector("all-low")
    yield Vector("all-high", 4095)
    for i, label in enumerate(INPUTS):
        yield Vector("one-" + label, 1 << i)
        yield Vector("zero-" + label, 4095 ^ (1 << i))
    for currents, contact in product(range(4), range(3)):
        yield Vector(f"analog-{currents}-{CONTACTS[contact]}", currents=currents, contact=contact)
    yield Vector("probe-release", contact=RELEASE_PROBE)
    for i, row in enumerate(product(range(2), repeat=8)):
        arm, safe, pwm, select, index, proof, az, sh = row
        bits = index << 2 | safe << 7 | az << 8 | sh << 9 | proof << 10
        for direction in range(2):
            drive = pwm | direction << 1 | select << 2 | arm << 3
            yield Vector(f"gate-{i:03}.{direction}", bits, drive)


def expected_mask(v):
    def high(bit):
        return (v.inputs >> bit) & 1

    pwm, direction, select, arm = ((v.drive >> bit) & 1 for bit in range(4))
    common = arm & pwm & high(7)
    coil = select & high(2)
    az = common & (1 - select) & (1 - high(10)) & high(8)
    sh = common & coil & high(10) & high(9)
    return az | sh << 1 | direction << 2 | direction << 3 | coil << 4


def differences(labels, actual, expected):
    return [
        f"{name} expected {(expected >> bit) & 1}"
        for bit, name in enumerate(labels)
        if (actual ^ expected) & (1 << bit)
    ]


def supply_errors(rails, powered=True, *, usb=True):
    limits = list(RAILS)
    if not powered:
        for i in range(1 if usb else 3):
            limits[i] = (RAILS[i][0], 0, 250)
    elif not usb:
        # J1 feeds VSYS through the station's silicon diode. The normal
        # USB-backed VSYS threshold does not apply to this measurement.
        limits[2] = (RAILS[2][0], 3550, 5000)
    errors = [
        f"{name} outside {lo}..{hi} mV"
        for (name, lo, hi), value in zip(limits, rails, strict=True)
        if not lo <= value <= hi
    ]
    if powered and not usb and not 250 <= rails[0] - rails[2] <= 1100:
        errors.append("D1 path: IR minus VSYS outside 250..1100 mV")
    return errors


def diagnose(v, sample, capture):
    active, off, duration = capture
    errors = differences(OUTPUTS, active, expected_mask(v))
    errors += ["off " + err for err in differences(OUTPUTS, off, 0)]
    if not 8000 <= duration <= 50000:
        errors.append("strobe duration")
    if v.contact == RELEASE_PROBE:
        before, low, high, gap, after = sample
        if not 0 < gap <= 75:
            raise ValueError("J8.1 sampling interval")
        if probe(before) != "locked" or probe(after) != "away":
            errors.append("J8.1 expected locked to away")
        lo, hi = RISE_US
        if not (0 < low < high <= 4000 and lo <= high - low <= hi):
            errors.append(f"J8.1 R31/C10 rise outside {lo}..{hi} us")
        return errors
    inputs, az, sh, sense = sample
    errors += differences(INPUTS, inputs, v.inputs)
    for bit, (name, mv) in enumerate((("J5.5/AZ_I", az), ("J6.5/SH_I", sh))):
        lo, hi = CS_TEST_MV if v.currents & (1 << bit) else (0, 40)
        if not lo <= mv <= hi:
            errors.append(f"{name} outside {lo}..{hi} mV")
    if probe(sense) != CONTACTS[v.contact]:
        errors.append("J8.1 expected " + CONTACTS[v.contact])
    return errors
