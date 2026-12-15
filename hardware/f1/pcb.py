"""Export the manufacturing package from the native F1 KiCad project."""

import argparse
import csv
import json
import math
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

from .mechanics import ORIGIN

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OUTPUT = REPO / "output" / "f1" / "rev8"
REVIEW_OUTPUT = OUTPUT.with_name("review-r27")
BOARD_THICKNESS_MM = 1.422
COPPER_LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "B.Cu")
GROUND_PLANES = frozenset(("In1.Cu", "In4.Cu"))
BUS_MINIMUM = {"VM": 25.99, "PGND": 25.40}
REFERENCE_LAYER = {"F.Cu": "In1.Cu", "In2.Cu": "In1.Cu", "In3.Cu": "In4.Cu", "B.Cu": "In4.Cu"}
DRIVE_OUTPUTS = frozenset({"ROT_R_OUT", "ROT_B", "SH_R_OUT", "PL_B"})
POWER_NETS = frozenset(
    {
        "GND",
        "PGND",
        "VIN_LOG_FUSED",
        "VIN_LOG",
        "V5_RAW",
        "V5",
        "ESP_5V",
        "V33",
        "VIN_FUSED",
        "VM",
        "ROT_R_OUT",
        "ROT_A",
        "ROT_B",
        "SH_R_OUT",
        "PL_A",
        "PL_B",
    }
)
SIZE = (160, 146)
SLOT_CENTERS = ((8, 6), (152, 6), (152, 140), (8, 140))
SLOT = HERE / "F1.pretty" / "MountingSlot_7x5_NPTH.kicad_mod"


def call(cli, *args):
    subprocess.run([cli, *map(str, args)], cwd=HERE, check=True)


def outline_board(out):
    """Reuse the NPTH footprint in a mechanical PCB and a 1:1 paper template."""
    slot = re.sub(
        r'\(layers "F.Cu"(?: "In[1-4].Cu")+ "B.Cu"\)', '(layers "F.Cu" "B.Cu")', SLOT.read_text()
    )
    x, y = ORIGIN
    width, height = SIZE
    pieces = [
        '(kicad_pcb (version 20241229) (generator "pcbnew")',
        f'(general (thickness {BOARD_THICKNESS_MM})) (paper "A4")',
        '(title_block (title "F1 — шаблон крепления") (rev "F1"))',
        '(layers (0 "F.Cu" signal) (31 "B.Cu" signal) (37 "F.SilkS" user)'
        ' (39 "F.Mask" user) (40 "Dwgs.User" user "User.Drawings") (44 "Edge.Cuts" user)'
        ' (46 "B.CrtYd" user) (47 "F.CrtYd" user) (49 "F.Fab" user))',
        "(setup (pad_to_mask_clearance 0.025))",
        f"(gr_rect (start {x} {y}) (end {x + width} {y + height})"
        ' (stroke (width 0.15) (type solid)) (fill none) (layer "Edge.Cuts"))',
    ]
    for index, (dx, dy) in enumerate(SLOT_CENTERS, 1):
        instance = slot.replace('"MountingSlot_7x5_NPTH"', '"F1:MountingSlot_7x5_NPTH"', 1)
        instance = instance.replace('"REF**"', f'"H{index}"')
        # KiCad stores footprint-zone polygon coordinates in board space.
        cx, cy = x + dx, y + dy
        instance = re.sub(
            r"\(xy (-?\d+) (-?\d+)\)",
            lambda m: f"(xy {cx + int(m[1])} {cy + int(m[2])})",
            instance,
        )
        pieces.append(instance.replace('(layer "F.Cu")', f'(layer "F.Cu") (at {cx} {cy})', 1))
    for text, dy in (
        ("DDW F1  /  ЧЕРТЁЖ КОНТУРА", 49),
        ("160 × 146 мм  /  ОСИ 144 × 134 мм", 61),
        ("4 ПАЗА 7 × 5 мм  /  БЕЗ МЕТАЛЛИЗАЦИИ", 72),
        ("ПЕЧАТАТЬ 1:1  /  БЕЗ ПОДГОНКИ", 84),
        ("КОНТРОЛЬНЫЙ ОТРЕЗОК 100 мм", 102),
    ):
        pieces.append(
            f'(gr_text "{text}" (at {x + width / 2} {y + dy}) (layer "Dwgs.User")'
            " (effects (font (size 2 2) (thickness 0.25))))"
        )
    for a, b in (
        ((30, 109), (130, 109)),
        ((30, 107), (30, 111)),
        ((130, 107), (130, 111)),
    ):
        pieces.append(
            f"(gr_line (start {x + a[0]} {y + a[1]}) (end {x + b[0]} {y + b[1]})"
            ' (stroke (width 0.2) (type solid)) (layer "Dwgs.User"))'
        )
    board = out / "F1-fit.kicad_pcb"
    board.write_text("\n".join((*pieces, ")")), encoding="utf-8")
    return board


