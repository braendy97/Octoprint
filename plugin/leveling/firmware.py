"""Pure Knutwurst command planner.

No serial port, network client or OctoPrint connection.
Commands are strings for offline simulation only.
"""

from .safety import SafetyError, require


def number(value):
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0"


class FirmwarePlanner:
    def __init__(self, profile):
        self.profile = profile
        self.bounds = profile["firmware_bounds_mm"]

    def check_position(self, x, y, z):
        for axis, value in (("x", x), ("y", y), ("z", z)):
            low, high = self.bounds[axis]

            require(
                low <= value <= high,
                f"{axis.upper()} outside firmware bounds"
            )

    def home(self):
        # Disable compensation before and after homing.
        # The firmware restores the previous leveling status on G28.
        return (
            "M420 S0",
            "G21",
            "G90",
            "G28",
            "M400",
            "M420 S0",
            "M114",
        )

    def goto(self, current, x, y, z):
        self.check_position(*current)
        self.check_position(x, y, z)

        clearance = self.profile[
            "firmware_reference_heights_mm"
        ]["travel"]

        lift = max(current[2], clearance, z)

        self.check_position(current[0], current[1], lift)

        return (
            "G90",
            f"G1 Z{number(lift)} F300",
            "M400",
            f"G1 X{number(x)} Y{number(y)} F1800",
            "M400",
            f"G1 Z{number(z)} F120",
            "M400",
            "M114",
        )

    def z_move(self, current, z):
        self.check_position(current[0], current[1], z)

        return (
            "G90",
            f"G1 Z{number(z)} F60",
            "M400",
            "M114",
        )

    def mesh_point(self, i, j, value):
        if type(i) is not int or type(j) is not int:
            raise SafetyError("Integer mesh indices required")

        if not 0 <= i < 5 or not 0 <= j < 5:
            raise SafetyError("Invalid mesh index")

        return f"G29 S3 I{i} J{j} Z{number(value)}"

    def mesh_offset(self, value):
        return f"G29 S4 Z{number(value)}"

    def temperature(self, tool, bed):
        return (
            f"M104 S{tool}",
            f"M140 S{bed}",
        )
