"""Generate isolated perfboard fixtures from the checked F0 netlist, never a PCB release."""

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from string import ascii_uppercase
from zipfile import ZIP_DEFLATED, ZipFile

from examples.f0_logic import DRIVE, GPIO, READ, check_adc, coupled, exercise
from hardware.logic import node_map, schematic
from hardware.retrofit.check import check, gate_model

TITLES = {"L": "Блокировки", "AZ": "Ток вращения", "SH": "Ток заслонки", "RS": "AudioStar"}
# Functional terminals only. Never use the abstract symbol pin numbers as connector numbers.
REVIEW = {
    "A1": "Аппаратный таймер, защёлка, взвод и управление K0",
    "A2": "Тип и уровни полевых входов, обрывы и согласование",
    "A3": "ESP32-S3, W5500, USB, SERVICE и прошивка",
    "A4": "Адаптация Guard C к F0, DSR и задержка после снятия напряжения",
    "J1": "Проверить DIRECT",
    "J2": "Проверить ALL STOP",
    "J4": "На модуле Ethernet",
    "J5": "На отладочной плате",
    "J6": "Внешняя колодка 4P4C с проверенной нумерацией",
    "J7": "Выход вращения",
    "J8": "Выход на пластины",
    "K0": "Отключение питания мостов и обратный контакт",
    "K1": "Два силовых полюса, подтверждение и зеркальный контакт",
    "PS1": "Регулятор, контроль питания и блокировка просадки",
    "SW1": "Местный взвод, отдельный от SERVICE",
    "R30": "Внешний шунт вращения",
    "R31": "Внешний шунт заслонки",
}


def verify_fixture(root):
    """Run the exact test program against gates wired by KiCad, including both flip-flops."""
    settle = gate_model(root)
    q = (0, 0)
    direction = arm = 0

    def sample(s):
        nonlocal arm, q, direction
        x = settle(s, q)
        edge = s["ARM"] and not arm
        arm = s["ARM"]
        if edge:
            direction = s["DIR"]
        q = tuple(
            x[net] & (x["NOT_PWM"] if edge else q[i])
            for i, net in enumerate(("AZ_CLEAR", "SH_CLEAR"))
        )
        return tuple(dict(settle(s, q), DIR_Q=direction)[name] for name in READ)

    count = exercise(sample)
    for mode in ("ZERO", "AZ+", "AZ-", "SH+", "SH-"):
        mv = 3300 * 4.7 / (2200 + 4.7)
        diff = [mv if mode == a + "+" else -mv if mode == a + "-" else 0 for a in ("AZ", "SH")]
        values = [1650 + 20 * x for x in diff]
        lo = 3300 * 10 / (10 + 1 + 10)
        az, sh = [int(lo < value < 3300 - lo) for value in values]
        check_adc(mode, values)
        coupled(lambda state: sample(dict(state, AZ_OK=az, SH_OK=sh)), mode == "ZERO")
    return count


