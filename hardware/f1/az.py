"""Check the shared DDW phototransistor model at F1 and ESP32-S3 tolerance corners."""

import argparse
import re
import subprocess
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from check import netlist

BASE = Path(__file__).resolve().parent / "encoder.cir"


def run(xml):
    _, items = netlist(xml)
    for first, second in (("R65", "R67"), ("R66", "R68"), ("C22", "C23"), ("R809", "R810")):
        if items[first][0] != items[second][0]:
            raise ValueError(f"AZ channels differ at {first}/{second}")
    pull = float(items["R65"][0].split()[0]) * 1000
    series = float(items["R66"][0].split()[0]) * 1000
    capacitance = float(items["C22"][0].split()[0]) * 1e-9
    indicator_series = float(items["R809"][0].split()[0]) * 1000
    source = BASE.read_text()
    model = re.search(r"\.subckt wheel.*?^\.ends wheel", source, re.M | re.S)[0]
    model = (
        model.replace("pull=68k leak=0", "pull=68k leak=0 series=2.2k cpin=1n")
        .replace("Rseries gp wire 1010", "Rseries gp wire {series}")
        .replace("Cpin gp 0 1.1n", "Cpin gp 0 {cpin}")
    )
    stimulus = re.search(r"^Vphoto .*", source, re.M)[0]
    cases = list(
        product((3.0, 3.3, 3.6), (0.99, 1.01), (0.99, 1.01), (0.95, 1.05), (-5, 0, 5), (-50, 50))
    )
    deck = ["F1 AZ DDW", stimulus, model, ".tran 0.5u 7m"]
    for index, (rail, pull_tol, series_tol, cap_tol, leak, indicator_bias) in enumerate(cases):
        pin = f"gpio{index}"
        deck.extend(
            (
                f"Xaz{index} {pin} light wheel vdd={rail} pull={pull * pull_tol:g} "
                f"series={series * series_tol:g} cpin={capacitance * cap_tol:.5g} leak={leak}u",
                f"Rind{index} {pin} ind{index} {indicator_series:g}",
                f"Cind{index} ind{index} 0 20p",
                f"Iind{index} ind{index} 0 {indicator_bias}n",
                f".meas tran low{index} find v({pin}) at=3.95m",
                f".meas tran high{index} find v({pin}) at=6.95m",
                f".meas tran down{index} trig v(light) val=27.5 rise=1 "
                f"targ v({pin}) val={0.25 * rail:g} fall=1",
                f".meas tran up{index} trig v(light) val=27.5 fall=1 "
                f"targ v({pin}) val={0.75 * rail:g} rise=1",
            )
        )
    deck.append(".end")
    with TemporaryDirectory(prefix="f1-az-") as folder:
        circuit = Path(folder) / "az.cir"
        circuit.write_text("\n".join(deck) + "\n", encoding="utf-8")
        result = subprocess.run(
            ["ngspice", "-b", circuit], capture_output=True, text=True, timeout=20, check=True
        )
    measurements = {
        key: float(value)
        for key, value in re.findall(r"^(\w+\d+)\s+=\s*([-+.\deE]+)", result.stdout, re.M)
    }
    low_guards, high_guards, falling, rising = [], [], [], []
    for index, corner in enumerate(cases):
        rail = corner[0]
        low, high, down, up = (
            measurements[f"{key}{index}"] for key in ("low", "high", "down", "up")
        )
        if low > 0.25 * rail or high < 0.75 * rail or min(down, up) <= 0:
            raise ValueError(f"AZ {corner}: LOW {low:.3f} V, HIGH {high:.3f} V")
        low_guards.append(0.25 * rail - low)
        high_guards.append(high - 0.75 * rail)
        falling.append(down)
        rising.append(up)
    normal = [index for index, case in enumerate(cases) if case[0] == 3.3]
    print(
        f"AZ: {len(cases)} corners PASS; 50/5 µA, 2 nF cable, ±5 µA additional leakage, C0G ±5 %, comparators ±50 nA / 20 pF"
    )
    print(
        f"3.3 V: LOW <= {max(measurements[f'low{i}'] for i in normal):.3f} V, "
        f"HIGH >= {min(measurements[f'high{i}'] for i in normal):.3f} V"
    )
    print(
        f"min LOW/HIGH margin {min(low_guards):.3f}/{min(high_guards):.3f} V; "
        f"max fall/rise {max(falling) * 1000:.3f}/{max(rising) * 1000:.3f} ms"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path)
    run(parser.parse_args().xml)
