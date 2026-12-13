"""M2. Check the two motor paths and export the assembled bench from KiCad XML."""

import csv
import json
import shutil
import sys
from pathlib import Path

from examples import motors
from examples.f0_logic import DRIVE, M1_GPIO, READ
from hardware.logic import bom, node_map, schematic
from hardware.retrofit.bench import (
    board_document,
    boards_for,
    dip,
    export_maps,
    guide,
    placement,
    save_csv,
)

HERE = Path(__file__).parent
SIGNALS = DRIVE + READ


def check(root):
    parts = {row["Reference"]: row for row in bom(root)}
    if any(row["DNP"] for row in parts.values()):
        raise ValueError("M2 requires all components")
    checked = set()

    def expect(ref, pins, value=None):
        row = parts[ref]
        if row["Pin order"] != pins or (value is not None and row["Value"] != value):
            raise ValueError(f"M2 wiring or value: {ref}")
        checked.add(ref)

    expect("J1", "IN12 GND")
    expect("J2", "V33 V5 GND")
    expect("F1", "IN12 FUSED", "1 A DC")
    expect("S1", "FUSED STOP12", "STOP   NC")
    expect("S2", "STOP12 HELD", "HOLD   NO")
    expect("K0", "HELD GND HELD PULSE - -", "Finder 80.01   /   DI")
    expect("D1", "BUS PULSE", "1N5822")
    expect("S3", "V33 KEY", "KEY   NO")
    expect("S4", "V33 INDEX", "INDEX   NO")
    for j, (src, net) in enumerate((("PULSE", "SAFE"), ("M12", "MIRROR"), ("P12", "PROOF"))):
        expect(f"R{60 + 2 * j}", src + " " + net, "3k")
        expect(f"R{61 + 2 * j}", net + " GND", "1k")
    expect("K1", "STOP12 STOP12 STOP12 SH_LOAD SH_B K1_LO M12 P12 SH_P SH_N", "G7SA-3A1B   DC12")
    expect("U30", "COIL_EN " + "GND " * 7 + "STOP12 - - - - - - K1_LO", "ULN2003AN")
    expect("S5", "SH_P SH_L1", "OPEN   NC")
    expect("S6", "SH_L1 SH_L2", "CLOSE   NC")
    # Pin 1 is the cathode. The two limits must block opposite current directions.
    expect("D2", "SH_P SH_L1", "1N5819")
    expect("D3", "SH_L2 SH_L1", "1N5819")
    expect("M1", "AZ_LOAD AZ_B", "N20   12V   AZ")
    expect("M2", "SH_L2 SH_N", "N20   12V   SH")
    for i, a in enumerate(("AZ", "SH")):
        expect(f"F{2 + i}", f"BUS {a}_VIN", "T0.5 A DC")
        expect(
            f"G{i + 1}",
            f"{a}_VIN GND {a}_PWM DIR_Q - - {a}_A {a}_B {a}_3V {a}_OK {a}_VM -",
            "G2 18v17   /   md31c",
        )
        expect(f"C{1 + i}", a + "_VM GND", "470u 35V")
        expect(f"R{30 + i}", f"{a}_A {a}_S", "R100   1%   1W")
        expect(f"R{32 + i}", f"{a}_S {a}_LOAD", "39R   10W")
        expect(f"U{21 + 2 * i}", f"{a}_S GND GND - {a}_RAW V33 V33 {a}_A", "INA240A1D")
        expect(f"U{22 + 2 * i}", f"{a}_OK {a}_RAW {a}_HI GND {a}_RAW {a}_LO {a}_OK V5", "LM393N")
        for j, (pair, value) in enumerate(
            (
                ("V33 @HI", "10k"),
                ("@HI @LO", "10k"),
                ("@LO GND", "10k"),
                ("@3V @OK", "2k2"),
                ("@OK GND", "47k"),
                ("@RAW @I", "1k"),
            )
        ):
            expect(f"R{40 + i * 10 + j}", pair.replace("@", a + "_"), value)
        for j, net in enumerate((a + "_I", "V5", "V33")):
            expect(f"C{21 + i * 3 + j}", net + " GND", "100n")
    if motors.MV_PER_MA != 20 * 0.1 or not 0 < motors.TRIP_MA < 275:
        raise ValueError("Wrong M2 scale or software trip")
    expect("X1", " ".join(SIGNALS))
    expect("X2", " ".join("IO" + str(p) for p in M1_GPIO))
    expect("X3", "V33 GND AZ_I SH_I")
    if set(motors.OUTPUT) != {"SELECT", "DIR", "PWM", "ARM"} or set(motors.INPUT) & set(
        motors.OUTPUT
    ):
        raise ValueError("Unsafe drive map")
    if dict(zip(SIGNALS, M1_GPIO, strict=True)) != motors.INPUT | motors.OUTPUT:
        raise ValueError("M2 GPIO map")
    for j, (signal, pin) in enumerate(zip(SIGNALS, M1_GPIO, strict=True)):
        expect(f"R{101 + j}", f"IO{pin} {signal}", "1k" if signal in motors.OUTPUT else "22k")
    if checked != set(parts):
        raise ValueError("Unclassified components " + str(set(parts) - checked))
    return parts


