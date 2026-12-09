"""Typed machine operations over a marked transaction transport.

No production controller or HTTP endpoint is connected
to this class in this revision.
"""

import re

from .firmware import number
from .firmware_reports import (
    parse_mesh_report,
    parse_leveling_status,
)
from .motion_steps import verify_position
from .transport import parse_position
from .safety import validate_temperature
from .marked_transport import (
    MarkedTransport,
    TransactionError,
)


class MachineIO:

    def __init__(self, transport, comm, sender, guard):
        if not isinstance(transport, MarkedTransport):
            raise TypeError("Marked transport required")

        self.transport = transport
        self.comm = comm
        self.sender = sender
        self.guard = guard

    def _run(self, *commands, timeout=120):
        return self.transport.run(
            commands,
            self.comm,
            self.sender,
            self.guard,
            timeout=timeout,
        )

    @staticmethod
    def _position(result):
        positions = []

        for line in result.lines:
            position = parse_position(line)

            if position is not None:
                positions.append(position)

        if len(positions) != 1:
            raise TransactionError(
                "Missing or ambiguous position report"
            )

        return positions[0]

    def read_position(self):
        result, = self._run("M114")
        return self._position(result)

    def read_mesh(self):
        result, = self._run("G29 S0")
        return parse_mesh_report(result.lines)

    def leveling_active(self):
        result, = self._run("M420")
        return parse_leveling_status(result.lines)

    def firmware_info(self):
        result, = self._run("M115")

        lines = [
            line for line in result.lines
            if line.startswith("FIRMWARE_NAME:")
        ]

        if len(lines) != 1:
            raise TransactionError(
                "Missing firmware identity"
            )

        return lines[0]

    def exchange_motion(self, commands, expected):
        commands = tuple(commands)

        if (
            len(commands) != 4
            or commands[0] != "G90"
            or not commands[1].startswith("G1 ")
            or commands[2:] != ("M400", "M114")
        ):
            raise TransactionError(
                "Unexpected motion leg"
            )

        results = self._run(*commands)

        return verify_position(
            self._position(results[-1]),
            expected
        )

    def disable_mesh(self):
        result, = self._run("M420 S0")

        if parse_leveling_status(result.lines):
            raise TransactionError(
                "Mesh still active"
            )

    def activate_mesh(self):
        result, = self._run("M420 S1")

        if not parse_leveling_status(result.lines):
            raise TransactionError(
                "Mesh activation not confirmed"
            )

    def write_point(self, i, j, z):
        if (
            type(i) is not int
            or type(j) is not int
            or not 0 <= i < 5
            or not 0 <= j < 5
        ):
            raise TransactionError("Invalid mesh index")

        if type(z) not in (float, int):
            raise TransactionError("Invalid mesh value")

        # Verify the readback separately before saving.
        self._run(
            f"G29 S3 I{i} J{j} Z{number(z)}"
        )

    def write_offset(self, z):
        if type(z) not in (float, int):
            raise TransactionError("Invalid mesh offset")

        self._run(f"G29 S4 Z{number(z)}")

    def set_temperature(self, tool, bed):
        tool, bed = validate_temperature(tool, bed)

        self._run(
            f"M104 S{tool}",
            f"M140 S{bed}"
        )
