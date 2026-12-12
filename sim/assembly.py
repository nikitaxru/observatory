"""Connect the two service firmwares to virtual pins and the exported gate network."""

import csv
import io
import math
from functools import lru_cache
from itertools import combinations, product
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

from factory import copper, inspection
from factory.dut import Device
from factory.jig import Fixture
from factory.runner import Link, check, check_cold
from factory.service import Protocol
from factory.spec import INPUTS, OUTPUTS
from hardware.logic import GateNetwork, resistance, unpopulated
from hardware.spice.window import BLEED, LADDER, NOMINAL, bias, common_thresholds, thresholds


@lru_cache
def network():
    return GateNetwork(ElementTree.parse("build/station.xml"))


class ServicePort:
    """Transport the same framed bytes as the two serial ports on the bench."""

    def __init__(self, device, uid):
        self.protocol = Protocol(device, uid)

    def write(self, data):
        self.reply = self.protocol.receive(data)

    def readline(self, limit):
        return self.reply[:limit]


class Bench:
    def __init__(self, fault=None, logic=None):
        self.fault = fault or {}
        self.logic = logic or network()
        self.us = 0
        self.level = {}
        self.irq = {}
        self.usb = True
        self.released_at = None
        self.dut = Device(self.machine("dut"), self)
        self.jig = Fixture(self.machine("jig"), self)

    def links(self):
        return (
            Link(ServicePort(self.dut, "0" * 16), self.dut.role),
            Link(ServicePort(self.jig, "1" * 16), self.jig.role),
        )

    def accept(self, report):
        self.usb = False
        if check_cold(self.links()[1], report):
            self.usb = True
            check(*self.links(), report)
        return report

    def sleep_ms(self, delay):
        self.us += delay * 1000

    def ticks_us(self):
        return self.us

    @staticmethod
    def ticks_diff(a, b):
        return a - b

    def input(self, bit):
        bridge = self.fault.get("bridge")
        if bridge and bit in bridge[:2]:
            # Two digital resolutions of a solder bridge. Analog contention
            # and the resistance of a real joint need a separate ICT test.
            a, b, dominant = bridge
            return (min if dominant == 0 else max)(self.level_at(a), self.level_at(b))
        swap = self.fault.get("swap", ())
        source = sum(swap) - bit if bit in swap else bit
        return self.fault.get("input", {}).get(bit, self.level_at(source))

    def level_at(self, pin):
        level = self.level.get(("jig", pin), int(pin in (0, 1, 8, 9)))
        if pin in (0, 1) and not level:
            # 8.87k jig load + 1k series on the board. Corner cases in encoder.cir.
            pull = self.fault.get("encoder_pull", {}).get(pin, 68000)
            load = 8870 + 1000
            volts = 3.3 * load / (load + pull)
            if 0.8 < volts < 2:
                raise ValueError("ambiguous encoder level")
            return int(volts >= 2)
        return level

    def powered(self):
        return self.fault.get("switch", self.level.get(("jig", 13), 0))

    def rails(self):
        # Approximate steady voltages in mV. IR sees R1 and the jig's 20k divider.
        # USB can support VSYS independently of the diode on the station.
        v5 = 5000 * self.powered()
        drop = self.fault.get("d1_drop", 700)
        vsys = max(4700 if self.usb else 0, v5 - drop)
        if drop == 0:
            v5 = vsys
        return (v5 * 20000 / 20220, 3300 if vsys else 0, vsys)

    def read(self, side, pin):
        if side == "dut":
            if pin < 12:
                return self.input(pin)
            if pin == 13:
                return self.fault.get("absent", 0)
            if pin == 15:
                return self.fault.get("j1_lost", 1 - self.powered())
        elif pin == 14:
            return self.level.get(("dut", 14), 0)
        elif pin in (12, 15, 16, 17, 18):
            if not self.usb and not self.rails()[1]:
                return 0
            inputs = sum(self.input(i) << i for i in range(12))
            drive = sum(self.level["dut", 16 + i] << i for i in range(4))
            outputs = self.logic.outputs(inputs, drive, self.fault.get("stuck"))
            bit = (12, 15, 16, 17, 18).index(pin)
            return self.fault.get("output", {}).get(bit, (outputs >> bit) & 1)
        return self.level.get((side, pin), 0)

    def mv(self, side, pin):
        if side == "jig":
            nominal = self.rails()[pin - 26] / 2
            return self.fault.get("rails", {}).get(pin, nominal)
        if pin in self.fault.get("adc", {}):
            return self.fault["adc"][pin]
        if pin == 28:
            # Nominal DC solution for 10k / 3k9 and one shunt to ground.
            load = (
                220 if ("jig", 21) in self.level else 20000 if ("jig", 22) in self.level else None
            )
            final = 3300 / (1 + 10000 / 3900 + (10000 / load if load else 0))
            if self.released_at is None or load:
                return final
            resistance = self.fault.get("r31", 4700) + 1 / (1 / 10000 + 1 / 3900)
            tau_us = resistance * self.fault.get("c10_nf", 100) / 1000
            initial = 3300 / (1 + 10000 / 3900 + 10000 / 220)
            return final - (final - initial) * math.exp(-(self.us - self.released_at) / tau_us)
        channel = (53 - pin if self.fault.get("cross_cs") else pin) - 26
        # The jig divider drives a series resistor and a pulldown on the DUT.
        source = self.level["jig", 19 + channel] * 3300 * 2200 / 6900
        parts = self.fault.get("ohms", {})
        series = parts.get(f"R{27 + channel}", 1000)
        pull = parts.get(f"R{36 + channel}", 10000)
        return source * pull / (4700 * 2200 / 6900 + series + pull)

    def machine(self, side):
        bench = self

        class Pin:
            IN, OUT, PULL_UP, PULL_DOWN, IRQ_RISING, IRQ_FALLING = 0, 1, 2, 3, 4, 8
            OPEN_DRAIN = 9

            def __init__(self, n, mode=0, pull=None, value=None):
                self.n = n
                self.init(mode, pull, value)

            def init(self, mode, pull=None, value=None):
                self.mode = mode
                if mode == self.IN:
                    bench.level.pop((side, self.n), None)
                else:
                    self(value)

            def __call__(self, value=None):
                if value is None:
                    return bench.read(side, self.n)
                if self.mode == self.OPEN_DRAIN and value:
                    bench.level.pop((side, self.n), None)
                    if side == "jig" and self.n == 21:
                        bench.released_at = bench.us
                    return
                old = bench.level.get((side, self.n), 0)
                bench.level[side, self.n] = value
                if side == "jig" and self.n == 13 and old and not value and not bench.powered():
                    bench.irq["dut", 15](bench.dut.j1_lost)
                if (
                    side == "dut"
                    and self.n == 14
                    and old != value
                    and not bench.fault.get("no_strobe")
                ):
                    bench.irq["jig", 14](bench.jig.strobe)

            def irq(self, callback, **_):
                bench.irq[side, self.n] = callback

        class ADC:
            def __init__(self, pin):
                self.n = pin.n

            def read_u16(self):
                bench.us += 10
                return round(65535 * bench.mv(side, self.n) / 3300)

        return SimpleNamespace(Pin=Pin, ADC=ADC, disable_irq=lambda: 0, enable_irq=lambda _: None)


