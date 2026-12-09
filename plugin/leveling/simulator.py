"""Deterministic printer simulation, without hardware transport."""

from copy import deepcopy

from .core import load_profile
from .firmware import FirmwarePlanner
from .safety import require, temperature_stable


class SimPrinter:
    simulation_only = True

    def __init__(self, profile=None):
        self.profile = profile or load_profile()
        self.planner = FirmwarePlanner(self.profile)

        self.connected = True
        self.printing = False
        self.paused = False
        self.operational = True
        self.soft_endstops = True
        self.absolute = True
        self.units_mm = True
        self.offsets_zero = True
        self.homed = False

        self.position = (0.0, 0.0, 0.0)
        self.epoch = 0

        self.actual = (20, 20)
        self.targets = (0, 0)

        self.mesh = {
            "values": [0.0] * 25,
            "offset": 0.0,
        }

        self.eeprom = deepcopy(self.mesh)
        self.active = False

        self.mesh_saved = False
        self.commands = []
        self.fail_on = None

    def ready(self):
        return (
            self.connected
            and self.operational
            and not self.printing
            and not self.paused
            and self.soft_endstops
            and self.absolute
            and self.units_mm
            and self.offsets_zero
        )

    def require_ready(self):
        require(self.ready(), "Printer state not safe")

    def stable(self):
        return temperature_stable(
            self.actual, self.targets
        )

    def external_change(self, **changes):
        allowed = {
            "connected", "printing", "paused",
            "operational", "soft_endstops",
            "absolute", "units_mm", "offsets_zero",
            "homed", "position",
        }

        if not set(changes).issubset(allowed):
            raise ValueError("Unknown external state")

        for key, value in changes.items():
            setattr(self, key, value)

        self.epoch += 1

    def _emit(self, *commands):
        for command in commands:
            self.require_ready()

            if self.fail_on and command.startswith(self.fail_on):
                self.fail_on = None
                self.connected = False
                self.homed = False
                self.epoch += 1
                raise RuntimeError(
                    "Simulated connection loss"
                )

            self.commands.append(command)

    def home(self):
        self.require_ready()
        self.active = False

        self._emit(*self.planner.home())

        self.position = (0.0, 0.0, 0.0)
        self.homed = True
        self.active = False

    def goto(self, x, y, z):
        self.require_ready()
        require(self.homed, "Printer not homed")
        require(not self.active, "Mesh compensation active")
        require(self.stable(), "Temperature not stable")

        self._emit(
            *self.planner.goto(self.position, x, y, z)
        )

        self.position = (float(x), float(y), float(z))

    def move_z(self, z):
        self.require_ready()
        require(self.homed, "Printer not homed")
        require(not self.active, "Mesh compensation active")
        require(self.stable(), "Temperature not stable")

        self._emit(
            *self.planner.z_move(self.position, z)
        )

        self.position = (
            self.position[0],
            self.position[1],
            float(z)
        )

    def lift(self):
        height = self.profile[
            "firmware_reference_heights_mm"
        ]["exit"]

        self.move_z(max(self.position[2], height))

    def set_temperature(self, tool, bed):
        self._emit(
            *self.planner.temperature(tool, bed)
        )

        self.targets = (tool, bed)

    def settle(self):
        """Test-only simulation of reaching temperatures."""
        self.actual = tuple(
            target if target else 20
            for target in self.targets
        )

    def disable_mesh(self):
        self._emit("M420 S0")
        self.active = False

    def read_mesh(self):
        # The simulated readback has full precision.
        # Real serial response parsing must be validated separately.
        self._emit("G29 S0")
        return deepcopy(self.mesh)

    def write_point(self, i, j, value):
        require(not self.active, "Disable mesh before writing")

        self._emit(
            self.planner.mesh_point(i, j, value)
        )

        self.mesh["values"][j * 5 + i] = float(value)

    def write_offset(self, value):
        require(not self.active, "Disable mesh before writing")

        self._emit(self.planner.mesh_offset(value))
        self.mesh["offset"] = float(value)

    def activate_mesh(self):
        require(
            any(self.mesh["values"]),
            "Firmware rejects all-zero mesh"
        )

        self._emit("M420 S1")
        self.active = True

    def save_eeprom(self):
        self._emit("M500")
        self.eeprom = deepcopy(self.mesh)
        self.mesh_saved = True
