"""Generate isolated perfboard fixtures from the checked F0 netlist, never a PCB release."""

import csv
import json
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from string import ascii_uppercase
from zipfile import ZIP_DEFLATED, ZipFile

import markdown

from examples.f0_logic import DRIVE, GPIO, M1_GPIO, READ, check_adc, coupled, exercise
from hardware.logic import node_map, schematic, unpopulated
from hardware.retrofit.carrier import (
    CONTROL,
    check_clearance,
    check_pins,
    connectors,
    point,
)
from hardware.retrofit.carrier import GPIO as DEVICE_GPIO
from hardware.retrofit.check import check, gate_model

TITLES = {
    "K": "Реле и контроль",
    "L": "Блокировки",
    "AZ": "Ток вращения",
    "SH": "Ток заслонки",
    "RS": "AudioStar",
}
# Functional terminals only. Never use the abstract symbol pin numbers as connector numbers.
REVIEW = {
    "A1": "Аппаратный таймер, защёлка, взвод и управление Q0",
    "A2": "Тип и уровни полевых входов, обрывы и согласование",
    "A3": "ESP32-S3, W5500, USB, SERVICE и прошивка",
    "A4": "Адаптация Guard C к F0, DSR и задержка после снятия напряжения",
    "J1": "Ввод БП слева, J1 справа внизу. Проверить длину пары, DIRECT и полярность",
    "J2": "Проверить ALL STOP",
    "J4": "На модуле Ethernet",
    "J5": "На отладочной плате",
    "J6": "Внешняя колодка 4P4C с проверенной нумерацией",
    "J7": "Выход вращения",
    "J8": "Выход на пластины",
    "Q0": "Отключение питания мостов и контроль шины",
    "Q1": "Два силовых полюса, контроль включения и отключения",
    "PS1": "Регулятор, контроль питания и блокировка просадки",
    "SW1": "Местный взвод, отдельный от SERVICE",
    "R30": "Внешний шунт вращения",
    "R31": "Внешний шунт заслонки",
}


def verify_fixture(root, modular=False):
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
        # M1 biases a 10k / 10k divider via 51k. F0 injects mV into a gain-20 INA.
        delta = 1650 * 5 / (51 + 5) if modular else 20 * 3300 * 4.7 / (2200 + 4.7)
        values = [1650 + delta * ((mode == a + "+") - (mode == a + "-")) for a in ("AZ", "SH")]
        lo = 3300 * 10 / (10 + 1 + 10)
        az, sh = [int(lo < value < 3300 - lo) for value in values]
        check_adc(mode, values)
        coupled(lambda state: sample(dict(state, AZ_OK=az, SH_OK=sh)), mode == "ZERO")
    return count