def faults():
    for nf in (0.01, 1, 10, 47, 220, 1000):
        yield f"C10 {nf} nF", {"c10_nf": nf}
    for ohms in (0, 1000, 10000):
        yield f"R31 {ohms} ohm", {"r31": ohms}
    for drop, failure in ((5000, "open"), (0, "short"), (1400, "excessive drop")):
        yield "D1 " + failure, {"d1_drop": drop}
    for state in (0, 1):
        yield f"U1.20 J1_LOST stuck {state}", {"j1_lost": state}
        yield f"J1 supply switch stuck {state}", {"switch": state}
    for ref in ("R27", "R28", "R36", "R37"):
        yield f"{ref} open", {"ohms": {ref: 1e12}}
        yield f"{ref} 4k7", {"ohms": {ref: 4700}}
    for pin, ref in enumerate(("R3", "R5")):
        yield f"{ref} 4k7 instead of 68k", {"encoder_pull": {pin: 4700}}
    for label, names in (("input", INPUTS), ("output", OUTPUTS)):
        for bit, value in product(range(len(names)), range(2)):
            yield f"{names[bit]} stuck {value}", {label: {bit: value}}
    for first, second in combinations(range(12), 2):
        yield f"{INPUTS[first]} / {INPUTS[second]} swapped", {"swap": (first, second)}
        for dominant in (0, 1):
            name = f"{INPUTS[first]} + {INPUTS[second]} bridged, {dominant} dominant"
            yield name, {"bridge": (first, second, dominant)}
    nets = ["ARM", "DIR", "SELECT", "PWM"] + [g[2] for g in network().gates]
    for name, value in product(nets, range(2)):
        yield f"{name} forced {value}", {"stuck": {name: value}}
    for pin, mv in product((26, 27, 28), (0, 3300)):
        yield f"GP{pin} stuck {mv} mV", {"adc": {pin: mv}}
    yield "CS swapped", {"cross_cs": True}
    for pin in (26, 27, 28):
        yield f"fixture ADC{pin - 26} supply lost", {"rails": {pin: 0}}