def dip(column, row, count):
    """Pin 1 top left. 0.6 inch row spacing on a 0.1 inch grid."""
    right = ascii_uppercase[ascii_uppercase.index(column) + 6]
    return [f"{column}{r}" for r in range(row, row + count // 2)] + [
        f"{right}{r}" for r in reversed(range(row, row + count // 2))
    ]


def placement():
    result = {}
    for i in range(7):
        x = "EP"[i % 2]
        y = 4 + (i // 2) * 11
        result[f"U{11 + i}"] = dip(x, y, 14)
        result[f"C{11 + i}"] = [c + str(y - 2) for c in ("KL", "VW")[i % 2]]
    for i in range(12):
        result[f"R{10 + i}"] = [c + str(37 + i % 6) for c in ("PS", "UX")[i // 6]]
    boards = {
        "L": (
            44,
            result,
            {"B1": "V33", "B2": "GND", **{f"B{4 + i}": n for i, n in enumerate(DRIVE + READ)}},
        )
    }
    for i, code in enumerate(("AZ", "SH")):
        # The two differential terminals are for millivolt injection or Kelvin sense only.
        first = "ROT_A" if not i else "K1_A"
        pins = {
            "B1": "V33",
            "B2": "GND",
            "B6": f"{code}_A",
            "B7": first,
            "Y6": f"{code}_OK",
            "Y7": f"{code}_I",
            "Y8": f"{code}_3V",
        }
        parts = {f"U{21 + 2 * i}": dip("E", 6, 8), f"U{22 + 2 * i}": dip("P", 6, 8)}
        for j, pair in enumerate(("M14 N14", "K4 L4", "V4 W4")):
            parts[f"C{21 + 3 * i + j}"] = pair.split()
        for j, pair in enumerate(
            ("P13 S13", "P15 S15", "P17 S17", "U13 X13", "U15 X15", "J12 M12")
        ):
            parts[f"R{40 + 10 * i + j}"] = pair.split()
        boards[code] = (20, parts, pins)
    boards["RS"] = (
        20,
        {
            "U31": dip("J", 6, 16),
            "C31": ["G6", "G8"],
            "C32": ["G9", "G10"],
            "C33": ["E7", "E8"],
            "C34": ["G11", "G12"],
            "C35": ["P4", "Q4"],
        },
        {
            "B1": "V33",
            "B2": "GND",
            "B6": "UART_TX",
            "B7": "UART_RX",
            "Y6": "GND",
            "Y8": "AS_TX",
            "Y9": "AS_RX",
        },
    )
    return boards


def boards_for(root):
    nodes = node_map(root)
    values = {c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")}
    doc = {}
    used = set()
    for code, (height, parts, ports) in placement().items():
        pins = {}
        for ref, holes in parts.items():
            if ref in used or {i for r, i in nodes if r == ref} != set(range(1, len(holes) + 1)):
                raise ValueError(f"Verify footprint {ref}")
            used.add(ref)
            for i, hole in enumerate(holes, 1):
                if hole in ports or hole in pins:
                    raise ValueError(f"Collision {code} {hole}")
                pins[hole] = [f"{ref}.{i}", nodes[ref, i]]
        nets = {n for _, n in pins.values()}
        if set(ports.values()) - nets:
            raise ValueError(f"Header does not match {code}")
        for hole, net in ports.items():
            pins[hole] = ["Х" + hole, net]
        groups = defaultdict(list)
        for hole, (label, net) in pins.items():
            if hole[0] not in ascii_uppercase or not 1 <= int(hole[1:]) <= height:
                raise ValueError(hole)
            if not net.startswith("unconnected-"):
                groups[net].append(hole)
        if any(len(points) < 2 for points in groups.values()):
            raise ValueError(f"Open on {code}")
        # If KiCad moves a net off this island it must still have a physical terminal.
        external = {net for (ref, _), net in nodes.items() if ref not in parts}
        if (nets & external) != set(ports.values()):
            raise ValueError(
                f"Check interconnects {code}: {(nets & external) ^ set(ports.values())}"
            )
        doc[code] = dict(
            title=TITLES[code],
            rows=height,
            parts=parts,
            pins=pins,
            nets=groups,
            ports=ports,
            values={r: "1k 0.1% (стенд)" if r in {"R41", "R51"} else values[r] for r in parts},
        )
    if used | set(REVIEW) | {r for r, v in values.items() if "TBD" in v} != set(values):
        raise ValueError("Unclassified parts in F0")
    return doc


def save_csv(dest, header, rows):
    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)


def generate(path):
    check(path)
    root = schematic(path.read_bytes(), "F0")
    steps = verify_fixture(root)
    boards = boards_for(root)
    nodes = node_map(root)
    values = {c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")}
    owned = {r: b for b, d in boards.items() for r in d["parts"]}
    dest = path.parent / "bench"
    dest.mkdir(exist_ok=True)
    harness = [
        [i, name, pin, "→" if name in DRIVE else "←"]
        for i, (name, pin) in enumerate(zip(DRIVE + READ, GPIO, strict=True), 4)
    ]
    if len(set(GPIO)) != len(GPIO) or set(GPIO) & {1, 2, 10, 11, 12, 13, 17, 18, 19, 20}:
        raise ValueError("Duplicate fixture GPIO")
    save_csv(
        dest / "fixture.csv",
        ["Сигнал", "DevKit GPIO", "L ONLY", "CHAIN", "BB830, через 1 кОм", "L"],
        (
            (n, p, d, "←" if n in ("AZ_OK", "SH_OK") else d, f"A{i}–E{i} / F{i}–J{i}", f"B{i}")
            for i, n, p, d in harness
        ),
    )
    save_csv(
        dest / "pads.csv",
        ["Модуль", "Отверстие", "Контакт", "Цепь"],
        ((b, h, ref, n) for b, data in boards.items() for h, (ref, n) in data["pins"].items()),
    )
    save_csv(
        dest / "continuity.csv",
        ["Модуль", "Цепь", "Точки одной цепи", "Факт"],
        (
            (b, n, " ".join(holes), "")
            for b, data in boards.items()
            for n, holes in data["nets"].items()
        ),
    )
    save_csv(
        dest / "schematic.csv",
        ["Код", "Значение F0", "Макет", "Примечание", "Условные выводы KiCad"],
        (
            (
                r,
                v,
                owned.get(r, "вне макеток"),
                REVIEW.get(r, "требует расчёта" if "TBD" in v else ""),
                " ".join(f"{i}={n}" for (ref, i), n in sorted(nodes.items()) if ref == r),
            )
            for r, v in values.items()
        ),
    )
    save_csv(
        dest / "parts.csv",
        ["Модуль", "Деталь", "Количество", "Обозначения"],
        (
            (b, v, k, ", ".join(r for r, value in data["values"].items() if value == v))
            for b, data in boards.items()
            for v, k in Counter(data["values"].values()).items()
        ),
    )
    with Path(__file__).with_name("acceptance.csv").open(encoding="utf-8") as source:
        header, *stages = csv.reader(source, delimiter=";")
    if any(len(row) != 3 for row in [header, *stages]):
        raise ValueError("Expected three columns in acceptance protocol")
    save_csv(
        dest / "protocol.csv",
        header + ["Результат", "Измерения и ссылки", "Дата", "Ревизия"],
        (row + ["Не проверено", "", "", ""] for row in stages),
    )
    template = Path(__file__).with_name("bench.html").read_text()
    payload = json.dumps(
        dict(boards=boards, harness=harness, count=steps, stages=stages), ensure_ascii=False
    )
    (dest / "index.html").write_text(
        template.replace("__FIXTURE__", payload.replace("<", r"\u003c"))
    )
    with ZipFile(path.parent / "DDW-F0-bench.zip", "w", ZIP_DEFLATED) as archive:
        for file in (
            "index.html",
            "pads.csv",
            "parts.csv",
            "continuity.csv",
            "fixture.csv",
            "protocol.csv",
            "schematic.csv",
        ):
            archive.write(dest / file, file)
        for file in (Path("docs/bench.md"), Path("examples/f0_logic.py"), path.with_suffix(".pdf")):
            archive.write(file, file.name)
    print(
        f"F0 bench: {len(owned)}/{len(values)} parts on perfboards, {len(nodes)} pins in XML, "
        f"{steps} simulated readings. No physical hardware tested."
    )


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
