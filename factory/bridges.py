"""Plan unpowered short tests for adjacent pads and the Rev E power rails."""

import re
from itertools import combinations
from math import hypot

# CUST 0 coordinates are in 0.0001 inch. Include a small rounding margin on 1 mm.
GAP = 400
# VSYS first so the probe order across both supply diodes is consistent.
# VBUS is isolated on the carrier but connects to USB on the fitted Pico.
POWER = {
    ("U1", 39): "VSYS",
    ("J1", 1): "V5",
    ("U1", 36): "V33",
    ("U1", 40): "unconnected-(U1-VBUS-Pad40)",
    ("J1", 2): "GND",
}
GEOMETRY = re.compile(r"A0[01]X([+-]\d{6})Y([+-]\d{6})X(\d{4})Y(\d{4})R000 S[02]")


def pads(data, nodes):
    """Accept the current THT and top SMD formats only. Refuse incomplete exports."""
    lines = data.decode("ascii").splitlines()
    if not lines or lines[-1].strip() != "999" or "P  UNITS CUST 0" not in map(str.rstrip, lines):
        raise ValueError("expected complete KiCad CUST 0 export")
    names = {}
    result = {}
    for line in lines:
        if line.startswith("P  NNAME"):
            key, name = line[8:].split()
            names[key] = name
        if not line.startswith(("317", "327")):
            continue
        ref = line[20:26].strip()
        if ref == "VIA":
            continue
        key = ref, int(line[27:31])
        net = line[3:17].strip()
        if key in result or nodes.get(key) != names.get(net, net).split("/")[-1]:
            raise ValueError(f"duplicate or unmatched IPC pad {key}")
        match = GEOMETRY.fullmatch(line[38:].rstrip())
        if not match:
            raise ValueError(f"unsupported pad geometry {key}")
        x, y, width, height = map(int, match.groups())
        if not width:
            raise ValueError(f"missing pad size {key}")
        result[key] = x, y, width, height or width
    if result.keys() != nodes.keys():
        raise ValueError("IPC and schematic pad lists differ")
    return result


def pair_labels(a, b):
    return f"{a[0]}.{a[1]}", f"{b[0]}.{b[1]}"


def neighbors(nodes, data):
    geometry = pads(data, nodes)
    pairs = {}
    for a, b in combinations(sorted(geometry), 2):
        if nodes[a] == nodes[b]:
            continue
        # Use enclosing rectangles even for round pads, to include corner cases.
        x, y, w, h = geometry[a]
        u, v, p, q = geometry[b]
        dx = max(0, abs(x - u) - (w + p) / 2)
        dy = max(0, abs(y - v) - (h + q) / 2)
        if hypot(dx, dy) <= GAP:
            pairs[pair_labels(a, b)] = nodes[a], nodes[b]
    if not pairs:
        raise ValueError("no neighboring pads found")
    return pairs


def short_plan(nodes, data):
    """Keep every close pair and cover each remaining rail pair exactly once."""
    pairs = neighbors(nodes, data)
    covered = {frozenset(names) for names in pairs.values()}
    for pad, name in POWER.items():
        if nodes.get(pad) != name:
            raise ValueError(f"expected {name} at {pad[0]}.{pad[1]}")
    for a, b in combinations(POWER, 2):
        names = nodes[a], nodes[b]
        if frozenset(names) not in covered:
            pairs[pair_labels(a, b)] = names
    return pairs
