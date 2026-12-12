"""Reproducible inputs for the virtual Pico. No deployment to real devices."""

import hashlib
import re
import struct
import tarfile
import urllib.request
from pathlib import Path

from sim.recovery import SEARCH

OUT = Path("build/rp2040")
ASSETS = {
    "pico.uf2": (
        "https://micropython.org/resources/firmware/RPI_PICO-20260824-v1.29.0.uf2",
        "e1160e602e277d85920adb5fe741435edccba9ba6ecadc85fdab75252eeff4e9",
    ),
    "bootrom.ts": (
        "https://raw.githubusercontent.com/wokwi/rp2040js/"
        "a4068f7b65aafd313a9bf41c1256252f7a0df0c6/demo/bootrom.ts",
        "99f8a1f813ce3aa9415884de3fb6c5b962d3c6fa0394b05413ad3c7b3c39ec62",
    ),
    "rp2040js.tgz": (
        "https://registry.npmjs.org/rp2040js/-/rp2040js-1.4.3.tgz",
        "b6c27eb1f67a94339d8363c770dffb9869f538efbf504d9a476d5a7dd8c1bae7",
    ),
}


def prepare(download=False):
    OUT.mkdir(exist_ok=True, parents=True)
    for name, (url, digest) in ASSETS.items():
        path = OUT / name
        if not path.exists():
            if not download:
                raise FileNotFoundError(f"{path}: run make pico-setup first")
            with urllib.request.urlopen(url, timeout=45) as response:
                data = response.read()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"download checksum: {name}")
            path.write_bytes(data)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"cached checksum: {name}")
    with tarfile.open(OUT / "rp2040js.tgz") as archive:
        archive.extractall(OUT, filter="data")
    # Read ROM constants as data, never execute the downloaded TypeScript.
    words = re.findall(r"0x[0-9a-f]{8}", (OUT / "bootrom.ts").read_text())
    (OUT / "b1.bin").write_bytes(struct.pack("<4096I", *(int(w, 16) for w in words)))


def flash(image, role, *, lan=False):
    """Construct a temporary LittleFS image with unmodified tracked Python sources."""
    from littlefs import LittleFS

    fs = LittleFS(block_size=4096, block_count=352, prog_size=256)

    def install(name, data):
        with fs.open(name, "wb") as target:
            target.write(data)

    install("wire.py", Path("firmware/wire.py").read_bytes())
    if role in ("station", "survey"):
        for name in ("encoder.py", "sensors.py"):
            install(name, (Path("firmware") / name).read_bytes())
    if role == "breadboard":
        install("main.py", Path("examples/breadboard.py").read_bytes())
    elif role == "survey":
        install("main.py", Path("firmware/survey.py").read_bytes())
    elif role == "station":
        for name in ("main.py", "control.py", "current.py", "restart.py"):
            install(name, (Path("firmware") / name).read_bytes())
        site = dict(SEARCH, bench_verified=True, lan=lan)
        install("sitecfg.py", ("config = " + repr(site)).encode())
    elif role in ("dut", "jig"):
        install("main.py", Path(f"factory/{role}.py").read_bytes())
        install("service.py", Path("factory/service.py").read_bytes())
    else:
        raise ValueError(role)
    image.write_bytes(fs.context.buffer)


if __name__ == "__main__":
    prepare(download=True)
