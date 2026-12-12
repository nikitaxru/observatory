"""Exercise the actual passive network via ngspice. Values in ohms, volts, seconds."""

import itertools
import subprocess
import tempfile
from pathlib import Path

# Model at NC throws of the isolated selector, B returns to analog ground.
# A stuck NO/NC or 12 V here is a wiring fault outside this model.
LOADS = {"short": [0.1], "locked": [196, 220, 250], "unlocked": [19000, 21000], "away": [1e9]}
WINDOWS = {"locked": (39, 100), "unlocked": (760, 865), "away": (890, 980)}


def simulate():
    jobs = []
    for name, loads in LOADS.items():
        for rl, ru, rd, leak in itertools.product(
            loads, [9900, 10100], [3861, 3939], [-1e-6, 1e-6]
        ):
            jobs.append((name, rl, ru, rd, leak))
    circuit = ["DDW probe corners", "Vs v 0 3.3"]
    for i, (_, rl, ru, rd, leak) in enumerate(jobs):
        circuit.extend(
            [
                f"Ru{i} v a{i} {ru}",
                f"Rd{i} a{i} 0 {rd}",
                f"Rl{i} a{i} 0 {rl}",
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
        lo, hi = WINDOWS.get(name, (-10, 10))
        print(f"{name:10s} {len(obs):2d} runs   {min(obs):7.2f} .. {max(obs):7.2f} mV")
        assert lo < min(obs) <= max(obs) < hi


if __name__ == "__main__":
    simulate()