def dip(column, row, count, pitch=6):
    """Pin 1 top left. Row spacing in holes on a 0.1 inch grid."""
    right = ascii_uppercase[ascii_uppercase.index(column) + pitch]
    return [f"{column}{r}" for r in range(row, row + count // 2)] + [
        f"{right}{r}" for r in reversed(range(row, row + count // 2))
    ]


def placement(modular=False):
    result = {}
    pitch, step, caps = (3, 10, ("HI", "ST")) if modular else (6, 10, ("KL", "VW"))
    for i in range(7):
        x = "EP"[i % 2]
        y = 4 + (i // 2) * step
        result[f"U{11 + i}"] = dip(x, y, 14, pitch)
        result[f"C{11 + i}"] = [c + str(y - 2) for c in caps[i % 2]]
    for i in range(12):
        result[f"R{10 + i}"] = [c + str(4 + 3 * step + i % 6) for c in ("PS", "UX")[i // 6]]
    boards = {
        "L": (
            40,
            result,
            {"B1": "V33", "B2": "GND", **{f"B{4 + i}": n for i, n in enumerate(DRIVE + READ)}},
        )
    }
    if not modular:
        ports = boards["L"][2]
        ports["B21"] = ports.pop("B1")
        ports["B22"] = ports.pop("B2")
        for i in range(6):
            result[f"R{16 + i}"] = [letter + str(34 + i) for letter in "TW"]
    for i, code in enumerate(("AZ", "SH")):
        if modular:
            parts = {
                f"U{22 + 2 * i}": dip("P", 6, 8, 3),
                f"C{22 + 3 * i}": ["S4", "T4"],
                f"C{21 + 3 * i}": ["U17", "V17"],
            }
            for j, pair in enumerate(
                (
                    "I5 L5",
                    "I8 L8",
                    "I11 L11",
                    "U6 X6",
                    "U9 X9",
                    "P17 S17",
                    "D5 G5",
                    "D8 G8",
                    "D11 G11",
                )
            ):
                parts[f"R{40 + 10 * i + j}"] = pair.split()
            boards[code] = (
                20,
                parts,
                {
                    "B1": "V33",
                    "B2": "GND",
                    "B3": "V5",
                    "B8": code + "_TEST",
                    "B6": code + "_SIM",
                    "B7": code + "_RAW",
                    "Y6": code + "_OK",
                    "Y7": code + "_I",
                },
            )
            continue
        # The two differential terminals are for millivolt injection or Kelvin sense only.
        first = "ROT_A" if not i else "Q1_A"
        pins = {
            "D14": "V33",
            "D15": "GND",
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
    if modular:
        return boards
    boards["RS"] = (
        16,
        {
            "U31": dip("O", 4, 16),
            "C31": ["L4", "L6"],
            "C32": ["L7", "L8"],
            "C33": ["J5", "J6"],
            "C34": ["L9", "L10"],
            "C35": ["U2", "V2"],
        },
        {
            "J12": "V33",
            "J13": "GND",
            "L12": "UART_TX",
            "L13": "UART_RX",
            "J9": "GND",
            "J10": "AS_TX",
            "J11": "AS_RX",
        },
    )
    return boards


DIP = {"SN74HCS08D": "SN74HC08N", "SN74HCS00D": "SN74HC00N", "SN74HCS74D": "74HC74N"}


def check_modules(root, layout):
    """Verify M1 against the tester, including the 5 V island and both collectors."""
    pins = node_map(root)
    values = {c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")}
    if unpopulated(root):
        raise ValueError("DNP on M1")

    def expect(ref, *names):
        actual = [pins[ref, i] for i in range(1, len(names) + 1)]
        if actual != list(names):
            raise ValueError(f"M1 {ref} {actual}")

    if set(M1_GPIO) & {35, 36, 37, 48}:
        raise ValueError("WeAct PSRAM or LED")
    for j, (name, gpio) in enumerate(zip(DRIVE + READ, M1_GPIO, strict=True)):
        r = f"R{101 + j}"
        net = pins["A3", gpio]
        expect(r, net, name)
        if (
            values[r] != "1k"
            or pins["X1", 4 + j] != name
            or sum(v == net for v in pins.values()) != 2
        ):
            raise ValueError(r)
    if any(pins["X1", int(h[1:])] != n for h, n in layout["L"][2].items()):
        raise ValueError("Logic header")
    for gpio, name in {
        1: "AZ_I",
        2: "SH_I",
        10: "CS",
        11: "MOSI",
        12: "SCK",
        13: "MISO",
        17: "TX",
        18: "RX",
        99: "GND",
    }.items():
        if pins["A3", gpio] != name:
            raise ValueError(f"IO{gpio}")
    for ref, expected in {
        "A3": "WeAct N8R8",
        "A5": "W5500 + RESET",
        "A6": "MAX3232",
        "J6": "4P4C",
    }.items():
        if values[ref] != expected:
            raise ValueError(ref)
    expect("A5", "CS", "MOSI", "SCK", "MISO", "V33", "GND")
    expect("A6", "TX", "RX", "V33", "GND", "AS_TX", "AS_RX")
    expect("J9", "V33", "GND", "V5")
    if not pins["J6", 2].startswith("unconnected-"):
        raise ValueError("J6.2")
    expect("J6", "GND", pins["J6", 2], "AS_TX", "AS_RX")
    for i, axis in enumerate(("AZ", "SH")):
        expect(f"X{2 + i}", *layout[axis][2].values())
        u = f"U{22 + 2 * i}"
        ok, raw, hi, lo, adc, sim, test = (
            axis + "_" + n for n in ("OK", "RAW", "HI", "LO", "I", "SIM", "TEST")
        )
        expect(u, ok, raw, hi, "GND", raw, lo, ok, "V5")
        if values[u] != "LM393N":
            raise ValueError(u)
        for j, (val, a, b) in enumerate(
            (
                ("10k", "V33", hi),
                ("1k", hi, lo),
                ("10k", lo, "GND"),
                ("2k2", "V33", ok),
                ("47k", ok, "GND"),
                ("1k", raw, adc),
                ("10k", "V33", sim),
                ("10k", sim, "GND"),
                ("51k", sim, test),
            )
        ):
            r = f"R{40 + 10 * i + j}"
            expect(r, a, b)
            if values[r] != val:
                raise ValueError(r)
        for j, name in enumerate((adc, "V5")):
            c = f"C{21 + 3 * i + j}"
            expect(c, name, "GND")
            if values[c] != "100n":
                raise ValueError(c)
    if {key for key, v in pins.items() if v == "V5"} != {
        ("J9", 3),
        ("X2", 3),
        ("X3", 3),
        ("U22", 8),
        ("U24", 8),
        ("C22", 1),
        ("C25", 1),
    }:
        raise ValueError("5 V escaped comparator supply")


def board_document(code, height, parts, ports, nodes, values, used):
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
        raise ValueError(f"Check interconnects {code}: {(nets & external) ^ set(ports.values())}")
    return dict(
        title=TITLES[code],
        rows=height,
        parts=parts,
        pins=pins,
        nets=groups,
        ports=ports,
        values={r: values[r] for r in parts},
    )


def boards_for(root, modules=None):
    doc = {}
    used = set()
    layout = placement(modules is not None)
    if modules is not None:
        check_modules(modules, layout)
    for code, (height, parts, ports) in layout.items():
        source = root if modules is None or code == "L" else modules
        nodes = node_map(source)
        values = {c.get("ref"): c.findtext("value") for c in source.findall("./components/comp")}
        if modules is not None and code == "L":
            for ref in parts:
                if ref.startswith("U"):
                    values[ref] = DIP[values[ref]]
        doc[code] = board_document(code, height, parts, ports, nodes, values, used)
    source = root if modules is None else modules
    values = {c.get("ref"): c.findtext("value") for c in source.findall("./components/comp")}
    if modules is None and used | set(REVIEW) | {r for r, v in values.items() if "TBD" in v} != set(
        values
    ):
        raise ValueError("Unclassified parts in F0")
    if modules is not None and set(values) != (
        (used - set(layout["L"][1]))
        | {"A3", "A5", "A6", "J6", "J9", "X1", "X2", "X3"}
        | {f"R{i}" for i in range(101, 117)}
    ):
        raise ValueError("Unclassified parts in M1")
    return doc


def save_csv(dest, header, rows):
    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)


def export_maps(dest, boards):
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
        dest / "parts.csv",
        ["Модуль", "Деталь", "Количество", "Обозначения"],
        (
            (b, v, k, ", ".join(r for r, value in data["values"].items() if value == v))
            for b, data in boards.items()
            for v, k in Counter(data["values"].values()).items()
        ),
    )


def guide(dest, name, title, motors=False):
    """Render the same sources used in Git, with links local to the unpacked kit."""
    source = Path("docs", name + ".md")
    html = markdown.markdown(source.read_text(), extensions=["tables", "fenced_code"])
    for page in ("modules", "purchase", "motors"):
        html = html.replace(f'href="{page}.md"', f'href="{page}.html"')
    template = Path(__file__).with_name("guide.html").read_text()
    if motors:
        template = template.replace("DDW · M1", "DDW · M2").replace("modules.", "motors.")
        html = html.replace('href="modules.html"', 'href="../modules/modules.html"')
    target = dest / (name + ".html")
    target.write_text(template.replace("__TITLE__", title).replace("__CONTENT__", html))
    return target


def generate(path, root, modules=None):
    modular = modules is not None
    rev = "M1" if modular else "F0"
    gpio = M1_GPIO if modular else GPIO
    boards = boards_for(root, modules)
    steps = verify_fixture(root, modular)
    circuit = modules if modular else root
    nodes = node_map(circuit)
    values = {c.get("ref"): c.findtext("value") for c in circuit.findall("./components/comp")}
    if modular:
        # Include the reused L block, with the actual stand part numbers.
        logic = boards["L"]["values"]
        nodes.update({key: n for key, n in node_map(root).items() if key[0] in logic})
        values.update(logic)
    owned = {r: b for b, d in boards.items() for r in d["parts"]}
    dest = path.parent / ("modules" if modular else "bench")
    dest.mkdir(exist_ok=True)
    if not modular:
        check_clearance(boards)
        save_csv(
            dest / "connectors.csv",
            ["Модуль", "Группа", "Позиция", "Цепь", "X, мм", "Y, мм"],
            connectors(nodes),
        )
        check_pins([nodes["A3", i] for i in range(1, 25)])
        save_csv(
            dest / "carrier.csv",
            ["Зона", "Точка", "Вывод", "Цепь", "X, мм", "Y, мм", "Слой"],
            (
                (z, h, ref, net, *point(z, h), "CTRL" if z == "RS" else "BASE")
                for z, d in boards.items()
                for h, (ref, net) in d["pins"].items()
            ),
        )
        save_csv(
            dest / "control.csv",
            ["Цепь", "GPIO устройства", "CTRL 2×16"],
            (
                (
                    net,
                    DEVICE_GPIO.get(net, ""),
                    " ".join(str(i) for i, s in enumerate(CONTROL, 1) if net == s),
                )
                for net in dict.fromkeys((*CONTROL, *DEVICE_GPIO))
            ),
        )
    harness = [
        [i, name, pin, "→" if name in DRIVE else "←"]
        for i, (name, pin) in enumerate(zip(DRIVE + READ, gpio, strict=True), 4)
    ]
    if len(set(gpio)) != len(gpio) or set(gpio) & {1, 2, 10, 11, 12, 13, 17, 18, 19, 20}:
        raise ValueError("Duplicate fixture GPIO")
    if modular:
        save_csv(
            dest / "fixture.csv",
            ["Сигнал", "DevKit GPIO", "L ONLY", "CHAIN", "BB830, через 1 кОм", "L"],
            (
                (n, p, d, "←" if n in ("AZ_OK", "SH_OK") else d, f"A{i}–E{i} / F{i}–J{i}", f"B{i}")
                for i, n, p, d in harness
            ),
        )
    export_maps(dest, boards)
    save_csv(
        dest / "schematic.csv",
        ["Код", "Значение " + rev, "Макет", "Примечание", "Условные выводы KiCad"],
        (
            (
                r,
                v,
                owned.get(r, "вне макеток"),
                "Условные номера, см. modules.html"
                if modular
                else REVIEW.get(r, "требует расчёта" if "TBD" in v else ""),
                " ".join(f"{i}={n}" for (ref, i), n in sorted(nodes.items()) if ref == r),
            )
            for r, v in values.items()
        ),
    )
    with Path(__file__).with_name("acceptance.csv").open(encoding="utf-8") as source:
        header, *stages = csv.reader(source, delimiter=";")
    if modular:
        stages = [row for row in stages if row[0] == "Макетки"]
        stages[0][2] = (
            "V33 и GND проверены. V5 приходит только на LM393N и их развязку. Нет обратной подпитки."
        )
    else:
        stages = [row for row in stages if row[0] != "Макетки"]
    if any(len(row) != 3 for row in [header, *stages]):
        raise ValueError("Expected three columns in acceptance protocol")
    save_csv(
        dest / "protocol.csv",
        header + ["Результат", "Измерения и ссылки", "Дата", "Ревизия"],
        (row + ["Не проверено", "", "", ""] for row in stages),
    )
    template = Path(__file__).with_name("bench.html").read_text()
    payload = json.dumps(
        dict(
            boards=boards,
            harness=harness if modular else [],
            count=steps,
            stages=stages,
            rev=rev,
            product=DEVICE_GPIO if not modular else {},
        ),
        ensure_ascii=False,
    )
    (dest / "index.html").write_text(
        template.replace("__REV__", rev).replace("__FIXTURE__", payload.replace("<", r"\u003c"))
    )
    if modular:
        for name in ("f0_logic.py", "bench_ports.py"):
            shutil.copyfile(Path("examples", name), dest / name)
        guide(dest, "modules", "Инструкция")
        guide(dest, "purchase", "Покупки")
    else:
        shutil.copyfile("docs/bench.md", dest / "bench.md")
    print(
        f"{rev} bench: {len(owned)} parts on perfboards, {len(nodes)} pins in XML, "
        f"{steps} simulated readings. No physical hardware tested."
    )


def package(base):
    """Optional export. Do not include local logs or previously exported archives."""
    common = "index.html parts.csv pads.csv continuity.csv protocol.csv schematic.csv"
    extra = {
        "bench": "carrier.csv connectors.csv control.csv bench.md",
        "modules": "fixture.csv bench_ports.py f0_logic.py modules.pdf modules.html purchase.html",
        "motors": "fixture.csv bench_ports.py motors.py motors.pdf motors.html purchase.html wiring.csv",
    }
    with ZipFile(base / "DDW-bench.zip", "w", ZIP_DEFLATED) as archive:
        archive.write(base / "retrofit.pdf", "retrofit.pdf")
        for folder, names in extra.items():
            for name in (common + " " + names).split():
                archive.write(base / folder / name, folder + "/" + name)
        for folder, library in (("modules", "M1"), ("motors", "M2")):
            for name in (
                folder + ".kicad_pro",
                folder + ".kicad_sch",
                library + ".kicad_sym",
                "sym-lib-table",
            ):
                archive.write(Path(__file__).parent / folder / name, "kicad/" + folder + "/" + name)


if __name__ == "__main__":
    if sys.argv[1] == "--zip":
        package(Path(sys.argv[2]))
        sys.exit(0)
    path = Path(sys.argv[1])
    check(path)
    root = schematic(path.read_bytes(), "F0")
    generate(path, root)
    if "--legacy" in sys.argv:
        generate(path, root, schematic((path.parent / "modules/modules.xml").read_bytes(), "M1"))
