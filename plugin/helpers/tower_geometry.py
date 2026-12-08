
import os
import struct
import pathlib

from collections import Counter

GRID = 0.4
STAGE_CELLS = 18
BASE_CELLS = 2

FONT = {
    "0": ("111","101","101","101","111"),
    "1": ("010","110","010","010","111"),
    "2": ("111","001","111","100","111"),
    "3": ("111","001","111","001","111"),
    "4": ("101","101","111","001","001"),
    "5": ("111","100","111","001","111"),
    "6": ("111","100","111","101","111"),
    "7": ("111","001","001","001","001"),
    "8": ("111","101","111","101","111"),
    "9": ("111","101","111","001","111")
}

FACES = (
    ((-1,0,0), ((0,0,0),(0,0,1),(0,1,1),(0,1,0))),
    ((1,0,0),  ((1,0,0),(1,1,0),(1,1,1),(1,0,1))),
    ((0,-1,0), ((0,0,0),(1,0,0),(1,0,1),(0,0,1))),
    ((0,1,0),  ((0,1,0),(0,1,1),(1,1,1),(1,1,0))),
    ((0,0,-1), ((0,0,0),(0,1,0),(1,1,0),(1,0,0))),
    ((0,0,1),  ((0,0,1),(1,0,1),(1,1,1),(0,1,1)))
)


def validate_temperatures(temperatures):

    temperatures = tuple(temperatures)

    if len(temperatures) not in (5, 9):
        raise ValueError("STAGE_COUNT_INVALID")

    if any(type(t) is not int for t in temperatures):
        raise ValueError("TEMPERATURE_TYPE_INVALID")

    # Geometry-only limits, not approved printer temperatures.

    if any(not 100 <= t <= 300 for t in temperatures):
        raise ValueError("LABEL_RANGE_INVALID")

    if any(
        a <= b for a, b in zip(
            temperatures, temperatures[1:]
        )
    ):
        raise ValueError("TEMPERATURE_ORDER_INVALID")

    return temperatures


def block(cells, x0, x1, y0, y1, z0, z1):

    cells.update(
        (x, y, z)
        for x in range(x0, x1)
        for y in range(y0, y1)
        for z in range(z0, z1)
    )


def label_cells(temperature, start_z):

    label = set()

    for index, digit in enumerate(str(temperature)):

        glyph = FONT[digit]

        for row, pattern in enumerate(glyph):

            for column, pixel in enumerate(pattern):

                if pixel == "1":

                    x = 7 + index * 8 + column * 2
                    z = start_z + 4 + (4 - row) * 2

                    block(
                        label,
                        x, x + 2,
                        3, 5,
                        z, z + 2
                    )

    return label


def generate(temperatures):

    temperatures = validate_temperatures(temperatures)

    cells = set()

    # Base: 30.4 x 12.0 x 0.8 mm.

    block(
        cells,
        0, 76,
        0, 30,
        0, BASE_CELLS
    )

    stages = []

    for index, temperature in enumerate(temperatures):

        z0 = BASE_CELLS + index * STAGE_CELLS
        z1 = z0 + STAGE_CELLS

        # Left column with raised temperature label.

        block(cells, 3, 33, 5, 25, z0, z1)

        # Right column.

        block(cells, 53, 68, 5, 25, z0, z1)

        # Unsupported bridge, 8 mm span.

        block(
            cells,
            33, 53,
            5, 25,
            z1 - 2, z1
        )

        # Incremental overhang, up to 2.4 mm.

        for level in range(8, STAGE_CELLS):

            extension = min(6, level - 7)

            block(
                cells,
                68, 68 + extension,
                5, 25,
                z0 + level,
                z0 + level + 1
            )

        label = label_cells(temperature, z0)

        assert label

        # Check that every label voxel next to the column
        # is connected to its backing surface.

        for x, y, z in label:
            if y == 4:
                assert (x, 5, z) in cells

        cells.update(label)

        stages.append({
            "stage": index + 1,
            "temperature_label": temperature,
            "z_start_mm": round(z0 * GRID, 3),
            "z_end_mm": round(z1 * GRID, 3),
            "label_voxels": len(label)
        })

    return cells, stages


def check_connected(cells):

    remaining = set(cells)

    first = remaining.pop()
    stack = [first]

    while stack:

        x, y, z = stack.pop()

        for direction, _ in FACES:

            dx, dy, dz = direction

            neighbor = (
                x + dx,
                y + dy,
                z + dz
            )

            if neighbor in remaining:
                remaining.remove(neighbor)
                stack.append(neighbor)

    if remaining:
        raise RuntimeError("DISCONNECTED_GEOMETRY")


def export_stl(path, cells):

    check_connected(cells)

    edge_counts = Counter()
    triangles = 0

    path = pathlib.Path(path)

    with path.open("wb") as file:

        header = b"OctoPi Heat-Tower geometry prototype"

        file.write(header.ljust(80, b"\0"))
        file.write(struct.pack("<I", 0))

        for x, y, z in sorted(cells):

            for normal, corners in FACES:

                dx, dy, dz = normal

                if (x + dx, y + dy, z + dz) in cells:
                    continue

                vertices = tuple(
                    (x + a, y + b, z + c)
                    for a, b, c in corners
                )

                for indices in ((0,1,2), (0,2,3)):

                    tri = tuple(
                        vertices[i] for i in indices
                    )

                    for a, b in (
                        (tri[0], tri[1]),
                        (tri[1], tri[2]),
                        (tri[2], tri[0])
                    ):

                        edge_counts[
                            tuple(sorted((a, b)))
                        ] += 1

                    values = list(normal)

                    for vertex in tri:

                        values.extend(
                            coordinate * GRID
                            for coordinate in vertex
                        )

                    file.write(
                        struct.pack(
                            "<12fH",
                            *values,
                            0
                        )
                    )

                    triangles += 1

        file.seek(80)

        file.write(struct.pack("<I", triangles))

    invalid_edges = sum(
        1 for count in edge_counts.values()
        if count != 2
    )

    if invalid_edges:
        raise RuntimeError(
            "NONMANIFOLD_EDGES=" + str(invalid_edges)
        )

    assert path.stat().st_size == 84 + 50 * triangles

    dimensions = []

    for axis in range(3):

        coordinates = [
            cell[axis] for cell in cells
        ]

        dimensions.append(
            round(
                (max(coordinates) - min(coordinates) + 1)
                * GRID,
                3
            )
        )

    return {
        "triangles": triangles,
        "closed_mesh": True,
        "connected_mesh": True,
        "dimensions_mm": dimensions,
        "solid_geometry_mm3": round(
            len(cells) * GRID ** 3, 3
        ),
        "file_bytes": path.stat().st_size
    }
