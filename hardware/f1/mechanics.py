"""Generate local 3D models for the F1 KiCad project."""

import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODELS = HERE / "F1.3d"
LIBRARY = HERE / "F1.pretty"
ORIGIN = (50, 25)
BOARD_SIZE = (160, 146)

PCB = (0.04, 0.24, 0.14)
BLACK = (0.09, 0.10, 0.12)
BLUE = (0.05, 0.28, 0.62)
STEEL = (0.58, 0.62, 0.65)
GOLD = (0.83, 0.62, 0.25)
ALU = (0.45, 0.48, 0.50)
PLASTIC = (0.30, 0.31, 0.34)
ORANGE = (0.94, 0.40, 0.07)
RED = (0.70, 0.09, 0.08)


def box(center, size, color):
    x, y, z = center
    a, b, c = (dimension / 2 for dimension in size)
    vertices = [
        (x + sx * a, y + sy * b, z + sz * c)
        for sz in (-1, 1)
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    ]
    faces = ((3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
    return vertices, faces, color


def tube(center, radius, height, color, inner=0, sides=24):
    x, y, z = center
    radii = (radius, inner) if inner else (radius,)
    points = [
        (
            x + r * math.cos(a * math.tau / sides),
            y + r * math.sin(a * math.tau / sides),
            z + sign * height / 2,
        )
        for r in radii
        for sign in (-1, 1)
        for a in range(sides)
    ]
    faces = []
    for i in range(sides):
        j = (i + 1) % sides
        faces.append((i, j, j + sides, i + sides))
        if inner:
            faces += [
                (i + 2 * sides, i + 3 * sides, j + 3 * sides, j + 2 * sides),
                (i + sides, j + sides, j + 3 * sides, i + 3 * sides),
                (j, i, i + 2 * sides, j + 2 * sides),
            ]
    if not inner:
        faces.extend((tuple(reversed(range(sides))), tuple(range(sides, sides * 2))))
    return points, faces, color


def write_wrl(path, shapes):
    lines = ["#VRML V2.0 utf8"]
    for points, faces, color in shapes:
        vertices = ", ".join(" ".join(f"{x / 2.54:.5f}" for x in v) for v in points)
        index = ", ".join(f"{', '.join(map(str, f))}, -1" for f in faces)
        color = " ".join(map(str, color))
        lines.append(
            "Shape { appearance Appearance { material Material { diffuseColor "
            f"{color} }} }} geometry IndexedFaceSet {{ coord Coordinate {{ point [ {vertices} ] }}"
            f" coordIndex [ {index} ] solid TRUE }} }}"
        )
    path.write_text("\n".join(lines) + "\n")


def write_step(path, name, shapes):
    """Write ISO 10303 solids with analytic planes and shared edges."""
    entries = []

    def add(form):
        entries.append(form)
        return f"#{len(entries)}"

    application = add("APPLICATION_CONTEXT('mechanical design')")
    add(
        f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{application})"
    )
    context = add(f"PRODUCT_CONTEXT('',{application},'mechanical')")
    product = add(f"PRODUCT('{name}','{name}','',({context}))")
    definition = add(f"PRODUCT_DEFINITION_FORMATION('','',{product})")
    product_context = add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{application},'design')")
    design = add(f"PRODUCT_DEFINITION('design','',{definition},{product_context})")
    shape_definition = add(f"PRODUCT_DEFINITION_SHAPE('','',{design})")
    mm = add("(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.))")
    rad = add("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
    sr = add("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
    tolerance = add(
        f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.00001),{mm},'distance_accuracy_value','')"
    )
    space = add(
        "(GEOMETRIC_REPRESENTATION_CONTEXT(3) "
        f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({tolerance})) "
        f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({mm},{rad},{sr})) REPRESENTATION_CONTEXT('','3D'))"
    )
    zero = add("CARTESIAN_POINT('',(0.,0.,0.))")
    zdir = add("DIRECTION('',(0.,0.,1.))")
    xdir = add("DIRECTION('',(1.,0.,0.))")
    position = add(f"AXIS2_PLACEMENT_3D('',{zero},{zdir},{xdir})")
    solids, styles = [position], []

    def direction(values):
        length = math.hypot(*values)
        return add(f"DIRECTION('',({','.join(f'{v / length:.9f}' for v in values)}))")

    def subtract(a, b):
        return tuple(x - y for x, y in zip(a, b, strict=True))

    for vertices, faces, color in shapes:
        refs = [
            add(f"CARTESIAN_POINT('',({','.join(f'{v:.7f}' for v in xyz)}))") for xyz in vertices
        ]
        corners = [add(f"VERTEX_POINT('',{ref})") for ref in refs]
        edges = {}
        sides = []
        for face in faces:
            uses = []
            for i, j in zip(face, (*face[1:], face[0]), strict=True):
                low, high = sorted((i, j))
                if (low, high) not in edges:
                    axis = direction(subtract(vertices[high], vertices[low]))
                    vector = add(f"VECTOR('',{axis},1.)")
                    line = add(f"LINE('',{refs[low]},{vector})")
                    edges[low, high] = add(
                        f"EDGE_CURVE('',{corners[low]},{corners[high]},{line},.T.)"
                    )
                edge_direction = ".T." if i == low else ".F."
                uses.append(add(f"ORIENTED_EDGE('',*,*,{edges[low, high]},{edge_direction})"))
            loop = add(f"EDGE_LOOP('',({','.join(uses)}))")
            boundary = add(f"FACE_OUTER_BOUND('',{loop},.T.)")
            a, b, c = (vertices[i] for i in face[:3])
            u = subtract(b, a)
            v = subtract(c, a)
            normal = (
                u[1] * v[2] - u[2] * v[1],
                u[2] * v[0] - u[0] * v[2],
                u[0] * v[1] - u[1] * v[0],
            )
            placement = add(
                f"AXIS2_PLACEMENT_3D('',{refs[face[0]]},{direction(normal)},{direction(u)})"
            )
            plane = add(f"PLANE('',{placement})")
            sides.append(add(f"ADVANCED_FACE('',({boundary}),{plane},.T.)"))
        shell = add(f"CLOSED_SHELL('',({','.join(sides)}))")
        solid = add(f"MANIFOLD_SOLID_BREP('',{shell})")
        solids.append(solid)
        rgb = add(f"COLOUR_RGB('',{','.join(map(str, color))})")
        fill_color = add(f"FILL_AREA_STYLE_COLOUR('',{rgb})")
        fill = add(f"FILL_AREA_STYLE('',({fill_color}))")
        surface_fill = add(f"SURFACE_STYLE_FILL_AREA({fill})")
        surface = add(f"SURFACE_SIDE_STYLE('',({surface_fill}))")
        usage = add(f"SURFACE_STYLE_USAGE(.BOTH.,{surface})")
        appearance = add(f"PRESENTATION_STYLE_ASSIGNMENT(({usage}))")
        styles.append(add(f"STYLED_ITEM('',({appearance}),{solid})"))
    representation = add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',({','.join(solids)}),{space})")
    add(f"SHAPE_DEFINITION_REPRESENTATION({shape_definition},{representation})")
    add(f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',({','.join(styles)}),{space})")
    data = "\n".join(f"#{i}={row};" for i, row in enumerate(entries, 1))
    path.write_text(
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('DDW F1 geometry'),'2;1');\n"
        f"FILE_NAME('{path.name}','2026-12-14T00:00:00',('school29.ru'),(''),"
        "'F1 mechanics','','');\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
        f"{data}\nENDSEC;\nEND-ISO-10303-21;\n"
    )


