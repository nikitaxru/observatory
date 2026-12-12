"""Is the stock passive probe also an endpoint channel? Compare only unpowered states."""

import csv
import subprocess
import tempfile
from pathlib import Path

from firmware.sensors import probe

SAMPLES = (20, 150, 500, 1000)
STATES = {"between": ("100meg", "100meg"), "open": ("0.2", "100meg"), "closed": ("100meg", "0.2")}


def run(temp, dsr, shunt, reverse):
    # Share the actual station R29-31/C10 and harness values with the slider simulation.
    front = Path("hardware/spice/settle.cir").read_text().split("Vposition")[0].splitlines()[1:]
    net = [
        "DDW passive plate test",
        f".temp {temp}",
        Path("hardware/spice/mod1.cir").read_text(),
        ".subckt station result plate pos",
    ]
    net += [line.replace("probe", "result") for line in front]
    net += [
        "Scontact sense plate pos 0 touch",
        ".ends station",
        "Vstep pos 0 pulse(0 3 5m 1u 1u 2 4)",
    ]
    for key, (op, cl) in STATES.items():
        net.append(f"X{key} {key} p{key} pos station")
        a, b = ("0", f"p{key}") if reverse else (f"p{key}", "0")
        net.append(f"Xload{key} {a} {b} relay dsr={shunt} op={op} cl={cl}")
    net += [".control", "set numdgt=12", "tran 100u 1.01"]
    for t in SAMPLES:
        for key in STATES:
            net.append(f"meas tran {key}{t} find v({key}) at={5 + t}m")
    net += ["quit", ".endc", ".end", ""]
    with tempfile.TemporaryDirectory() as d:
        Path(d, "mod.cir").write_text("\n".join(net))
        run = subprocess.run(
            ["ngspice", "-b", "mod.cir"], cwd=d, check=True, capture_output=True, text=True
        )
        data = {
            line.split()[0]: float(line.split()[2]) * 1000
            for line in run.stdout.splitlines()
            if len(line.split()) == 3
            and line.split()[1] == "="
            and line.split()[0].startswith(tuple(STATES))
        }
        if len(data) != len(STATES) * len(SAMPLES):
            raise ValueError((run.stdout[-400:], run.stderr[-400:]))
    for t in SAMPLES:
        vals = [data[key + str(t)] for key in STATES]
        codes = [probe(v) for v in vals]
        yield [temp, dsr, reverse, t, *vals, max(vals) - min(vals), *codes]


def simulate():
    rows = []
    for t in (-15, 25, 55):
        for name, r in (("locked200", "200"), ("locked220", "220"), ("unlocked", "10G")):
            for reverse in (0, 1):
                rows.extend(run(t, name, r, reverse))
    with Path("build/mod1.csv").open("w") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "temp_c",
                "dsr",
                "reversed",
                "elapsed_ms",
                "between_mv",
                "open_mv",
                "closed_mv",
                "spread_mv",
                "between_decode",
                "open_decode",
                "closed_decode",
            ]
        )
        w.writerows(rows)
    locked = [row for row in rows if row[1].startswith("locked")]
    unlocked = [row for row in rows if row[1] == "unlocked"]
    print(
        "MOD1 sampling sets",
        len(rows),
        "locked sets",
        len(locked),
        "max delta with DSR locked (mV)",
        max(r[7] for r in locked),
    )
    print("MOD1 DSR unlatched", sorted({v for row in unlocked for v in row[-3:]}))
    assert all(set(row[-3:]) == {"locked"} for row in locked)
    assert all("locked" not in row[-3:] for row in unlocked)
    assert all(row[7] < 3300 / 4096 for row in locked)


if __name__ == "__main__":
    simulate()
