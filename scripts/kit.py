"""Collect reviewed outputs without distributing working copies, logs or site settings."""

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .fabricate import BOARDS, DEST, OUT, require


def bundle(target, sources):
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        for name, path in sorted(sources.items()):
            require(path.stat().st_size, f"empty file: {path}")
            archive.write(path, name)
    with ZipFile(target) as archive:
        require(archive.testzip() is None, f"corrupt archive: {target}")
    print(target, target.stat().st_size, "bytes")


def main():
    breadboard = DEST / "Breadboard.zip"
    bundle(
        breadboard,
        {
            "breadboard.html": Path("docs/breadboard.html"),
            "breadboard.py": Path("examples/breadboard.py"),
        },
    )
    files = {
        "README.md": Path("docs/fabrication.md"),
        "comparison.md": Path("docs/comparison.md"),
        "boards.html": DEST / "boards.html",
        breadboard.name: breadboard,
    }
    for name, (rev, _, layers, _, _) in BOARDS.items():
        label = f"{name.title()}-{rev}"
        order = DEST / f"{label}-bare-{layers}L.zip"
        summary = json.loads((DEST / name / "checks.json").read_text())
        require(hashlib.sha256(order.read_bytes()).hexdigest() == summary["sha256"], order)
        files[order.name] = order
        for suffix in (".step", ".glb", "-3D.png", "-top.png", "-back.png"):
            files[label + suffix] = DEST / (label + suffix)
        for document in (
            "schematic.pdf",
            "fit.pdf",
            "fixture.pdf",
            "layout.pdf",
            "bom.csv",
            "drill.txt",
            "erc.txt",
            "drc.txt",
            "checks.json",
            f"{name}.d356",
        ):
            files[f"{name}/{document}"] = DEST / name / document
    bundle(OUT / "DDW-prototypes.zip", files)


if __name__ == "__main__":
    main()
