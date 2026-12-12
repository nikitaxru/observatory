"""Find nearby pads on different nets in the KiCad IPC-D-356A export of Rev C."""

import re
from itertools import combinations
from math import hypot

# CUST 0 coordinates are in 0.0001 inch. Include a small rounding margin on 1 mm.
GAP = 400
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
            pairs[f"{a[0]}.{a[1]}", f"{b[0]}.{b[1]}"] = nodes[a], nodes[b]
    if not pairs:
        raise ValueError("no neighboring pads found")
    return pairs
