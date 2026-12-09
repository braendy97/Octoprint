"""Candidate bounded movement sequences.

Each physical leg is individually verified before the
following leg may begin.

The production profile is not physically approved.
This module is not connected to the active HTTP controller.
"""

from copy import deepcopy
from dataclasses import dataclass
import math

from .core import four_points, mesh_points
from .firmware import FirmwarePlanner, number
from .safety import SafetyError, require, validate_measurement


REQUIRED_APPROVALS = frozenset({
    "approved",
    "coordinates_verified",
    "clearance_verified",
    "runtime_limits_verified",
    "fine_steps_verified",
})


def position_tuple(value):
    require(
        isinstance(value, (tuple, list))
        and len(value) == 3,
        "Expected three-dimensional position",
    )

    require(
        all(
            type(item) in (float, int)
            and math.isfinite(item)
            for item in value
        ),
        "Invalid position values",
    )

    return tuple(float(item) for item in value)


def verify_position(actual, expected):
    actual = position_tuple(actual)
    expected = position_tuple(expected)

    require(
        all(
            abs(a - b) <= 0.004
            for a, b in zip(actual, expected)
        ),
        "Position verification failed",
    )

    return actual


@dataclass(frozen=True)
class MotionLeg:
    kind: str
    expected: tuple
    commands: tuple


class MotionPlanner:

    def __init__(self, profile):
        self.profile = deepcopy(profile)
        self.firmware = FirmwarePlanner(self.profile)

        self.clearance = self.profile[
            "firmware_reference_heights_mm"
        ]["travel"]

        self.allowed_xy = {
            (float(x), float(y))
            for _, x, y in four_points(
                self.profile,
                include_center=True,
            )
        }

        self.allowed_xy.update(
            (float(point.x), float(point.y))
            for point in mesh_points(self.profile)
        )

    def approved(self):
        approvals = self.profile.get(
            "physical_acceptance", {}
        )

        return all(
            approvals.get(name) is True
            for name in REQUIRED_APPROVALS
        )

    def _leg(self, kind, expected, command):
        self.firmware.check_position(*expected)

        return MotionLeg(
            kind,
            expected,
            (
                "G90",
                command,
                "M400",
                "M114",
            ),
        )

    def goto(self, current, target):
        current = position_tuple(current)
        target = position_tuple(target)

        self.firmware.check_position(*current)
        self.firmware.check_position(*target)

        x, y, z = target

        require(
            (x, y) in self.allowed_xy,
            "Target not a configured leveling point",
        )

        validate_measurement(z)

        lift = max(
            current[2],
            self.clearance,
            z,
        )

        legs = []

        raised = (current[0], current[1], lift)

        if raised != current:
            legs.append(
                self._leg(
                    "LIFT",
                    raised,
                    f"G1 Z{number(lift)} F300",
                )
            )

        travelled = (x, y, lift)

        if travelled != raised:
            legs.append(
                self._leg(
                    "XY",
                    travelled,
                    f"G1 X{number(x)} Y{number(y)} F1800",
                )
            )

        if target != travelled:
            legs.append(
                self._leg(
                    "LOWER",
                    target,
                    f"G1 Z{number(z)} F120",
                )
            )

        return tuple(legs)

    def adjust(self, current, step, direction):
        current = position_tuple(current)
        self.firmware.check_position(*current)

        require(
            type(step) in (float, int)
            and step in self.profile["z_step_options_mm"],
            "Unsupported Z step",
        )

        require(
            type(direction) is int
            and direction in (-1, 1),
            "Invalid Z direction",
        )

        require(
            current[:2] in self.allowed_xy,
            "Not at a configured leveling point",
        )

        target_z = round(
            current[2] + direction * step,
            3,
        )

        validate_measurement(target_z)

        return (
            self._leg(
                "ADJUST",
                (*current[:2], target_z),
                f"G1 Z{number(target_z)} F60",
            ),
        )

    def exit_lift(self, current):
        current = position_tuple(current)
        self.firmware.check_position(*current)

        height = self.profile[
            "firmware_reference_heights_mm"
        ]["exit"]

        target = (*current[:2], max(current[2], height))

        if target == current:
            return ()

        return (
            self._leg(
                "EXIT_LIFT",
                target,
                f"G1 Z{number(target[2])} F300",
            ),
        )


class MotionCoordinator:
    """Candidate orchestration with injected guarded exchange.

    The exchange must establish completed motion and a
    transaction-correlated position response. Returning
    an arbitrary cached position is not sufficient.

    This class does not register an OctoPrint sender.
    """

    def __init__(
        self,
        profile,
        guard,
        read_position,
        exchange,
    ):
        self.planner = MotionPlanner(profile)

        require(
            all(
                callable(item)
                for item in (
                    guard, read_position, exchange
                )
            ),
            "Missing motion dependencies",
        )

        self.guard = guard
        self.read_position = read_position
        self.exchange = exchange

    def _check(self):
        require(
            self.planner.approved(),
            "Physical acceptance not complete",
        )

        require(
            self.guard() is True,
            "Motion safety guard rejected operation",
        )

    def _run(self, start, legs):
        verified = start

        for leg in legs:
            self._check()

            # Verify the starting position again
            # immediately before issuing the next leg.
            verify_position(
                self.read_position(),
                verified,
            )

            self._check()

            response = self.exchange(
                leg.commands,
                leg.expected,
            )

            self._check()

            verified = verify_position(
                response,
                leg.expected,
            )

        self._check()
        return verified

    def goto(self, target):
        self._check()
        start = position_tuple(self.read_position())
        legs = self.planner.goto(start, target)
        return self._run(start, legs)

    def adjust(self, step, direction):
        self._check()
        start = position_tuple(self.read_position())
        legs = self.planner.adjust(
            start, step, direction
        )
        return self._run(start, legs)

    def lift(self):
        self._check()
        start = position_tuple(self.read_position())
        legs = self.planner.exit_lift(start)
        return self._run(start, legs)
