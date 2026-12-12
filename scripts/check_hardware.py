"""Check an isolated copy of the editable KiCad sources. No source regeneration."""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from factory.spec import CS_TEST_MV
from scripts.check_netlist import check, check_guard

OUT = Path("build").resolve()
PROJECT = Path("hardware")


def kicad_check(name, output, verify, *, export=None):
    cli = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli")
    if not cli:
        raise SystemExit("Set KICAD_CLI to the KiCad 10 executable or add kicad-cli to PATH.")
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as work:
        folder = Path(work)
        cad = shutil.copytree(
            PROJECT / name,
            folder / name,
            ignore=shutil.ignore_patterns("*.kicad_prl", "*-backups", "~*", "_autosave-*"),
        )
        config = folder / "config"
        config.mkdir()
        env = dict(os.environ, KICAD_CONFIG_HOME=str(config))

        def kc(*args):
            subprocess.run([cli, *args], cwd=cad, env=env, check=True)

        kc("version")
        kc("sch", "erc", "--exit-code-violations", "-o", output / "erc.txt", f"{name}.kicad_sch")
        kc(
            "pcb",
            "drc",
            "--schematic-parity",
            "--refill-zones",
            "--save-board",
            "--exit-code-violations",
            "-o",
            output / "drc.txt",
            f"{name}.kicad_pcb",
        )
        kc(
            "sch",
            "export",
            "netlist",
            "--format",
            "kicadxml",
            "-o",
            output / f"{name}.xml",
            f"{name}.kicad_sch",
        )
        verify(output / f"{name}.xml", output / "bom.csv")
        kc("pcb", "export", "ipcd356", "-o", output / f"{name}.d356", f"{name}.kicad_pcb")
        kc(
            "sch",
            "export",
            "pdf",
            "--exclude-pdf-property-popups",
            "--exclude-pdf-metadata",
            "-o",
            output / "schematic.pdf",
            f"{name}.kicad_sch",
        )
        for side, filename in (("F", "layout.pdf"), ("B", "fixture.pdf")):
            kc(
                "pcb",
                "export",
                "pdf",
                "--mode-single",
                *(["--mirror"] if side == "B" else []),
                "--scale",
                "0",
                "--black-and-white",
                "--layers",
                f"{side}.Mask,{side}.Silkscreen,Edge.Cuts",
                "-o",
                output / filename,
                f"{name}.kicad_pcb",
            )
        if export:
            export(kc, cad, name, output)


def check_trace(name, windows):
    """Reject a missing measurement, a failed SPICE invocation or a threshold violation."""
    with (OUT / f"{name}.txt").open("w") as log:
        subprocess.run(
            ["ngspice", "-b", f"hardware/spice/{name}.cir"],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    text = (OUT / f"{name}.txt").read_text()
    values = dict(re.findall(r"^(\w+)\s+=\s+([-+0-9.e]+)", text, re.M))
    for key, (lo, hi) in windows.items():
        if key not in values or not lo < float(values[key]) < hi:
            raise ValueError(f"{name}.{key}: {values.get(key)} outside ({lo}, {hi})")
    print(name, {key: values[key] for key in windows})


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required for the verification suite")
    kicad_check("station", OUT, check)
    kicad_check("guard", OUT / "guard", check_guard)
    check_trace(
        "power",
        {
            "active": (0, 0.8),
            "idle": (2, 3.1),
            "residual": (0, 0.1),
            "reset": (0, 0.2),
            "loss_1u": (0.002, 0.003),
            "loss_10u": (0.02, 0.03),
        },
    )
    low, high = (mv / 1000 for mv in CS_TEST_MV)
    check_trace(
        "current",
        {
            "active": (0.090, 0.092),
            "brake": (-0.001, 0.001),
            "offset_mv": (45, 46),
            "leakage": (0.010, 0.011),
            "discharge": (0, 0.0001),
            "jig_nom": (0.841, 0.843),
            "jig_min": (low + 0.015, 0.84),
            "jig_max": (0.84, high - 0.015),
            "jig_old": (0.60, low),
            "jig_missing": (high, 1.10),
        },
    )
    check_trace(
        "encoder",
        {
            "asserted": (0, 0.8),
            "released": (2, 3.5),
            "down": (0, 0.001),
            "up": (0, 0.001),
            # Leave at least 70 mV to either guaranteed input threshold.
            "jig_low": (0, 0.8 - 0.07),
            "jig_wrong": (2 + 0.07, 3.5),
            "prior_low": (2, 3.3),
        },
    )
    check_trace(
        "settle",
        {
            "away": (0.89, 0.98),
            "unlatched": (0.76, 0.865),
            "latched": (0.039, 0.100),
            "released": (0.76, 0.865),
            "offdock": (0.89, 0.98),
            "fall": (0, 0.005),
            "recover": (0, 0.005),
        },
    )
    check_trace(
        "hall", {"released": (2, 3.31), "asserted": (0, 0.8), "down": (0, 0.001), "up": (0, 0.001)}
    )