def maps(boards, root, parts):
    # Reuse L unchanged. Keep LM393 and RC coordinates. Rebuild just the front ends.
    nodes = node_map(root)
    values = {ref: r["Value"] for ref, r in parts.items()}
    used = set(boards["L"]["parts"])
    for i, a in enumerate(("AZ", "SH")):
        _, holes, _ = placement(modular=True)[a]
        for j in (6, 7, 8):
            del holes[f"R{40 + 10 * i + j}"]
        holes[f"U{21 + 2 * i}"] = dip("E", 13, 8)
        holes[f"C{23 + 3 * i}"] = ["K11", "L11"]
        # Keep the lower threshold divider clear of the SOIC adapter.
        holes[f"R{42 + 10 * i}"] = ["I10", "L10"]
        ports = {
            "B1": "V33",
            "B2": "GND",
            "B3": "V5",
            "B6": a + "_A",
            "B7": a + "_S",
            "Y6": a + "_OK",
            "Y7": a + "_I",
            "Y8": a + "_3V",
        }
        boards[a] = board_document(a, 20, holes, ports, nodes, values, used)
    ctrl = {"U30": dip("E", 5, 16, 3)}
    for j in range(6):
        ctrl["R" + str(60 + j)] = [c + str(5 + j * 2) for c in "PS"]
    ports = {
        "B1": "STOP12",
        "B2": "GND",
        "B5": "COIL_EN",
        "B6": "K1_LO",
        "Y3": "PULSE",
        "Y5": "SAFE",
        "Y7": "M12",
        "Y9": "MIRROR",
        "Y11": "P12",
        "Y13": "PROOF",
    }
    boards["K"] = board_document("K", 20, ctrl, ports, nodes, values, used)
    return boards


def wiring(root, boards):
    groups = {}
    # Pin names for catalog modules, coordinates for the four wired perfboards.
    local = {ref for b in boards.values() for ref in b["parts"]}
    for net in root.findall("./nets/net"):
        name = net.get("name").split("/")[-1]
        if name.startswith("unconnected-"):
            continue
        ends = []
        for node in net.findall("node"):
            ref = node.get("ref")
            if ref in local or ref in ("X1", "X2", "X3"):
                continue
            pin = node.get("pinfunction", "").removesuffix("_" + node.get("pin"))
            if ref.startswith("R") and int(ref[1:]) >= 101:
                pin = node.get("pin")
            ends.append(ref + "." + (pin if pin and pin != "~" else node.get("pin")))
        groups[name] = ends
    for code, board in boards.items():
        for hole, net in board["ports"].items():
            groups[net].append(code + "." + hole)
    for pin in M1_GPIO:
        groups["IO" + str(pin)].append("GPIO" + str(pin))
    for net, pin in (("AZ_I", "GPIO1"), ("SH_I", "GPIO2"), ("GND", "ESP.GND")):
        groups[net].append(pin)
    for name, points in sorted(groups.items()):
        if points:
            if len(points) < 2:
                raise ValueError("Open M2 harness " + name)
            yield name, "  ↔  ".join(points), ""


def generate(base):
    dest = base / "motors"
    root = schematic((dest / "motors.xml").read_bytes(), "M2")
    f0 = schematic((base / "retrofit.xml").read_bytes(), "F0")
    m1 = schematic((base / "modules/modules.xml").read_bytes(), "M1")
    parts = check(root)
    boards = maps(boards_for(f0, m1), root, parts)
    export_maps(dest, boards)
    routes = list(wiring(root, boards))
    save_csv(dest / "wiring.csv", ["Цепь", "Объединить на стенде", "Факт"], routes)
    save_csv(
        dest / "schematic.csv",
        ["Узел M2", "Деталь", "Условные цепи KiCad"],
        ((r, p["Value"], p["Pin order"]) for r, p in parts.items()),
    )
    harness = [
        [
            j,
            signal,
            pin,
            "→" if signal in motors.OUTPUT else "←",
            "1k" if signal in motors.OUTPUT else "22k",
        ]
        for j, (signal, pin) in enumerate(zip(SIGNALS, M1_GPIO, strict=True), 4)
    ]
    save_csv(dest / "fixture.csv", ["Ряд B", "Цепь", "GPIO", "От ESP", "Ом"], harness)
    with (HERE / "motors.csv").open() as f:
        stages = list(csv.reader(f, delimiter=";"))
    if any(len(row) != 3 for row in stages):
        raise ValueError("Invalid M2 protocol")
    save_csv(
        dest / "protocol.csv",
        ["Узел", "Проверка", "Критерий", "Факт", "Ток, мА", "Наблюдение"],
        (r + ["Не проверено", "", ""] for r in stages),
    )
    data = json.dumps(
        dict(rev="M2", boards=boards, harness=harness, stages=stages, routes=routes),
        ensure_ascii=False,
    )
    template = (HERE / "bench.html").read_text()
    # Label the printed page as a powered jig even before JavaScript is loaded.
    template = template.replace(
        "Только логика и имитация сигналов.", "M2 · только настольные моторы 12 В."
    )
    template = template.replace(
        "Отключите DIRECT, мосты, катушки, пульт и двигатели.",
        "Проводку купола и пульт отключить. Проверьте STOP, K0 и оба балласта 39 Ом.",
    )
    template = template.replace("modules.pdf", "motors.pdf").replace("Схема M1", "Схема M2")
    template = template.replace("modules.html", "motors.html").replace("f0_logic.py", "motors.py")
    template = template.replace(
        "Стенд 3,3 В  /  без силового питания", "12 В  /  0,6 А  /  только N20"
    )

    (dest / "index.html").write_text(template.replace("__REV__", "M2").replace("__FIXTURE__", data))
    for title, page in (("Покупки", "purchase"), ("Моторы", "motors")):
        guide(dest, page, title, motors=True)
    shutil.copyfile("examples/motors.py", dest / "motors.py")
    shutil.copyfile("examples/bench_ports.py", dest / "bench_ports.py")
    print(f"M2: {len(parts)} checked symbols, {len(routes)} external nets. No hardware tested.")


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
