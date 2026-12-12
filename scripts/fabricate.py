"""Export and audit the two bare prototype boards. Never contact a manufacturer."""

import csv
import hashlib
import json
import re
import zipfile

from .check_hardware import OUT, check, check_guard, kicad_check

DEST = OUT / "delivery"
# Envelope along the centre of Edge.Cuts, not the bounding box of the plot pen.
BOARDS = {
    "station": ("E", (60, 55, 176.84, 126.12), 4, 216, 67),
    "guard": ("C", (72, 60, 139, 142), 2, 67, 39),
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def edges(text):
    points = []
    segments = []
    for x, y, mode in re.findall(r"^X(-?\d+)Y(-?\d+)D0([12])\*", text, re.M):
        point = int(x) / 1e6, -int(y) / 1e6
        if mode == "1":
            segments.append(frozenset((points[-1], point)))
        points.append(point)
    return set(segments)


def drill_holes(text, kind, layers):
    plating = "Plated" if kind == "PTH" else "NonPlated"
    require(f"TF.FileFunction,{plating},1,{layers},{kind}" in text, "wrong drill set")
    require("METRIC" in text and "G90" in text and text.strip().endswith("M30"), "drill format")
    tools = dict(re.findall(r"^(T\d+)C([.\d]+)$", text, re.M))
    holes = []
    for line in text.splitlines():
        if line in tools:
            diameter = float(tools[line])
        if line.startswith("X"):
            x, y = line[1:].split("Y")
            holes.append((float(x), float(y), diameter))
    return holes


def audit(path, board, ipc):
    rev, (x1, y1, x2, y2), layers, count, _ = BOARDS[board]
    spec = json.loads((path / f"{board}-job.gbrjob").read_text())["GeneralSpecs"]
    require(spec["LayerNumber"] == layers and spec["BoardThickness"] == 1.6, "layer stack")
    require(spec["ProjectId"]["Revision"] == rev, "revision")
    files = {
        "gtl": "Copper,L1,Top",
        "gbl": f"Copper,L{layers},Bot",
        "gto": "Legend,Top",
        "gbo": "Legend,Bot",
        "gm1": "Profile,NP",
        "gts": "Soldermask,Top",
        "gbs": "Soldermask,Bot",
    }
    if layers == 4:
        files.update(g1="Copper,L2,Inr", g2="Copper,L3,Inr")
    members = []
    corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    boundary = {frozenset((p, corners[i - 1])) for i, p in enumerate(corners)}
    for ext, function in files.items():
        (file,) = path.glob(f"*.{ext}")
        data = file.read_text()
        require(
            all(
                tag in data
                for tag in ("%MOMM*%", "%FSLAX46Y46*%", f"%TF.FileFunction,{function}*%")
            ),
            file,
        )
        require(data.strip().endswith("M02*") and re.search(r"D0[13]\*", data), file)
        if ext == "gm1":
            require(edges(data) == boundary and data.count("D01*") == 4, "board contour")
        if ext in ("g1", "g2") or (board == "guard" and ext == "gbl"):
            net = "V33" if ext == "g2" else "GND"
            require(f"%TO.N,/{net}*%\nG36*" in data, "missing fill")
        members.append(file)
    plated = []
    for kind in ("PTH", "NPTH"):
        file = path / f"{board}-{kind}.drl"
        holes = drill_holes(file.read_text(), kind, layers)
        require(all(x1 < x < x2 and y1 < -y < y2 for x, y, _ in holes), "hole outside profile")
        if kind == "NPTH":
            inset = 4.064 if board == "station" else 4
            expected = {
                (round(x, 3), -round(y, 3), 3.2)
                for x in (x1 + inset, x2 - inset)
                for y in (y1 + inset, y2 - inset)
            }
            require(len(holes) == 4 and set(holes) == expected, "mounting holes")
        else:
            plated = holes
            # IPC-D-356 uses 0.0001 inch. Compare every via and through pad.
            points = re.findall(r"^317.*?D(\d+)PA00X([+-]\d+)Y([+-]\d+)", ipc, re.M)
            require(len(points) == len(holes) == count, "drill count")
            # Independent rounding steps are 2.54 and 1 µm. Match in integer nm.
            unmatched = [(int(x) * 2540, int(y) * 2540, int(d) * 2540) for d, x, y in points]
            for hole in holes:
                target = tuple(round(mm * 1e6) for mm in hole)
                matches = [
                    p for p in unmatched if all(abs(a - b) <= 1770 for a, b in zip(p, target))
                ]
                require(len(matches) == 1, f"missing or ambiguous IPC-D-356 hole {hole}")
                unmatched.remove(matches[0])
        members.append(file)
    return members, dict(
        layers=layers,
        size_mm=[round(x2 - x1, 3), round(y2 - y1, 3)],
        pth=len(plated),
        npth=4,
        drill_mm=sorted({d for x, y, d in plated}),
    )


def check_model(file, bom, count):
    with file.open("rb") as f:
        require(f.read(4) == b"glTF", "missing GLB")
        f.seek(12)
        length = int.from_bytes(f.read(4), "little")
        require(f.read(4) == b"JSON", "missing GLB structure")
        nodes = json.loads(f.read(length))["nodes"]
    refs = {node.get("name") for node in nodes}
    with bom.open() as f:
        parts = {
            r["Reference"]: r["DNP"]
            for r in csv.DictReader(f)
            if not r["Reference"].startswith("H")
        }
    expected = {r for r in parts if not parts[r]}
    require(
        len(expected) == count and refs.intersection(parts) == expected,
        f"3D components: {expected ^ refs.intersection(parts)}",
    )


def fit_template(kc, cad, name, out):
    # Leave the plot at its actual size. The normal layout PDF is scaled to fit.
    kc(
        "pcb",
        "export",
        "pdf",
        "--mode-single",
        "--scale",
        "1",
        "--black-and-white",
        "--layers",
        "F.Mask,F.Silkscreen,Edge.Cuts",
        "-o",
        out / "fit.pdf",
        f"{name}.kicad_pcb",
    )


def package(kc, cad, name, out):
    fit_template(kc, cad, name, out)
    rev, _, layers, _, parts = BOARDS[name]
    label = f"{name.title()}-{rev}"
    board = f"{name}.kicad_pcb"
    plots = cad / "plots"
    copper = "F.Cu,In1.Cu,In2.Cu,B.Cu" if layers == 4 else "F.Cu,B.Cu"
    kc(
        "pcb",
        "export",
        "gerbers",
        "--subtract-soldermask",
        "--layers",
        copper + ",F.Mask,B.Mask,F.Silkscreen,B.Silkscreen,Edge.Cuts",
        "-o",
        plots,
        board,
    )
    kc(
        "pcb",
        "export",
        "drill",
        "--excellon-separate-th",
        "--generate-report",
        "--report-path",
        out / "drill.txt",
        "-o",
        plots,
        board,
    )
    members, summary = audit(plots, name, (out / f"{name}.d356").read_text())
    archive = DEST / f"{label}-bare-{layers}L.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in members:
            z.write(p, p.name)
    with zipfile.ZipFile(archive) as z:
        require(
            not z.testzip() and all(z.read(p.name) == p.read_bytes() for p in members),
            "ZIP verification",
        )
    summary.update(components=parts, sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    (out / "checks.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(label, summary, flush=True)
    for fmt in ("glb", "step"):
        detail = ["--include-silkscreen", "--include-soldermask"] if fmt == "glb" else []
        model = DEST / f"{label}.{fmt}"
        kc(
            "pcb",
            "export",
            fmt,
            "-f",
            "--no-dnp",
            "--include-pads",
            "--cut-vias-in-body",
            *detail,
            "-o",
            model,
            board,
        )
    check_model(DEST / f"{label}.glb", out / "bom.csv", parts)
    require(model.read_bytes().rstrip().endswith(b"END-ISO-10303-21;"), "incomplete STEP")
    for view, side, rotation in (
        ("3D", "top", "324,0,337"),
        ("top", "top", "0,0,0"),
        ("back", "bottom", "0,0,0"),
    ):
        landscape = name == "station"
        zoom = (1.06 if landscape else 0.72) if view == "3D" else (1.18 if landscape else 0.94)
        kc(
            "pcb",
            "render",
            "--side",
            side,
            "--rotate",
            rotation,
            "--zoom",
            str(zoom),
            "--quality",
            "high",
            "--background",
            "opaque",
            "--width",
            "2400" if landscape else "2000",
            "--height",
            "1800" if landscape else "2300",
            "-o",
            DEST / f"{label}-{view}.png",
            board,
        )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required for the verification suite")
    DEST.mkdir(exist_ok=True, parents=True)
    for name, verify in (("station", check), ("guard", check_guard)):
        kicad_check(name, DEST / name, verify, export=package)