def sweep():
    rows = []
    for name, fault in faults():
        result = Bench(fault).accept({"rows": []})
        phase = "supply" if "power" in result else "J1 standalone"
        if result["rows"]:
            phase = result["rows"][-1]["vector"]["name"]
        rows.append([name, result["result"], phase, ", ".join(result["errors"])])
    path = Path("build/factory/faults.csv")
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["Injected fault", "Verdict", "First failing vector", "Indications"])
        writer.writerows(rows)
    missing = [name for name, verdict, *_ in rows if verdict != "FAIL"]
    if missing:
        raise RuntimeError(f"undetected or incomplete: {missing}")
    print(f"SIMULATION: detected {len(rows)} of {len(rows)} modeled assembly faults")


def check_leads(board):
    """One disconnected component lead at a time, with no parallel conduction."""
    nodes = board.nodes
    omitted = unpopulated(board.root)
    pairs = board.pairs("joints")
    groups = {}
    for (ref, pin), net in nodes.items():
        if ref not in omitted:
            groups.setdefault(net, []).append(f"{ref}.{pin}")
    spare = {net for (ref, _), net in nodes.items() if ref in omitted}
    isolated = [pins[0] for net, pins in groups.items() if len(pins) == 1 and net not in spare]
    points = [pin for pins in groups.values() for pin in pins if pin not in isolated]
    with (board.folder / "joints.csv").open(newline="") as file:
        reader = csv.reader(file)
        header, *rows = reader
    for lifted in [None, *points]:
        measures = io.StringIO()
        writer = csv.writer(measures)
        writer.writerow(header)
        for a, b, x, y, *_ in rows:
            writer.writerow([a, b, x, y, "SIMULATION", 1e8 if lifted in (a, b) else 0.1])
        measures.seek(0)
        result = copper.validate(pairs, measures, "SIMULATION", 1.0, None)
        if result["result"] != ("FAIL" if lifted else "PASS"):
            raise RuntimeError(f"unexpected verdict for disconnected lead {lifted}")
    info = f", no separate pad for {', '.join(sorted(isolated))}" if isolated else ""
    print(f"SIMULATION: detected {len(points)} individual disconnected leads{info}")
    check_bridges(board, isolated)
    if not board.all_nets:
        check_bridges(copper.Artwork(all_nets=True), isolated)


def check_bridges(board, isolated):
    """A short collapses resistance between the same two nets at all locations."""
    nodes = board.nodes
    pairs = board.pairs("bridges")
    if set(isolated) - {pin for pads in pairs for pin in pads}:
        raise RuntimeError("isolated pin missing from neighbor plan")
    with board.template("bridges").open(newline="") as file:
        header, *rows = csv.reader(file)
    nets = {tuple(sorted(names)) for names in pairs.values()}
    required = (
        set(nodes.values()) if board.all_nets else {"V5", "GND", "V33", "VSYS", nodes["U1", 40]}
    )
    if not set(combinations(sorted(required), 2)) <= nets:
        raise RuntimeError("untested net pair")
    for short in [None, *sorted(nets)]:
        measures = io.StringIO()
        writer = csv.writer(measures)
        writer.writerow(header)
        for a, b, x, y, *_ in rows:
            value = "0.1" if tuple(sorted((x, y))) == short else ">100"
            writer.writerow([a, b, x, y, "SIMULATION", value])
        measures.seek(0)
        result = copper.validate(pairs, measures, "SIMULATION", None, 1.0, bridges=True)
        if result["result"] != ("FAIL" if short else "PASS"):
            raise RuntimeError(f"unexpected verdict for solder bridge {short}")
    print(f"SIMULATION: detected {len(nets)} distinct net shorts across {len(pairs)} pad pairs")


