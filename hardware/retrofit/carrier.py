"""One physical insert. Millimetres from top left on the component side.

The DDW screw positions are photo estimates for keepouts, never drill centres.
"""

from dataclasses import dataclass
from string import ascii_uppercase

PITCH = 2.54
W, H = 160, 146
THICK = 1.6
GAP = 8
LID = 5
RISE = 15
SUPPORTS = ((9, 8), (154, 7), (154, 141), (9, 141))
TERMINALS = (("J8", 50, "SHUT"), ("J7", 74, "ROT"), ("J2", 97, "STOP"), ("J1", 120, "12V"))
# Holes share one 63 x 57 lattice. RS is on the upper CTRL card.
ORIGIN = {"L": (0, 6), "SH": (28, 0), "AZ": (28, 21), "RS": (0, 30)}
ROWS = {"L": 40, "AZ": 20, "SH": 20, "RS": 16}


def point(board, pad):
    left, top = ORIGIN[board]
    column, row = ascii_uppercase.index(pad[0]), int(pad[1:]) - 1
    if not 0 <= row < ROWS[board]:
        raise ValueError(f"{board}.{pad}")
    return (
        round(W / 2 + 0.25 + (left + column - 31) * PITCH, 3),
        round(H / 2 + (top + row - 28) * PITCH, 3),
    )


@dataclass(frozen=True)
class Card:
    zone: str
    ref: str
    title: str

    @property
    def outline(self):
        x, y = point(self.zone, "A1")
        return (
            round(x - PITCH / 2, 3),
            round(y - PITCH / 2, 3),
            round((27 if self.zone == "L" else 26) * PITCH, 3),
            round(ROWS[self.zone] * PITCH, 3),
        )

    @property
    def signals(self):
        if self.zone == "L":
            return CONTROL
        a = self.zone
        out = "ROT_A" if a == "AZ" else "Q1_A"
        return (a + "_PWM", "DIR_Q", a + "_OK", a + "_3V", "-", "-", "-", "-", a + "_A", out)

    @property
    def power(self):
        if self.zone == "L":
            return ()
        return (self.zone + "_VIN", "GND", self.signals[-1], self.zone + "_B")

    @property
    def header(self):
        x, y = point(self.zone, "Z10" if self.zone == "L" else "B9")
        return tuple(
            (round(x + i % 2 * PITCH, 3), round(y + i // 2 * PITCH, 3))
            for i in range(len(self.signals))
        )

    @property
    def posts(self):
        return tuple(point(self.zone, c + str(n)) for n in (2, ROWS[self.zone] - 1) for c in "BY")


CARDS = (Card("L", "CPU", "CTRL"), Card("SH", "SHUT", "G2 SHUT"), Card("AZ", "ROT", "G1 ROT"))
# Stable pin assignments for the N8R8 prototype and the installed unit.
# GPIO38 must be free (RGB on 48). No factory jig on the product's GPIO.
GPIO = dict(
    AZ_I=1,
    SH_I=2,
    PROBE=4,
    KEY=5,
    INDEX=6,
    PROOF=7,
    SAFE=8,
    AZ_OK=9,
    ETH_CS=10,
    MOSI=11,
    SCK=12,
    MISO=13,
    SH_OK=14,
    SELECT=15,
    DIR=16,
    UART_TX=17,
    UART_RX=18,
    USB_DM=19,
    USB_DP=20,
    PWM=21,
    WDI=38,
    ENC_A=39,
    ENC_B=40,
    DRY=41,
    MAINS=42,
    ARM=47,
)
# 2x16 on the controller. Even contacts are paired with the preceding odd pin.
# POWER refers to the logic rail only. Ethernet, USB and J6 stay on this card.
CONTROL = (
    "GND",
    "V33",
    "GND",
    "V33",
    "AZ_I",
    "GND",
    "SH_I",
    "GND",
    "PROBE",
    "GND",
    "ENC_A",
    "ENC_B",
    "INDEX",
    "KEY",
    "SAFE",
    "PROOF",
    "DRY",
    "MAINS",
    "AZ_OK",
    "SH_OK",
    "PWM",
    "GND",
    "DIR",
    "SELECT",
    "ARM",
    "GND",
    "WDI",
    "GND",
    "RESET_NO",
    "-",
    "-",
    "-",
)


def check_pins(cpu):
    remote = set(cpu) - {"LAN_IF", "USB_IF", "UART_TX", "UART_RX"}
    if set(CONTROL) - {"-", "RESET_NO"} != remote or len(CONTROL) != 32:
        raise ValueError("A3 and the removable header differ")
    if set(GPIO) != (remote - {"V33", "GND"}) | {
        "ETH_CS",
        "MOSI",
        "SCK",
        "MISO",
        "USB_DM",
        "USB_DP",
        "UART_TX",
        "UART_RX",
    }:
        raise ValueError("Incorrect GPIO coverage")
    if len(set(GPIO.values())) != len(GPIO) or set(GPIO.values()) & {
        0,
        3,
        35,
        36,
        37,
        43,
        44,
        45,
        46,
        48,
    }:
        raise ValueError("Reserved or duplicate GPIO")


def check_clearance(boards):
    """Compare actual maps to the posts of the removable cards."""
    for card in CARDS:
        for zone in ("L", "RS") if card.zone == "L" else (card.zone,):
            board = boards[zone]
            if board["rows"] != ROWS[zone]:
                raise ValueError("Map height does not match the installed carrier")
            for h in board["pins"]:
                x, y = point(zone, h)
                if any((x - u) ** 2 + (y - v) ** 2 < 3.8**2 for u, v in card.posts):
                    raise ValueError(f"Mounting keepout: {zone}.{h}")
                if any(abs(x - u) < 1 and abs(y - v) < 1 for u, v in card.header):
                    raise ValueError(f"Header collision: {zone}.{h}")


def connectors(nodes):
    """Contact numbers viewed through each card from the lid, without mirroring."""
    for card in CARDS:
        if card.power:
            i = 1 if card.zone == "AZ" else 2
            links = {
                v for (r, _), v in nodes.items() if r in (f"G{i}", f"C{i}", f"R{i}", f"R{29 + i}")
            }
            if links - {card.zone + "_VM", card.zone + "_SET"} != (
                set(card.signals) | set(card.power)
            ) - {"-"}:
                raise ValueError(f"Driver nets disagree with KiCad: {card.ref}")
        for number, (net, (x, y)) in enumerate(zip(card.signals, card.header, strict=True), 1):
            yield card.ref, "Signal", number, net, x, y
        for number, (net, (x, y)) in enumerate(
            zip(card.power, card.posts if card.power else (), strict=True), 1
        ):
            yield card.ref, "Power M3", number, net, x, y