def edges(text):
    points = []
    segments = []
    for x, y, mode in re.findall(r"^X(-?\d+)Y(-?\d+)D0([12])\*", text, re.M):
        point = int(x) / 1e6, -int(y) / 1e6
        if mode == "1":
            segments.append(frozenset((points[-1], point)))
        points.append(point)
    return set(segments)


def audit_fabrication(fab):
    specs = json.loads((fab / "f1-job.gbrjob").read_text())["GeneralSpecs"]
    if (specs["LayerNumber"], specs["BoardThickness"]) != (len(COPPER_LAYERS), BOARD_THICKNESS_MM):
        raise ValueError(f"F1 manufacturing stack must be six layers and {BOARD_THICKNESS_MM} mm")
    x, y = ORIGIN
    w, h = SIZE
    corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    outline = {frozenset((corners[i - 1], point)) for i, point in enumerate(corners)}
    profile = next(fab.glob("*.gm1")).read_text()
    if edges(profile) != outline or profile.count("D01*") != 4:
        raise ValueError("wrong outline; expected the rectangular 160 × 146 mm profile")
    drill = (fab / "f1-NPTH.drl").read_text()
    tools = dict(re.findall(r"^(T\d+)C([.\d]+)$", drill, re.M))
    slots = set()
    tool = None
    for line in drill.splitlines():
        if line in tools:
            tool = float(tools[line])
        if line.startswith("G00") and tool == 5:
            start = line
        if line.startswith("G01") and tool == 5:
            x1, y1 = map(float, start[4:].split("Y"))
            x2, y2 = map(float, line[4:].split("Y"))
            if y1 != y2 or abs(x2 - x1) != 2:
                raise ValueError("wrong machining path for 7 × 5 mm NPTH")
            slots.add(((x2 + x1) / 2 - x, -y1 - y))
    if slots != set(SLOT_CENTERS):
        raise ValueError(f"mounting slot axes differ: {sorted(slots)}")


