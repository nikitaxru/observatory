"""Solve the DC current spread in the finished power copper of the F1 board."""

import argparse
import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

# Nodes every STEP, no wider than the smallest clearance, so that no node bridges a slot.
# Copper is sampled FINE times denser, so that a neck keeps its width.
STEP = 0.2
FINE = 2
FOIL = 0.035
BARREL = 0.025
# Copper at 60 °C, ohm·mm.
RHO = 1.724e-5 * (1 + 0.00393 * 40)
LAYERS = ("F.Cu", "In2.Cu", "In3.Cu", "B.Cu")
# Between foil centres of the stackup in fabrication.md.
DEPTH = (0.0, 0.561, 0.826, 1.387)
CURRENT = 10.0
MAX_VIA_CURRENT = 2.5
# Net, feeding pads, draining pads, limit in mOhm.
PATHS = (
    ("VIN_FUSED", ("J1.1",), ("J2.1",), 0.8),
    ("VM", ("J2.2",), ("U10.7",), 2.2),
    ("VM", ("J2.2",), ("U12.7",), 2.6),
    ("VM", ("J2.2",), ("U20.7",), 3.0),
    ("VM", ("J2.2",), ("U22.7",), 3.4),
    ("PGND", ("U10.1",), ("J1.2",), 2.0),
    ("PGND", ("U12.1",), ("J1.2",), 2.3),
    ("PGND", ("U20.1",), ("J1.2",), 2.6),
    ("PGND", ("U22.1",), ("J1.2",), 3.0),
    ("ROT_R_OUT", ("U10.8", "U10.4"), ("U11.1", "U11.2"), 0.8),
    ("ROT_A", ("U11.3", "U11.4"), ("J3.1",), 0.9),
    ("ROT_B", ("U12.8", "U12.4"), ("J3.2",), 0.8),
    ("SH_R_OUT", ("U20.8", "U20.4"), ("U21.1", "U21.2"), 1.1),
    ("PL_A", ("U21.3", "U21.4"), ("J4.1",), 0.8),
    ("PL_B", ("U22.8", "U22.4"), ("J4.2",), 0.8),
)
NUMBER = r"(-?[\d.]+)"
POINT = rf"{NUMBER} {NUMBER}"


def numbers(pattern, text):
    match = re.search(pattern, text)
    return [float(value or 0) for value in match.groups()]


def blocks(cad, kind):
    return re.findall(rf"(?m)^\t\({kind}\b[\s\S]*?^\t\)", cad)


def net_of(form):
    match = re.search(r'\(net "([^"]*)"\)', form)
    return match[1].rsplit("/", 1)[-1] if match else ""


def pads(cad):
    """Name, net, centre, size on the board and drill of every copper pad."""
    found = []
    for footprint in blocks(cad, "footprint"):
        ref = re.search(r'"Reference" "([^"]+)"', footprint)[1]
        fx, fy, turn = numbers(rf"\(at {POINT}(?: {NUMBER})?\)", footprint)
        c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        for pad in re.findall(
            r"(?m)^\t\t\(pad \"[^\"]*\" (?:smd|thru_hole)[\s\S]*?^\t\t\)", footprint
        ):
            x, y, angle = numbers(rf"\(at {POINT}(?: {NUMBER})?\)", pad)
            width, height = numbers(rf"\(size {POINT}\)", pad)
            if round(angle) % 180:
                width, height = height, width
            name = re.match(r'\s*\(pad "([^"]*)"', pad)[1]
            drill = re.search(rf"\(drill (?:oval )?{NUMBER}", pad)
            centre = fx + x * c + y * s, fy - x * s + y * c
            found.append(
                (
                    f"{ref}.{name}",
                    net_of(pad),
                    centre,
                    (width, height),
                    float(drill[1]) if drill else 0.0,
                )
            )
    return found


