"""Harness from the keyed positions of both actual KiCad exports to panel terminals."""

import csv
from pathlib import Path

OUT = Path("build/cabinet")
# Connector contacts in numerical order. Split nodes at a terminal, never two wires per pin.
HARNESS = {
    "A1.J1": ("V5 GND", ["PS.+5V", "PS.0V"]),
    "A1.J2": ("IR GND A_IN B_IN", ["X1.01 IR", "X1.02 COM", "X1.03 A", "X1.04 B"]),
    "A1.J3": (
        "V33 IDX_IN OP_IN CL_IN GND",
        ["X1.05 +3V3", "X1.06 INDEX", "X1.07 OPEN", "X1.08 CLOSED", "X1.09 COM"],
    ),
    "A1.J4": (
        "V33 DRY_IN AC_IN SAFE_IN FB_IN GND",
        ["X1.10 +3V3", "X1.11 DRY", "X1.12 MAINS", "X1.13 SAFE", "X1.14 K1 NO return", "X1.15 COM"],
    ),
    "A1.J5": ("GND AZ_PWM DIR AZ_OK AZ_CS", ["G1." + p for p in "GND PWM DIR FLT CS".split()]),
    "A1.J6": ("GND SH_PWM DIR SH_OK SH_CS", ["G2." + p for p in "GND PWM DIR FLT CS".split()]),
    "A1.J7": ("GND COIL_EN", ["Q.COM", "Q.IN + A2.J1.3"]),
    "A1.J8": ("SENSE GND", ["A2.J3.1", "A2.J3.2"]),
    "A1.J9": ("V33 KEY_IN", ["X1.16 +3V3", "X1.17 KEY"]),
    "A2.J1": (
        "V33 GND COIL_EN K1_NC",
        ["X1.10 +3V3", "X1.15 COM", "A1.J7.2 + Q.IN", "X1.18 K1 mirror NC return"],
    ),
    "A2.J2": ("PLATE_A PLATE_B", ["X2.09 via sense fuse A", "X2.10 via sense fuse B"]),
    "A2.J3": ("SENSE RETURN", ["A1.J8.1", "A1.J8.2"]),
}
FIELD = [
    ("X1.05", "INDEX / OPEN / CLOSED dry contacts", "X1.06 / 07 / 08"),
    ("X1.10", "DRY / MAINS / SAFE dry contacts", "X1.11 / 12 / 13"),
    ("X1.10", "K1 separate NO", "X1.14"),
    ("X1.10", "K1 mirror NC", "X1.18"),
    ("X1.16", "Door key independent contact", "X1.17"),
    ("X1.19..24", "S: emergency stop / access / manual reset", "TBD after device selection"),
    ("X2.01 / 02", "VM / return from protected reserve DC", "F.MOTOR -> K0 -> P1 / P2"),
    ("X2.03 / 04", "VLOG / return from reserve DC", "F.LOGIC -> PS input"),
    ("X2.05 / 06", "regulated PC supply / return", "F.PC -> PC DC input"),
    ("X2.07 / 08", "G1 OUTA / OUTB", "azimuth motor group"),
    ("X2.09 / 10", "G2 OUTA / OUTB via K1 NO1 / NO2", "plates A / B"),
    ("X2.11 / 12", "VCTRL / return from protected reserve", "F.CTRL -> S / K0 / Q / K1"),
    ("P1 / P2", "branch protection and local buffer", "G1 / G2 VIN and power GND"),
    ("S", "K0 reset chain / feedback", "independent SAFE -> X1.13"),
    ("Q", "3.3 V active high driver + coil suppressor", "K1 coil"),
    ("PC LAN", "panel LAN", "trusted LAN / VPN"),
    ("PC USB-A", "A-B cable -> inside PC-A (B)", "PC-A outside (A)"),
    ("PC-A or external PC", "one removable A-B cable", "USB-B outside (B)"),
    ("USB-B inside (A)", "upstream only", "H1 captive USB-A plug"),
    ("H1 port 1", "USB-A to micro-B data", "Station E Pico"),
    ("H1 port 2", "U1 USB-RS232 -> panel DE9 male 1:1", "#505 -> AudioStar RS232"),
    ("AudioStar HBX", "original cable", "LX90 HBX"),
]


def check(board, rows):
    expected = {ref for ref in HARNESS if ref.startswith(board + ".")}
    for row in rows:
        if not row["Reference"].startswith("J") or row["DNP"]:
            continue
        key = board + "." + row["Reference"]
        pins, dest = HARNESS[key]
        if row["Pin order"] != pins or len(pins.split()) != len(dest):
            raise ValueError("connector revision mismatch: " + key)
        expected.remove(key)
    if expected:
        raise ValueError("missing connectors " + str(expected))


def export():
    OUT.mkdir(parents=True, exist_ok=True)
    for ref, folder in [("A1", "station"), ("A2", "guard")]:
        with (Path("build/delivery") / folder / "bom.csv").open() as source:
            check(ref, csv.DictReader(source))
    with (OUT / "wiring.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Контакт", "Цепь", "Соединение"])
        for key, (pins, dest) in HARNESS.items():
            for index, (net, point) in enumerate(zip(pins.split(), dest, strict=True), 1):
                w.writerow([f"{key}.{index}", net, point])
        w.writerows(FIELD)


if __name__ == "__main__":
    export()