def audit_native_rules(cli, work, board):
    """Require KiCad to catch a known violation using the shipped .kicad_dru."""
    cad = board.read_text()
    # Dedicate no board space to the test. Shrink a known motor via on a
    # disposable copy to sizes still accepted by the global board rules.
    witness = re.compile(
        r"(?m)^\t\(via\n\t\t\(at 77\.28 104\.16\)\n"
        r"\t\t\(size 0\.8\)\n\t\t\(drill 0\.4\)\n"
        r'(?:(?!^\t\)).*\n)*?\t\t\(net "ROT_B"\)\n'
        r'\t\t\(uuid "([^"]+)"\)'
    )
    matches = list(witness.finditer(cad))
    if len(matches) != 1:
        raise ValueError("missing or undersized ROT_B via at (77.28, 104.16) for DRC rules canary")
    via = matches[0]
    altered = via[0].replace("(size 0.8)", "(size 0.6)").replace("(drill 0.4)", "(drill 0.3)")
    expected = {"via_diameter", "drill_out_of_range"}
    with TemporaryDirectory(prefix="drc-canary-", dir=work) as folder:
        probe = Path(folder) / board.name
        for suffix in (".kicad_pro", ".kicad_dru"):
            shutil.copyfile(board.with_suffix(suffix), probe.with_suffix(suffix))
        shutil.copyfile(HERE / "fp-lib-table", probe.parent / "fp-lib-table")
        (probe.parent / "F1.pretty").symlink_to(HERE / "F1.pretty", target_is_directory=True)
        probe.write_text(cad[: via.start()] + altered + cad[via.end() :])
        report = probe.parent / "canary.json"
        result = subprocess.run(
            [
                cli,
                "pcb",
                "drc",
                "--severity-all",
                "--exit-code-violations",
                "--format",
                "json",
                "-o",
                str(report),
                str(probe),
            ],
            cwd=HERE,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode not in (0, 5) or not report.is_file():
            raise ValueError(
                f"KiCad was unable to run the DRC rules canary: {result.stderr or result.stdout}"
            )
        issues = json.loads(report.read_text())["violations"]
        hits = [
            issue
            for issue in issues
            if issue["type"] in expected
            and issue["severity"] == "error"
            and "Power and thermal vias" in issue["description"]
            and any(item["uuid"] == via[1] for item in issue["items"])
        ]
        if result.returncode != 5 or {issue["type"] for issue in hits} != expected:
            raise ValueError(f"{board.name}: .kicad_dru did not catch both DRC canary violations")
        (work / "drc-rules-canary.json").write_text(json.dumps(hits, indent=2) + "\n")
    print(
        "DRC rules canary: Power and thermal vias caught the undersized diameter and drill",
        flush=True,
    )


CRITICAL = frozenset(
    (
        "SPI_CS",
        "SPI_MOSI",
        "SPI_MISO",
        "SPI_SCK",
        "I2C_SCL",
        "I2C_SDA",
        "I2C_INT_N",
        "DIAG_ADC",
        "TEMP_ROT",
        "TEMP_SHUT",
        "WD1_DIAG",
        "WD2_DIAG",
        "ROT_PRESENT_IN",
        "UART_TX",
        "UART_RX",
        "AS_TX",
        "AS_RX",
        "WDI",
        "WDI_MID",
        "WDI_BUF_IN",
        "WDI_5V",
        "WD1_REF",
        "WD1_SENSE",
        "WD2_REF",
        "WD2_SENSE",
        "WD2_GATE",
        "PL_ADC",
        "PL_A",
        "PL_B",
        "PL_PROBE",
        "PL_B_RETURN",
        "VM_ADC",
        "ROT_I_RAW",
        "ROT_I_ADC",
        "SH_I_RAW",
        "SH_I_ADC",
        "ROT_IS",
        "SH_IS",
        "AZA_RAW",
        "AZB_RAW",
        "ENC_A",
        "ENC_B",
        "ROT_IS_1V",
        "SH_IS_1V",
    )
)
SLOW = re.compile(
    r"(?:HC_(?:KEY_)?(?:CW|CCW|OPEN|CLOSE)(?:_SENSE)?|HC_B5|"
    r"USER[1-4]_(?:CMD|OUT)|BUZZ(?:_CMD)?|PILOT_(?:CMD|BASE|OC)|"
    r"EXT_CLOSE(?:_N)?|UNI(?:_N)?|"
    r"(?:ROT|SH)_(?:EN(?:_IN|_CMD|_BTS)?|INH)|"
    r"(?:ROT|SH)_FAULT(?:_DRV)?|FVM_LED|F1_LED|F2_LED|RUN_LED)"
)
POINT = r"([.\d-]+) ([.\d-]+)"


def coordinates(expression, form):
    x, y = re.search(rf"\({expression} {POINT}(?: [.\d-]+)?\)", form).groups()
    return float(x), float(y)


def grounding(cad):
    """Read the native copper polygons after KiCad fills the planes."""
    rings = {layer: [] for layer in COPPER_LAYERS}
    counts = Counter()
    areas = Counter()
    power_edges = {
        name: {layer: [] for layer in COPPER_LAYERS} for name in DRIVE_OUTPUTS | {"VM", "PGND"}
    }
    islands = 0
    for zone in re.findall(r"(?m)^\t\(zone\n[\s\S]*?^\t\)", cad):
        match = re.search(r'\(net "([^"]+)"\)', zone)
        if match is None:
            continue
        net = match[1]
        for layer, points in re.findall(
            r'\(filled_polygon\s+\(layer "([^"]+)"\)[\s\S]*?\(pts(.*?)^\t\t\t\)',
            zone,
            re.M | re.S,
        ):
            counts[net, layer] += 1
            if net != "GND" and net not in DRIVE_OUTPUTS | {"VM", "PGND"}:
                continue
            polygon = [tuple(map(float, point)) for point in re.findall(rf"\(xy {POINT}\)", points)]
            if len(polygon) < 3:
                continue
            edges = list(zip(polygon, (*polygon[1:], polygon[0]), strict=True))
            if net == "GND":
                rings[layer].extend(edges)
            else:
                areas[net, layer] += abs(sum(x * yy - xx * y for (x, y), (xx, yy) in edges)) / 2
                if net in power_edges:
                    power_edges[net][layer].append(edges)
        islands += len(re.findall(r"\(island\)", zone))
    return rings, counts, areas, islands, power_edges


def filled_width(polygons, y, left, right):
    pieces = []
    for edges in polygons:
        crossings = sorted(
            x + (xx - x) * (y - a) / (b - a) for (x, a), (xx, b) in edges if (a > y) != (b > y)
        )
        pieces.extend(
            (max(left, a), min(right, b)) for a, b in zip(crossings[::2], crossings[1::2])
        )
    width = 0.0
    end = left
    for a, b in sorted(pieces):
        if b > max(a, end):
            width += b - max(a, end)
            end = b
    return width


def bus_sections(power_edges, windows):
    """Measure filled copper where the two longitudinal motor buses are intended to run."""
    results = {}
    rows = [y / 10 for y in range(700, 1661)]
    for net, (left, right) in windows.items():
        sections = {
            layer: [filled_width(polygons, y, left, right) for y in rows]
            for layer, polygons in power_edges[net].items()
        }
        paired = [a + b for a, b in zip(sections["In3.Cu"], sections["B.Cu"], strict=True)]
        narrowest = min(range(len(rows)), key=paired.__getitem__)
        results[net] = {layer: round(min(values), 2) for layer, values in sections.items()}
        results[net]["parallel_width_mm"] = round(paired[narrowest], 2)
        results[net]["parallel_width_y_mm"] = rows[narrowest]
        results[net]["sampled_y_span_mm"] = [rows[0], rows[-1]]
    return results


def cooling_copper(cad, power_edges):
    """Count local OUT copper and vias touching both outer OUT pours at each tab."""
    tab_nets = {"U10": "ROT_R_OUT", "U12": "ROT_B", "U20": "SH_R_OUT", "U22": "PL_B"}
    vias = {net: [] for net in tab_nets.values()}
    for form in re.findall(r"(?m)^\t\(via\n[\s\S]*?^\t\)", cad):
        net = re.search(r'\(net "([^"]+)"\)', form)
        if net is not None and net[1] in vias:
            vias[net[1]].append(coordinates("at", form))
    results = {}
    for form in re.findall(r"(?m)^\t\(footprint [^\n]+\n[\s\S]*?^\t\)", cad):
        ref = re.search(r'\(property "Reference" "([^"]+)"', form)[1]
        if ref not in tab_nets:
            continue
        x, y = coordinates("at", form)
        net = tab_nets[ref]
        layers = power_edges[net]
        # Adjacent tab centers are 24 mm apart in the revised placement.
        # Estimate the union area in a 28 × 22 mm window sampled at 0.1 mm.
        areas = {
            layer: round(
                sum(
                    filled_width(polygons, y + 0.1 * row + 0.05, x - 14, x + 14)
                    for row in range(-110, 110)
                )
                * 0.1,
                1,
            )
            for layer, polygons in layers.items()
        }
        count = sum(
            abs(vx - x) <= 14
            and abs(vy - y) <= 11
            and all(
                filled_width(layers[layer], vy, vx - 0.1, vx + 0.1) >= 0.19
                for layer in ("F.Cu", "B.Cu")
            )
            for vx, vy in vias[net]
        )
        results[ref] = {
            "center_mm": [x, y],
            "local_area_mm2": areas,
            "total_area_mm2": round(sum(areas.values()), 1),
            "outer_layer_vias": count,
        }
    return results


def signal_terminations(cad):
    """An antipad at the signal's own drilled termination is expected."""
    terms = {}
    # The plate outputs also carry the high-impedance voltage sense branches.
    # The audit checks those narrow branches, including their own drilled ends.
    supply_only = POWER_NETS - {"PL_A", "PL_B"}
    placement = re.compile(rf"\(at {POINT}(?: ([.\d-]+))?\)")
    for footprint in re.findall(r"(?m)^\t\(footprint [^\n]+\n[\s\S]*?^\t\)", cad):
        fx, fy, rot = (float(v or 0) for v in placement.search(footprint).groups())
        c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
        for pad in re.findall(r'(?m)^\t\t\(pad "[^"]*" thru_hole .*?^\t\t\)', footprint, re.S):
            match = re.search(r'\(net "([^"]+)"\)', pad)
            if match is None or match[1] in supply_only:
                continue
            x, y = map(float, placement.search(pad).groups()[:2])
            width, height = coordinates("size", pad)
            terms.setdefault(match[1], []).append(
                ((fx + x * c + y * s, fy - x * s + y * c), 0.27 + math.hypot(width, height) / 2)
            )
    for via in re.findall(r"(?m)^\t\(via\n[\s\S]*?^\t\)", cad):
        match = re.search(r'\(net "([^"]+)"\)', via)
        if match is None or match[1] in supply_only:
            continue
        radius = float(re.search(r"\(size ([.\d]+)\)", via)[1]) / 2
        terms.setdefault(match[1], []).append((coordinates("at", via), radius + 0.27))
    return terms


def reference_checks(rings, terminations, segments):
    """Check each outer signal's centerline against its adjacent finished GND layer."""
    indexed = {}
    for layer in set(REFERENCE_LAYER.values()):
        bins = indexed[layer] = {}
        for start, end in rings[layer]:
            lo, hi = sorted((start[1], end[1]))
            for row in range(math.floor(lo * 2), math.floor(hi * 2) + 1):
                bins.setdefault(row, []).append((start, end))

    def covered(bins, x, y):
        crossings = (
            x < a + (c - a) * (y - b) / (d - b)
            for (a, b), (c, d) in bins.get(math.floor(y * 2), ())
            if (b > y) != (d > y)
        )
        return sum(crossings) % 2 == 1

    checked = Counter()
    missing = []
    for net, layer, a, b in segments:
        if layer not in REFERENCE_LAYER:
            continue
        bins = indexed[REFERENCE_LAYER[layer]]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length == 0:
            continue
        checked[layer] += 1
        cuts = {0.0, 1.0}
        lo, hi = sorted((a[1], b[1]))
        edges = {
            edge
            for row in range(math.floor(lo * 2), math.floor(hi * 2) + 1)
            for edge in bins.get(row, ())
        }
        for (x, y), (xx, yy) in edges:
            if max(x, xx) < min(a[0], b[0]) or min(x, xx) > max(a[0], b[0]):
                continue
            wx, wy = xx - x, yy - y
            det = dx * wy - dy * wx
            if abs(det) < 1e-12:
                continue
            vx, vy = x - a[0], y - a[1]
            t, edge_t = (vx * wy - vy * wx) / det, (vx * dy - vy * dx) / det
            if 0 < t < 1 and 0 <= edge_t <= 1:
                cuts.add(t)
        holes = []
        for (x, y), radius in terminations.get(net, ()):
            vx, vy = a[0] - x, a[1] - y
            along = (dx * vx + dy * vy) / length
            discriminant = along**2 - vx**2 - vy**2 + radius**2
            if discriminant > 0:
                stem = math.sqrt(discriminant)
                holes.append(((x, y), radius))
                cuts.update(
                    t for t in ((-along - stem) / length, (-along + stem) / length) if 0 < t < 1
                )
        pieces = sorted(cuts)
        for first, last in zip(pieces, pieces[1:]):
            if (last - first) * length < 0.001:
                continue
            t = (first + last) / 2
            pos = (a[0] + dx * t, a[1] + dy * t)
            if not any(math.dist(pos, xy) < radius for xy, radius in holes) and not covered(
                bins, *pos
            ):
                missing.append(
                    {
                        "net": net,
                        "layer": layer,
                        "at_mm": [round(v, 4) for v in pos],
                        "length_mm": round((last - first) * length, 4),
                    }
                )
    return dict(checked), missing


def audit_copper(cli, work, board, report, *, validate=True):
    # To measure the smallest copper gap, widen only the clearance constraint
    # in a disposable copy. The released project stays at 0.20 mm.
    original = HERE / "f1.kicad_pro"
    with TemporaryDirectory(prefix="measure-", dir=work) as folder:
        probe = Path(folder)
        rules = json.loads(original.read_text())
        rules["board"]["design_settings"]["rules"]["min_clearance"] = 0.36
        for item in rules["net_settings"]["classes"]:
            item["clearance"] = 0.36
        (probe / original.name).write_text(json.dumps(rules))
        for name in ("f1.kicad_dru", "fp-lib-table"):
            shutil.copyfile(HERE / name, probe / name)
        # The production file also declares a copper clearance constraint.
        # Override it only on this copy to obtain the measured minimum.
        with (probe / "f1.kicad_dru").open("a") as rules_file:
            rules_file.write(
                '\n(rule "Measurement clearance" (constraint clearance (min 0.36mm)))\n'
            )
        shutil.copyfile(board, probe / board.name)
        (probe / "F1.pretty").symlink_to(HERE / "F1.pretty", target_is_directory=True)
        data = probe / "clearance.json"
        call(
            cli,
            "pcb",
            "drc",
            "--all-track-errors",
            "--format",
            "json",
            "-o",
            data,
            probe / board.name,
        )
        gaps = [
            float(match[1])
            for issue in json.loads(data.read_text())["violations"]
            if issue["type"] == "clearance"
            if (match := re.search(r"actual (\d+\.\d+) mm", issue["description"]))
        ]
    cad = board.read_text()
    curves = re.findall(r"(?m)^\t\((?:segment|arc)\n[\s\S]*?^\t\)", cad)
    min_track = min(float(re.search(r"\(width ([.\d]+)\)", item)[1]) for item in curves)
    holes = [float(d) for d in re.findall(r"\(drill (?:oval )?([.\d]+)", cad)]
    mounting_holes = [
        float(match[1])
        for pad in re.findall(r'(?m)^\t\t\(pad "[^"]*" thru_hole .*?^\t\t\)', cad, re.S)
        if (match := re.search(r"\(drill (?:oval )?([.\d]+)", pad))
    ]
    if not mounting_holes or min(mounting_holes) < 0.6:
        raise ValueError("PTH mounting hole below 0.6 mm for black solder mask")
    rails = {}
    for net in ("VIN_LOG_FUSED", "VIN_LOG", "V5_RAW", "V5", "ESP_5V", "V33"):
        widths = [
            float(re.search(r"\(width ([.\d]+)\)", item)[1])
            for item in curves
            if f'(net "{net}")' in item
        ]
        if validate and not widths:
            raise ValueError(f"missing routed supply {net}")
        rails[net] = min(widths, default=None)
    if validate and min(rails["VIN_LOG_FUSED"], rails["V5_RAW"]) < 1.5:
        raise ValueError("a 2 A supply path is narrower than 1.5 mm")
    # Only the 400 mA flyback return to the SOIC COM lead may taper.
    uln = next(
        item
        for item in re.findall(r"(?m)^\t\(footprint [^\n]+\n[\s\S]*?^\t\)", cad)
        if '(property "Reference" "U33"' in item
    )
    x, y, angle = (
        float(value or 0)
        for value in re.search(r"\(at ([.\d-]+) ([.\d-]+)(?: ([.\d-]+))?\)", uln).groups()
    )
    dx, dy = map(
        float,
        re.search(r'\(pad "9" smd [^\n]+\s+\(at ([.\d-]+) ([.\d-]+)', uln).groups(),
    )
    theta = math.radians(angle)
    com = (
        x + dx * math.cos(theta) + dy * math.sin(theta),
        y - dx * math.sin(theta) + dy * math.cos(theta),
    )
    for trace in curves if validate else ():
        if '(net "VIN_LOG")' not in trace:
            continue
        width = float(re.search(r"\(width ([.\d]+)\)", trace)[1])
        if width >= 1.5:
            continue
        ends = [
            tuple(map(float, point))
            for point in re.findall(r"\((?:start|end) ([.\d-]+) ([.\d-]+)\)", trace)
        ]
        if width < 0.60 or len(ends) != 2 or any(math.dist(com, point) > 2.2 for point in ends):
            raise ValueError("VIN_LOG is narrower than 1.5 mm outside the short U33 COM fan-out")
    lengths = Counter()
    segments = []
    critical_other_layers = Counter()
    plane_tracks = 0
    for track in curves:
        match = re.search(r'\(net "([^"]+)"\)', track)
        layer = re.search(r'\(layer "([^"]+)"\)', track)[1]
        if layer in GROUND_PLANES:
            plane_tracks += 1
        if match is None:
            continue
        role = match[1].rsplit("/", 1)[-1]
        width = float(re.search(r"\(width ([.\d]+)\)", track)[1])
        if match[1] in POWER_NETS and (role not in {"PL_A", "PL_B"} or width >= 0.65):
            continue
        start = coordinates("start", track)
        end = coordinates("end", track)
        if "(mid " in track:
            # The routed design uses straight segments. Require the reviewer to
            # extend the plane audit before allowing curved signal centerlines.
            raise ValueError("reference-plane audit requires straight signal segments")
        distance = math.dist(start, end)
        lengths[layer] += distance
        if role in CRITICAL and layer != "F.Cu":
            critical_other_layers[role] += distance
        segments.append((match[1], layer, start, end))

    rings, copper_zones, areas, islands, power_edges = grounding(cad)
    cooling = cooling_copper(cad, power_edges)
    tab_positions = [part["center_mm"] for part in cooling.values()]
    tab_pitch = min(math.dist(a, b) for i, a in enumerate(tab_positions) for b in tab_positions[:i])
    windows = {"VM": (100.8, 121), "PGND": (122, 148.1)}
    checked, gaps_in_planes = reference_checks(rings, signal_terminations(cad), segments)
    slow_gap_lengths = Counter()
    for item in gaps_in_planes:
        if item["layer"] == "B.Cu" and SLOW.fullmatch(item["net"].rsplit("/", 1)[-1]):
            slow_gap_lengths[item["net"]] += item["length_mm"]
    allowed_gaps = [
        item
        for item in gaps_in_planes
        if item["layer"] == "B.Cu" and 0 < slow_gap_lengths[item["net"]] <= 8
    ]
    required_refs_missing = [item for item in gaps_in_planes if item not in allowed_gaps]
    ground = {layer: copper_zones["GND", layer] for layer in COPPER_LAYERS}
    power_polygons = {
        net: count
        for (net, layer), count in sorted(copper_zones.items())
        if layer == "In3.Cu" and net != "GND"
    }
    results = {
        "min_track_mm": min_track,
        "min_clearance_mm": min(gaps) if gaps else "≥0.36",
        "min_hole_mm": min(holes),
        "min_pth_mounting_hole_mm": min(mounting_holes),
        "min_supply_track_mm": rails,
        "signal_length_mm": {layer: round(lengths[layer], 2) for layer in COPPER_LAYERS},
        "ground_fragments": ground,
        "power_polygons_in3": power_polygons,
        "power_zone_area_mm2": {
            name: {
                layer: round(areas[name, layer], 1) for layer in COPPER_LAYERS if areas[name, layer]
            }
            for name in sorted(DRIVE_OUTPUTS | {"VM", "PGND"})
        },
        "minimum_sampled_bus_pour_width_mm": bus_sections(power_edges, windows),
        "bts_cooling": cooling,
        "minimum_bts_pitch_mm": round(tab_pitch, 2),
        "floating_copper_fragments": islands,
        "tracks_on_ground_planes": plane_tracks,
        "critical_other_layers_mm": {
            name: round(length, 2) for name, length in critical_other_layers.items()
        },
        "reference_checked_segments": checked,
        "reference_gaps": gaps_in_planes,
        "reference_gaps_required": required_refs_missing,
        "reference_gaps_slow": allowed_gaps,
        "ground_stitch_vias": len(
            re.findall(r'(?m)^\t\(via\n(?:(?!^\t\)).)*?\(net "GND"\)', cad, re.S)
        ),
    }
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    print({**results, "reference_gaps": len(gaps_in_planes)})
    if validate and (
        any(ground[layer] != 1 for layer in GROUND_PLANES)
        or plane_tracks
        or islands
        or required_refs_missing
        or any(net != "GND" and layer in GROUND_PLANES for net, layer in copper_zones)
    ):
        raise ValueError("F1 release requires the routing and reference-plane checks to pass")
    if validate and (
        tab_pitch < 22
        or any(
            part["total_area_mm2"] < 600 or not 16 <= part["outer_layer_vias"] <= 20
            for part in cooling.values()
        )
    ):
        raise ValueError(
            "F1 release requires 22 mm BTS spacing, 600 mm² of local copper and 16–20 vias per BTS"
        )
    if validate and any(
        widths["parallel_width_mm"] < BUS_MINIMUM[net]
        for net, widths in results["minimum_sampled_bus_pour_width_mm"].items()
    ):
        raise ValueError("F1 release requires filled VM ≥25.99 mm and PGND ≥25.40 mm")
    return results


def pcb_bom(xml, destination):
    """Project the purchase list from mounted symbols in KiCad's own export."""
    with destination.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(("Позиция", "Номинал", "Посадочное место", "Монтаж"))
        for part in ElementTree.parse(xml).findall("./components/comp"):
            ref = part.get("ref")
            if ref.startswith("#") or part.find("property[@name='exclude_from_board']") is not None:
                continue
            status = "DNP" if part.find("property[@name='dnp']") is not None else "PCB"
            writer.writerow((ref, part.findtext("value"), part.findtext("footprint"), status))


def render(cli, board, output, angles, zoom=0.86):
    call(
        cli,
        "pcb",
        "render",
        "--quality",
        "high",
        "--floor",
        "--use-board-stackup-colors",
        "--background",
        "opaque",
        "--width",
        2100,
        "--height",
        1600,
        "--zoom",
        zoom,
        "--rotate",
        angles,
        "-o",
        output,
        board,
    )


def release(cli, *, review=False, review_board=None):
    board = Path(review_board).resolve() if review_board is not None else HERE / "f1.kicad_pcb"
    schematic = HERE / "f1.kicad_sch"
    destination = REVIEW_OUTPUT if review else OUTPUT
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="f1-release-", dir=parent) as directory:
        out = Path(directory)
        if not review:
            audit_native_rules(cli, out, board)
        xml = out / "f1.xml"
        call(cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", xml, schematic)
        call(
            cli,
            "sch",
            "erc",
            "--severity-all",
            "--exit-code-violations",
            "-o",
            out / "erc.rpt",
            schematic,
        )
        call(
            cli,
            "pcb",
            "drc",
            "--schematic-parity",
            "--severity-all",
            *(() if review else ("--exit-code-violations",)),
            "-o",
            out / "drc.rpt",
            board,
        )
        audit_copper(cli, out, board, out / "F1-metrics.json", validate=not review)
        fab = out / "gerber"
        if not review:
            fab.mkdir()
            call(
                cli,
                "pcb",
                "export",
                "gerbers",
                "--subtract-soldermask",
                "--layers",
                ",".join(
                    (
                        *COPPER_LAYERS,
                        "F.Mask",
                        "B.Mask",
                        "F.Silkscreen",
                        "B.Silkscreen",
                        "Edge.Cuts",
                    )
                ),
                "-o",
                fab,
                board,
            )
            call(
                cli,
                "pcb",
                "export",
                "drill",
                "--excellon-units",
                "mm",
                "--excellon-separate-th",
                "--excellon-oval-format",
                "route",
                "-o",
                fab,
                board,
            )
            actual = Counter(item.suffix for item in fab.iterdir())
            expected = Counter(
                (
                    ".gtl",
                    ".g1",
                    ".g2",
                    ".g3",
                    ".g4",
                    ".gbl",
                    ".gts",
                    ".gbs",
                    ".gto",
                    ".gbo",
                    ".gm1",
                    ".gbrjob",
                )
            )
            expected[".drl"] = 2
            if actual != expected:
                raise ValueError(f"unexpected fabrication files: {actual}")
            audit_fabrication(fab)
            call(
                cli,
                "pcb",
                "export",
                "pos",
                "--format",
                "csv",
                "--units",
                "mm",
                "--side",
                "both",
                "--exclude-dnp",
                "-o",
                out / "F1-positions.csv",
                board,
            )
        call(cli, "sch", "export", "pdf", "-o", out / "F1-schematic.pdf", schematic)
        for side in ("F", "B"):
            mirror = ("--mirror",) if side == "B" else ()
            call(
                cli,
                "pcb",
                "export",
                "pdf",
                "--mode-single",
                "--black-and-white",
                "--sketch-pads-on-fab-layers",
                "--sketch-DNP-footprints-on-fab-layers",
                *mirror,
                "--layers",
                "F.Fab,Edge.Cuts" if side == "F" else "B.Fab,B.Silkscreen,Edge.Cuts",
                "-o",
                out / f"F1-assembly-{side}.pdf",
                board,
            )
        call(
            cli,
            "pcb",
            "export",
            "pdf",
            "--mode-single",
            "--black-and-white",
            "--layers",
            "F.Silkscreen,F.Mask,Edge.Cuts",
            "-o",
            out / "F1-silkscreen-F.pdf",
            board,
        )
        with TemporaryDirectory(dir=out) as geometry:
            template = outline_board(Path(geometry))
            call(
                cli,
                "pcb",
                "export",
                "pdf",
                "--black-and-white",
                "--mode-single",
                "--scale",
                "1",
                "--layers",
                "Edge.Cuts,F.Fab,User.Drawings",
                "-o",
                out / "F1-outline-1to1.pdf",
                template,
            )
        for name, angles in (("F1-3D-top.png", "0,0,0"), ("F1-3D.png", "-40,0,-31")):
            render(cli, board, out / name, angles)
        call(
            cli,
            "pcb",
            "export",
            "step",
            "--subst-models",
            "--no-dnp",
            "--user-origin",
            "50x25mm",
            "-o",
            out / "F1.step",
            board,
        )
        shutil.copyfile(HERE / "smd-pinout.csv", out / "F1-SMD-pinout.csv")
        shutil.copyfile(HERE / "smd-sourcing.csv", out / "F1-SMD-sourcing.csv")
        shutil.copyfile(HERE / "harness.csv", out / "F1-external-harness.csv")
        shutil.copyfile(HERE / "bom.csv", out / "F1-Installation-BOM.csv")
        shutil.copyfile(HERE / "acceptance.csv", out / "F1-acceptance.csv")
        shutil.copyfile(HERE / "fabrication.md", out / "F1-fabrication.md")
        pcb_bom(xml, out / "F1-PCB-BOM.csv")
        shutil.copyfile(HERE / "pcb-harness.csv", out / "F1-PCB-harness.csv")
        if not review:
            with ZipFile(out / "DDW-F1-rev8.zip", "w", ZIP_DEFLATED) as archive:
                for file in sorted(fab.iterdir()):
                    archive.write(file, file.name)
                archive.write(out / "F1-outline-1to1.pdf", "F1-outline-1to1.pdf")
                archive.write(out / "F1-fabrication.md", "F1-fabrication.md")
        destination.mkdir(exist_ok=True)
        for file in sorted(out.iterdir()):
            if file == xml or file.suffix == ".kicad_prl":
                continue
            if file.is_dir():
                shutil.copytree(file, destination / file.name, dirs_exist_ok=True)
            else:
                shutil.move(file, destination / file.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kicad-cli", default="kicad-cli")
    parser.add_argument(
        "--review",
        action="store_true",
        help="export models and reports without electronics Gerbers",
    )
    parser.add_argument("--review-board", type=Path, help="use a staged board for review exports")
    args = parser.parse_args()
    if args.review_board and not args.review:
        parser.error("--review-board requires --review")
    release(args.kicad_cli, review=args.review, review_board=args.review_board)
