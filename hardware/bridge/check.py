"""Check B1 against the physical connector contract and the independent BOM."""

import csv
import sys
from pathlib import Path

from hardware.logic import node_map, schematic


def check(path):
    root = schematic(path.read_bytes(), "A  /  REVIEW")
    nodes = node_map(root)
    values = {c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")}

    def pins(ref, nets, numbers=None):
        actual = {n: net for (part, n), net in nodes.items() if part == ref}
        names = nets.split()
        expected = dict(zip(numbers or range(1, len(names) + 1), names, strict=True))
        if actual != expected:
            raise ValueError(f"{ref}: {actual} != {expected}")

    # Viewed from component side, control on left. These are NOT the F0 block numbers.
    pins("J1", "GND DIR PWM SLP FLT CS V3 VM")
    pins("J2", "GND OUTB OUTA VIN")
    pins("J3", "GND VREF")
    pins("J4", "GND VM")
    pins(
        "U1",
        "VM VCP CPH CPL GND VREF AVDD V3 FLT CHOP CS IDRIVE SLP PWM DIR GND "
        "GH1 OUTA GL1 GND SP GL2 OUTB GH2 GND",
    )
    for leg, out in enumerate(("OUTA", "OUTB"), 1):
        pins(f"Q{2 * leg - 1}", f"{out} GH{leg} VM", (1, 4, 5))
        pins(f"Q{2 * leg}", f"SP GL{leg} {out}", (1, 4, 5))
    pins("Q5", "VIN R_GATE VM", (1, 4, 5))
    pins("Q6", "R_BASE R_EMIT R_GATE")
    pins("D1", "VIN R_EMIT")
    pins("D2", "SLP GND")
    pins("TP1", "CHOP")
    for i, names in enumerate(
        (
            "VCP R_GATE",
            "R_BASE GND",
            "VM SLP",
            "SLP GND",
            "IDRIVE GND",
            "V3 VREF",
            "VREF GND",
            "GND SP",
        ),
        1,
    ):
        pins(f"R{i}", names)
    for i, names in enumerate(
        ("VM GND", "VCP VM", "CPH CPL", "AVDD GND", "V3 GND", "VREF GND", "VM GND"), 1
    ):
        actual = {n for (part, _), n in nodes.items() if part == f"C{i}"}
        if actual != set(names.split()):
            raise ValueError(f"C{i}: {actual}")

    required = {r: v for r, v in values.items() if not r.startswith(("J", "H", "TP"))}
    subtotal = 0.0
    count = 0
    with Path(__file__).with_name("bom.csv").open(encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream, delimiter=";")
        next(rows)
        for refs, value, _, qty, _, _, lot, usd, _ in rows:
            if len(refs.split()) * 2 != int(qty):
                raise ValueError(f"Wrong pair quantity for {refs}")
            for ref in refs.split():
                if required.pop(ref) != value:
                    raise ValueError(f"Wrong part value for {ref}")
            count += int(qty)
            if usd:
                if int(lot) < int(qty):
                    raise ValueError(f"Short lot for {refs}")
                subtotal += int(lot) * float(usd)
    if required:
        raise ValueError(f"Missing from BOM: {required}")
    print(
        f"B1: {len(nodes)} pins, {count} SMD parts for two boards, priced lots only USD {subtotal:.2f}"
    )


if __name__ == "__main__":
    check(Path(sys.argv[1]))
