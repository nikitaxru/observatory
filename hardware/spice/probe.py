"""Exercise the actual passive network via ngspice. Values in ohms, volts, seconds."""

import itertools
import re
import subprocess
import tempfile
from pathlib import Path

from factory.spec import RISE_US

from .window import BIAS

# Unloaded jig and enabled Guard C. Two 15 ohm resistors with 1% tolerance,
# and four PhotoMOS channels with up to 2.5 ohms per channel in series.
LOADS = {"short": [0.1], "locked": [196, 220, 250], "unlocked": [19000, 21000], "away": [1e9]}
EXTRA_OHMS = (0, 29.7, 40.3)
WINDOWS = {"locked": (39, 100), "unlocked": (760, 865), "away": (890, 980)}


def simulate():
    jobs = []
    for name, loads in LOADS.items():
        for rl, extra, ru, rd, leak in itertools.product(
            loads, EXTRA_OHMS, [9900, 10100], [3861, 3939], [-1e-6, 1e-6]
        ):
            jobs.append((name, rl, extra, ru, rd, leak))
    circuit = ["DDW probe corners", "Vs v 0 3.3", ".subckt monitor v a b", *BIAS, ".ends"]
    for i, (_, rl, extra, ru, rd, leak) in enumerate(jobs):
        if extra:
            circuit += [
                f"Rin{i} a{i} p{i} {extra / 2}",
                f"Rout{i} n{i} 0 {extra / 2}",
                f"Xmon{i} v p{i} n{i} monitor",
                f"Rl{i} p{i} n{i} {rl}",
            ]
        else:
            circuit.append(f"Rl{i} a{i} 0 {rl}")
        circuit.extend(
            [
                f"Ru{i} v a{i} {ru}",
                f"Rd{i} a{i} 0 {rd}",
                f"Rs{i} a{i} b{i} 4700",
                f"I{i} b{i} 0 {leak}",
                f"C{i} b{i} 0 100n",
            ]
        )
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "corners.cir"
        path.write_text(
            "\n".join(
                circuit
                + [
                    ".control",
                    "op",
                    "set wr_singlescale",
                    "wrdata out " + " ".join(f"v(b{i})" for i in range(len(jobs))),
                    "quit",
                    ".endc",
                    ".end",
                    "",
                ]
            )
        )
        subprocess.run(["ngspice", "-b", str(path)], cwd=d, check=True, stdout=subprocess.PIPE)
        values = [float(x) * 1000 for x in (Path(d) / "out").read_text().split()[1:]]
    assert len(values) == len(jobs)
    for name in LOADS:
        obs = [value for job, value in zip(jobs, values) if job[0] == name]
        lo, hi = WINDOWS.get(name, (-10, 25))
        print(f"{name:10s} {len(obs):2d} runs   {min(obs):7.2f} .. {max(obs):7.2f} mV")
        assert lo < min(obs) <= max(obs) < hi


def fixture_step():
    """Open the jig's 220 ohm contact. Independently measure the ADC crossings."""
    circuit = [
        "J8 fixture release",
        "Vdd v 0 3.3",
        "Vsync sync 0 pulse(3.3 0 100u 50n 50n 3m 6m)",
        ".model leg sw(ron=0.1 roff=1e12 vt=1.5 vh=0.1)",
    ]
    corners = list(itertools.product((0.99, 1.01), repeat=3))
    jobs = list(itertools.product(corners, (90, 110), (-1, 1)))
    for i, ((up, down, series), nf, leak) in enumerate(jobs):
        circuit += [
            f"Ru{i} v a{i} {10000 * up}",
            f"Rd{i} a{i} 0 {3900 * down}",
            f"Rs{i} a{i} b{i} {4700 * series}",
            f"I{i} b{i} 0 {leak}u",
            f"C{i} b{i} 0 {nf}n",
            f"Cwire{i} a{i} 0 2n",
            f"Rjig{i} a{i} leg{i} 220",
            f"S{i} leg{i} 0 sync 0 leg",
            f".meas tran rise{i} trig v(b{i}) val=0.3 rise=1 targ v(b{i}) val=0.65 rise=1",
        ]
    circuit += [".tran 1u 2m", ".end", ""]
    with tempfile.TemporaryDirectory() as d:
        path = Path(d, "release.cir")
        path.write_text("\n".join(circuit))
        run = subprocess.run(
            ["ngspice", "-b", path], cwd=d, check=True, capture_output=True, text=True
        )
    times = [float(t) * 1e6 for t in re.findall(r"^rise\d+\s+=\s+([0-9e.+-]+)", run.stdout, re.M)]
    assert len(times) == len(jobs), run.stderr
    lo, hi = RISE_US
    print(f"J8 release {len(times)} runs   {min(times):.1f} .. {max(times):.1f} us")
    assert lo + 75 < min(times) <= max(times) < hi - 75


if __name__ == "__main__":
    simulate()
    fixture_step()