def guard_contact(state, a, b, fault):
    """mV across the floating fixture, including each direct contact test."""
    switches = {"U1": state in ("00", "01"), "U2": state == "01"}
    direct = a.startswith("U")
    channel = ("1" if a[-1] == "8" else "2") if direct else a[-1]
    if fault and fault[0] == "Q2":
        if fault[2] == "open":
            switches = {"U1": False, "U2": False}
        elif state == "11":
            switches["U2"] = True
    elif fault and fault[1] == channel:
        switches[fault[0]] = fault[2] == "short"
    path = a[:2] != b[:2] and a[-1] == b[-1] and all(switches.values())
    if direct:
        path = switches[a[:2]]
    ohms = (0.83 if direct else 15 + 2 * 0.83) if path else 1e7
    return 1000 * ohms / (1000 + ohms)


def guard_readings(template, fault):
    trips = dict(zip(("negative", "positive"), thresholds(NOMINAL, 3.3, 0, 0)))
    trips.update(zip(("common_low", "common_high"), common_thresholds(NOMINAL, LADDER, 3.3, 0)))
    loads = list(map(resistance, BLEED))
    failed_input = None
    if fault:
        ref, channel, mode = fault
        if ref.startswith("R"):
            loads[int(ref[1:]) - 23] = 1e10 if mode == "open" else 0.1
        if ref in ("U3", "U5"):
            failed_input = channel
    for item in template:
        row = dict(item, Serial="SIM", Visual="OK", Observed=item["Expected"])
        kind, *args = item["Reference"].split("/")
        if kind in ("trip", "delay") and args[0] == failed_input:
            row.update(Observed="no_edge", Measured="")
        elif kind == "led":
            gated = args[0] in ("zero", failed_input)
            if fault and fault[0] == "Q2":
                gated = fault[2] == "short"
            row["Measured"] = "2050" if gated else "0"
        elif kind == "bias":
            row["Measured"] = str(1000 * bias(args[0], loads))
        elif kind == "trip":
            row["Measured"] = str(1000 * trips[args[0]])
        elif kind == "delay":
            row["Measured"] = "210"
        elif item["Unit"] == "mV":
            row["Measured"] = str(guard_contact(kind, *args, fault))
        elif item["Unit"]:
            row["Measured"] = str((float(row["Min"]) + float(row["Max"])) / 2)
        yield row


def check_guard():
    """Apply idealized meter readings to the same Guard C form as a technician."""
    board = copper.Artwork(guard=True)
    check_leads(board)
    expected = inspection.manifest(board)
    with Path("build/guard/inspection.csv").open(newline="") as file:
        template = list(csv.DictReader(file))
    assert len(template) == len(expected) == 108
    faults = list(product(("U1", "U2"), ("1", "2"), ("open", "short")))
    faults += [("Q2", "", mode) for mode in ("open", "short")]
    faults += [(f"R{i}", "", mode) for i in range(23, 27) for mode in ("open", "short")]
    faults += [("U3", sign, "open") for sign in ("negative", "positive")]
    faults += [("U5", sign, "open") for sign in ("common_low", "common_high")]
    with Path("build/guard/faults.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["Component", "Channel", "Fault", "First indication"])
        for fault in [None, *faults]:
            rows = guard_readings(template, fault)
            errors, defects = inspection.validate(expected, rows, "SIM")
            if errors or bool(defects) != bool(fault):
                raise RuntimeError((fault, errors, defects))
            if fault:
                writer.writerow([*fault, defects[0]])
    print(f"SIMULATION: Guard C detected {len(faults)} modeled component faults")


if __name__ == "__main__":
    sweep()
    check_leads(copper.Artwork())
    check_guard()