def barrier_jack(body, mouth, pins):
    """A hollow modular housing with inset shoulder, keyed latch cavity and contacts."""
    left, right, front, back, h = body
    width, bottom, top = mouth
    x = (left + right) / 2
    span = right - left
    wall = (span - width) / 2
    mid = (front + back) / 2
    depth = back - front
    shapes = [
        box((left + wall / 2, mid, h / 2), (wall, depth, h), BLACK),
        box((right - wall / 2, mid, h / 2), (wall, depth, h), BLACK),
        box((x, mid, (h + top) / 2), (width, depth, h - top), BLACK),
        box((x, mid, 0.95), (width, depth, 1.9), BLACK),
        box((x, back - 0.55, (bottom + top) / 2), (width, 1.1, top - bottom), PLASTIC),
    ]
    for d in (-1, 1):
        shapes += [
            box(
                (x + d * (width + 4.0) / 4, mid, (bottom + 1.9) / 2),
                ((width - 4.0) / 2, depth, bottom - 1.9),
                PLASTIC,
            )
        ]
    for xpos in pins:
        shapes += [
            box((xpos, front + 2.8, top - 0.4), (0.4, 4.8, 0.35), GOLD),
            box((xpos, front + 5, top - 0.7), (0.4, 0.5, 0.65), GOLD),
        ]
    return shapes