class Sheet:
    """Copper of one net on four layers, sampled at the centres of the fine cells."""

    def __init__(self, pads, barrels, corners):
        self.pads, self.barrels = pads, barrels
        self.origin = corners.min(0) - STEP
        columns, rows = (np.ceil((corners.max(0) - self.origin) / STEP).astype(int) + 2) * FINE
        self.x = self.origin[0] + (np.arange(columns) + 0.5) * STEP / FINE
        self.y = self.origin[1] + (np.arange(rows) + 0.5) * STEP / FINE
        self.copper = np.zeros((len(LAYERS), rows, columns), bool)

    def fill(self, ring):
        """Even-odd fill. KiCad joins holes to the outline, so one ring is enough."""
        after = np.roll(ring, -1, 0)
        flips = np.zeros((len(self.y), len(self.x) + 1), int)
        for (x, y), (xx, yy) in zip(ring, after, strict=True):
            hit = np.flatnonzero((y > self.y) != (yy > self.y))
            if len(hit):
                crossing = x + (xx - x) * (self.y[hit] - y) / (yy - y)
                np.add.at(flips, (hit, np.searchsorted(self.x, crossing)), 1)
        return np.cumsum(flips, 1)[:, :-1] % 2 == 1

    def box(self, centre, size):
        near_x = np.abs(self.x - centre[0]) <= size[0] / 2
        near_y = np.abs(self.y - centre[1]) <= size[1] / 2
        return near_y[:, None] & near_x

    def stroke(self, track):
        ax, ay = numbers(rf"\(start {POINT}\)", track)
        bx, by = numbers(rf"\(end {POINT}\)", track)
        half = numbers(rf"\(width {NUMBER}\)", track)[0] / 2
        dx, dy = bx - ax, by - ay
        along = (self.x - ax) * dx + (self.y[:, None] - ay) * dy
        t = np.clip(along / ((dx * dx + dy * dy) or 1), 0, 1)
        return np.hypot(self.x - ax - t * dx, self.y[:, None] - ay - t * dy) <= half

    def terminal(self, names):
        """Nodes held by the leads. A soldered pin joins every layer of its plated hole."""
        mask = np.zeros_like(self.copper)
        for name in names:
            centre, size, drill = self.pads[name]
            mask[slice(None) if drill else 0] |= self.box(centre, size)
        layers, rows, columns = mask.shape
        cells = (mask & self.copper).reshape(layers, rows // FINE, FINE, columns // FINE, FINE)
        return cells.any((2, 4))

    def faces(self, axis):
        """Share of each face between neighbouring nodes that copper really crosses."""
        fine = np.moveaxis(self.copper, axis, 2)
        layers, across, along = fine.shape
        between = fine[:, :, FINE // 2 : along - FINE // 2]
        crossed = between.reshape(layers, across, along // FINE - 1, FINE).all(3)
        share = crossed.reshape(layers, across // FINE, FINE, along // FINE - 1).mean(2)
        return np.moveaxis(share, 2, axis)

    def cell(self, x, y):
        column, row = ((np.array((x, y)) - self.origin) / STEP * FINE).astype(int)
        return row, column


def read_sheet(cad, net, all_pads):
    """The finished zones, tracks, pads and vias of one net."""
    own = {name: tuple(place) for name, owner, *place in all_pads if owner == net}
    rings = {layer: [] for layer in LAYERS}
    for zone in blocks(cad, "zone"):
        if net_of(zone) != net:
            continue
        for layer, points in re.findall(
            r'\(filled_polygon\s+\(layer "([^"]+)"\)[\s\S]*?\(pts([\s\S]*?)^\t\t\t\)', zone, re.M
        ):
            if layer in rings:
                rings[layer].append(np.array(re.findall(rf"\(xy {POINT}\)", points), dtype=float))
    barrels = [
        (*numbers(rf"\(at {POINT}\)", via), numbers(rf"\(drill {NUMBER}\)", via)[0])
        for via in blocks(cad, "via")
        if net_of(via) == net
    ]
    barrels += [(*centre, drill) for centre, _, drill in own.values() if drill]
    corners = np.concatenate([ring for group in rings.values() for ring in group])
    sheet = Sheet(own, barrels, corners)
    for level, layer in enumerate(LAYERS):
        for ring in rings[layer]:
            sheet.copper[level] |= sheet.fill(ring)
    for track in blocks(cad, "segment"):
        layer = re.search(r'\(layer "([^"]+)"\)', track)[1]
        if net_of(track) == net and layer in LAYERS:
            sheet.copper[LAYERS.index(layer)] |= sheet.stroke(track)
    for centre, size, drill in own.values():
        sheet.copper[slice(None) if drill else 0] |= sheet.box(centre, size)
    return sheet


def links(sheet):
    """Conductance of every barrel between the neighbouring layers it really joins."""
    ends, conductance, owner = [], [], []
    for number, (x, y, drill) in enumerate(sheet.barrels):
        row, column = sheet.cell(x, y)
        if not (0 <= row < len(sheet.y) and 0 <= column < len(sheet.x)):
            continue
        joined = [level for level in range(len(LAYERS)) if sheet.copper[level, row, column]]
        for upper, lower in zip(joined, joined[1:]):
            area = math.pi * (drill + BARREL) * BARREL
            ends.append([(level, row // FINE, column // FINE) for level in (upper, lower)])
            conductance.append(area / (RHO * (DEPTH[lower] - DEPTH[upper])))
            owner.append(number)
    top, bottom = (tuple(np.array([end[i] for end in ends]).T) for i in (0, 1))
    return top, bottom, np.array(conductance), np.array(owner)


def relax(flow, v, free, scale):
    """Conjugate gradients over the free nodes. The terminals keep their starting voltage."""
    residual = -flow(v) * free
    z = residual * scale
    direction = z.copy()
    energy = start = float((residual * z).sum())
    while energy > 1e-13 * start:
        image = flow(direction) * free
        alpha = energy / float((direction * image).sum())
        v += alpha * direction
        residual -= alpha * image
        z = residual * scale
        energy, previous = float((residual * z).sum()), energy
        direction = z + energy / previous * direction
    return v


def solve(sheet, feed, drain):
    """Path resistance in mOhm, the highest barrel current and where it flows, at CURRENT."""
    source, sink = sheet.terminal(feed), sheet.terminal(drain)
    if not source.any() or not sink.any():
        raise ValueError(f"no finished copper under {feed} or {drain}")
    top, bottom, g_via, owner = links(sheet)
    g = FOIL / RHO
    across, down = g * sheet.faces(2), g * sheet.faces(1)

    def flow(v):
        out = np.zeros_like(v)
        i = across * (v[:, :, 1:] - v[:, :, :-1])
        out[:, :, 1:] += i
        out[:, :, :-1] -= i
        i = down * (v[:, 1:] - v[:, :-1])
        out[:, 1:] += i
        out[:, :-1] -= i
        i = g_via * (v[bottom] - v[top])
        np.add.at(out, bottom, i)
        np.subtract.at(out, top, i)
        return out

    diagonal = np.zeros(source.shape)
    diagonal[:, :, 1:] += across
    diagonal[:, :, :-1] += across
    diagonal[:, 1:] += down
    diagonal[:, :-1] += down
    np.add.at(diagonal, bottom, g_via)
    np.add.at(diagonal, top, g_via)
    free = ~source & ~sink & (diagonal > 0)
    scale = np.where(free, 1 / np.where(diagonal > 0, diagonal, 1), 0)

    v = relax(flow, np.where(source, 1.0, 0.0), free, scale)
    total = float(flow(v)[source].sum())
    if not math.isclose(total, -float(flow(v)[sink].sum()), rel_tol=1e-3):
        raise ValueError(f"current is not conserved between {feed} and {drain}")
    barrel = g_via * np.abs(v[top] - v[bottom]) * CURRENT / total
    worst = int(barrel.argmax())
    return 1e3 / total, float(barrel[worst]), sheet.barrels[owner[worst]][:2]


def check(board):
    """Raise when a motor path is more resistive than designed or crowds one via."""
    cad = board.read_text()
    all_pads = pads(cad)
    sheets = {
        net: read_sheet(cad, net, all_pads) for net in dict.fromkeys(path[0] for path in PATHS)
    }

    def run(path):
        net, feed, drain, _ = path
        return solve(sheets[net], feed, drain)

    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(run, PATHS))
    results = {}
    failures = []
    for (net, feed, drain, limit), (resistance, current, (x, y)) in zip(
        PATHS, answers, strict=True
    ):
        path = f"{net} {feed[0]} → {drain[0]}"
        results[path] = {
            "milliohm": round(resistance, 2),
            "limit_milliohm": limit,
            "max_via_a": round(current, 2),
            "max_via_mm": [round(x, 2), round(y, 2)],
        }
        if resistance > limit or current > MAX_VIA_CURRENT:
            failures.append(f"{path}: {resistance:.2f} mOhm, {current:.2f} A at ({x}, {y})")
    if failures:
        raise ValueError(f"power copper at {CURRENT:g} A: " + "; ".join(failures))
    return results


def strip_check():
    """A 100 × 5 mm strip must match its length over width, and a slot of 0.2 mm must hold."""
    pads = {
        "A.1": ((1.0, 1.25), (2.0, 2.5), 1.0),
        "A.2": ((1.0, 3.75), (2.0, 2.5), 1.0),
        "B.1": ((99.0, 2.5), (2.0, 5.0), 1.0),
    }
    sheet = Sheet(pads, [(1.0, 1.0, 1.0)], np.array([(0.0, 0.0), (100.0, 5.0)]))
    sheet.copper[2:] = sheet.box((50.0, 2.5), (100.0, 5.0))
    square = 1e3 * RHO / FOIL
    whole, *_ = solve(sheet, ("A.1", "A.2"), ("B.1",))
    if not math.isclose(whole, square * 96 / 5 / 2, rel_tol=0.02):
        raise ValueError(f"strip: {whole:.3f} mOhm, expected {square * 96 / 5 / 2:.3f}")
    # Out along one side of the slot and back along the other. Offset by half a node.
    sheet.copper &= ~sheet.box((45.0, 2.5 + STEP / 2), (90.0, 0.2))
    around, *_ = solve(sheet, ("A.1",), ("A.2",))
    if around < square * 2 * 88 / 2.6 / 2:
        raise ValueError(f"the current crosses a 0.2 mm slot: {around:.3f} mOhm")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    args = parser.parse_args()
    strip_check()
    for name, values in check(args.board).items():
        print(name, values)
