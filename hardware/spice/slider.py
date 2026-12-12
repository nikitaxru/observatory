"""Replay ngspice transients through the 10 ms virtual Pico loop, including K1."""

import csv
import subprocess
import tempfile
from bisect import bisect_left
from pathlib import Path

from sim.pico import replay

from .window import BIAS


def trace(net, edge_ms):
    """Probe voltage around one transition. Return the next simulated sample, holding the endpoints."""
    net = net + [
        ".control",
        f"tran 5u {edge_ms + 45}m {edge_ms - 5}m",
        "set wr_singlescale",
        "wrdata out v(probe)",
        "quit",
        ".endc",
        ".end",
        "",
    ]
    with tempfile.TemporaryDirectory() as d:
        Path(d, "dock.cir").write_text("\n".join(net))
        subprocess.run(["ngspice", "-b", "dock.cir"], cwd=d, check=True, stdout=subprocess.PIPE)
        times, values = zip(
            *(map(float, r.split()) for r in Path(d, "out").read_text().splitlines())
        )

    def mv(ms):
        i = min(len(times) - 1, bisect_left(times, (edge_ms + ms) / 1000))
        return 1000 * values[i]

    return mv


def waveform(bounce, locked):
    # Use exactly the same passive stage as the steady-state transition check.
    net = Path("hardware/spice/settle.cir").read_text().split(".tran")[0].splitlines()
    edges = "5m 0 5.001m 3"
    if bounce:
        edges += " 5.3m 3 5.301m 0 6m 0 6.001m 3 6.2m 3 6.201m 0 7m 0 7.001m 3"
    net = [
        line
        for line in net
        if not line.startswith(("Vposition", "Vlock", "Sindex", "Rshunt", "Rdsr"))
    ]
    net += [
        *BIAS,
        "Rguard sense a 20.15",
        "Rreturn b 0 20.15",
        "Sindex a slider pos 0 near",
        "RshuntB slider b 20k",
        "RdsrB reed b 220",
        f"Vposition pos 0 PWL(0 0 {edges} 50m 3)",
        f"Vlock latch 0 {3 if locked else 0}",
    ]
    mv = trace(net, 5)
    assert 890 < mv(-1) < 980
    assert (39 < mv(40) < 100) if locked else (760 < mv(40) < 865)
    return mv


def simulate():
    with Path("build/slider.csv").open("w") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["locked", "bounce", "adc_offset_ms", "first_mv", "k1_ms", "closed", "final_deg"]
        )
        for bounce in (False, True):
            for locked in (True, False):
                mv = waveform(bounce, locked)
                for n in range(100):
                    offset = n / 10
                    r = replay(mv, offset=offset)
                    assert r["started"] == locked and r["rearmed"] == locked, (
                        offset,
                        locked,
                        bounce,
                        r,
                    )
                    assert (r["relay_ms"] is not None) == locked and r["position"] == 1 - int(
                        locked
                    )
                    writer.writerow(
                        [
                            int(locked),
                            int(bounce),
                            offset,
                            round(mv(offset), 2),
                            r["relay_ms"],
                            int(not r["position"]),
                            r["angle"],
                        ]
                    )
                print(f"Slider locked={locked}, bounce={bounce}: 100 ADC phases passed")


if __name__ == "__main__":
    simulate()