def power_terminal():
    """The local YK-441 model uses the envelope from drawing 8YK0001-L41."""
    # STEP and footprint use opposite local Y axes. Keep the longer side of
    # the housing over the wire-entry edge of the board, as in the courtyard.
    mid_y = -4.4
    shapes = [box((4.75, mid_y, 5.1), (20.5, 17.6, 10.2), BLACK)]
    for x in (-5.0, 4.75, 14.5):
        shapes.append(box((x, mid_y, 12.25), (1.0, 17.6, 4.1), BLACK))
    for x in (0, 9.5):
        shapes.extend(
            (
                box((x, -0.9, 10.9), (6.0, 8.0, 1.4), GOLD),
                tube((x, -0.9, 12.6), 2.45, 1.75, STEEL),
                box((x, 0, -2.3), (1.2, 0.8, 5.4), GOLD),
            )
        )
    return shapes


def horizontal_capacitor():
    """A radial can with formed 7.5 mm leads, shown at its assembly height."""
    count = 48
    ring = [
        (math.cos(2 * math.pi * index / count) * 9, 9.5 + math.sin(2 * math.pi * index / count) * 9)
        for index in range(count)
    ]
    vertices = [(x, y, z) for x in (4, 44) for y, z in ring]
    faces = [tuple(reversed(range(count))), tuple(range(count, 2 * count))]
    for index in range(count):
        nxt = (index + 1) % count
        faces.append((index, nxt, nxt + count, index + count))
    shapes = [(vertices, faces, BLUE)]
    for y in (-3.75, 3.75):
        shapes.extend(
            (
                tube((0, y, 4.0), 0.42, 9.8, STEEL),
                box((2.5, y, 8.5), (5.0, 0.84, 0.84), STEEL),
            )
        )
    return shapes


def model_entries():
    return {
        "Barrier_YK441": power_terminal(),
        "CE2_Horizontal_18x40": horizontal_capacitor(),
        "Fuse_5x20_2xKLS5-266": [
            box((7.5, 0, 5), (10.4, 5.2, 5.2), PLASTIC),
            *(box((x, 0, 5), (4.8, 6.5, 5.4), STEEL) for x in (0, 15)),
            *(box((x, 0, -0.1), (0.40, 1.20, 2.3), STEEL) for x in (-2.6, 2.6, 12.4, 17.6)),
        ],
        "Evercom_5301-4P4C": barrier_jack(
            (-3.71, 7.39, -14.25, 3.75, 11.45), (7.65, 3.5, 9.25), [1.27 * i for i in range(4)]
        ),
        "KLS_TJ1A-6P6C": barrier_jack(
            (-6.1, 6.1, -6, 7, 11.2), (9.15, 3.5, 9.3), [-2.55 + 1.02 * i for i in range(6)]
        ),
        "ESP32-S3-DevKitC-1_N8R8": [
            box((11.43, -27.6, 10.8), (25.4, 69.35, 1.6), (0.065, 0.11, 0.11))
        ],
        "WIZ850io_12Pin": [box((10.16, -4.75, 10.8), (23, 27.7, 1.6), PCB)],
    }


def build_models():
    for name, shapes in model_entries().items():
        write_wrl(MODELS / f"{name}.wrl", shapes)
        write_step(MODELS / f"{name}.step", name, shapes)


if __name__ == "__main__":
    build_models()
