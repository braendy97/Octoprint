"""Pure offline geometry and mesh draft validation."""

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import json
import math


PROFILE_PATH = (
    Path(__file__).parent
    / "profiles"
    / "mega_x_knutwurst.json"
)

Z_STEPS = (
    Decimal("0.01"),
    Decimal("0.02"),
    Decimal("0.10"),
)


def load_profile(path=PROFILE_PATH):
    with Path(path).open(encoding="utf-8") as handle:
        profile = json.load(handle)

    if profile["schema_version"] != 1:
        raise ValueError("Unsupported profile version")

    return profile


@dataclass(frozen=True)
class MeshPoint:
    index: int
    i: int
    j: int
    x: float
    y: float


def finite_number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a measurement")

    if not isinstance(value, (int, float)):
        raise ValueError("Numeric value required")

    if not math.isfinite(value):
        raise ValueError("Non-finite measurement")

    return float(value)


def axis_values(values, bounds):
    result = tuple(finite_number(value) for value in values)
    low, high = map(finite_number, bounds)

    if low >= high:
        raise ValueError("Invalid axis limits")

    if len(result) < 2:
        raise ValueError("Insufficient grid points")

    if any(a >= b for a, b in zip(result, result[1:])):
        raise ValueError("Grid must be strictly increasing")

    if any(not low <= value <= high for value in result):
        raise ValueError("Grid outside firmware bounds")

    return result


def mesh_points(profile):
    mesh = profile["mesh"]
    bounds = profile["firmware_bounds_mm"]

    if mesh["order"] != "zigzag" or mesh["index_base"] != 0:
        raise ValueError("Unsupported mesh ordering")

    xs = axis_values(mesh["x"], bounds["x"])
    ys = axis_values(mesh["y"], bounds["y"])

    result = []

    for j, y in enumerate(ys):
        indices = range(len(xs))

        if j % 2:
            indices = reversed(range(len(xs)))

        for i in indices:
            result.append(
                MeshPoint(len(result), i, j, xs[i], y)
            )

    return tuple(result)


def four_points(profile, include_center=False):
    result = []

    names = ("A", "B", "C", "D", "M") if include_center else (
        "A", "B", "C", "D"
    )

    bounds = profile["firmware_bounds_mm"]

    for name in names:
        x, y = map(finite_number, profile["four_point"][name])

        if not bounds["x"][0] <= x <= bounds["x"][1]:
            raise ValueError("Four-point X outside bounds")

        if not bounds["y"][0] <= y <= bounds["y"][1]:
            raise ValueError("Four-point Y outside bounds")

        result.append((name, x, y))

    return tuple(result)


def motor_steps(step_mm, steps_per_mm):
    try:
        step = Decimal(str(step_mm))
    except Exception as exc:
        raise ValueError("Invalid Z step") from exc

    if not step.is_finite() or step not in Z_STEPS:
        raise ValueError("Unsupported Z step")

    if type(steps_per_mm) is not int or steps_per_mm <= 0:
        raise ValueError("Invalid motor configuration")

    steps = step * steps_per_mm

    if steps != steps.to_integral_value():
        raise ValueError("Non-integral motor step")

    return int(steps)


class MeshDraft:
    """Measurements only; never generates or sends G-code."""

    def __init__(self, profile):
        self.points = mesh_points(profile)
        self._allowed = {
            (point.i, point.j) for point in self.points
        }
        self._values = {}

    def record(self, i, j, value):
        if type(i) is not int or type(j) is not int:
            raise ValueError("Integer mesh indices required")

        key = (i, j)

        if key not in self._allowed:
            raise ValueError("Unknown mesh point")

        if key in self._values:
            raise ValueError("Point already recorded")

        self._values[key] = finite_number(value)

    @property
    def completed(self):
        return len(self._values)

    @property
    def total(self):
        return len(self.points)

    @property
    def complete(self):
        return self._allowed == self._values.keys()

    @property
    def progress(self):
        return self.completed / self.total

    @property
    def all_zero(self):
        return self.complete and all(
            value == 0 for value in self._values.values()
        )

    def partial_snapshot(self):
        return tuple(
            (point.i, point.j, self._values[(point.i, point.j)])
            for point in self.points
            if (point.i, point.j) in self._values
        )

    def snapshot(self):
        if not self.complete:
            raise ValueError("Incomplete mesh")

        return tuple(
            (point.i, point.j, self._values[(point.i, point.j)])
            for point in self.points
        )

    def firmware_validity_candidate(self):
        # Firmware nonzero validity is not a safety approval.
        return self.complete and not self.all_zero
