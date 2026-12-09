"""Strict parsers for Knutwurst 1.6.0 report formats.

Source:
Marlin/src/gcode/bedlevel/mbl/G29.cpp
Marlin/src/feature/bedlevel/mbl/mesh_bed_leveling.cpp
Marlin/src/feature/bedlevel/bedlevel.cpp

These parsers do not transmit commands or mutate the printer.
A report is RAM state, not independent EEPROM verification.
"""

from dataclasses import dataclass
from decimal import Decimal
import re

from .transport import ERROR


class ReportError(ValueError):
    pass


SIGNED = re.compile(r"[+-]\d+\.\d{5}")
NUMBER = r"[+-]?\d+\.\d{5}"

MESH_HEADER = re.compile(
    r"Mesh Bed Leveling (ON|OFF)",
    re.IGNORECASE
)

MESH_EMPTY = re.compile(
    r"Mesh Bed Leveling has no data\.",
    re.IGNORECASE
)

GEOMETRY = re.compile(
    r"5x5 mesh\. Z offset:\s*(" + NUMBER + r")"
)


@dataclass(frozen=True)
class MeshReport:
    present: bool
    active: bool
    offset: Decimal | None
    values: tuple[Decimal, ...]

    def at(self, i, j):
        if not self.present:
            raise ReportError("No mesh available")

        if (
            type(i) is not int
            or type(j) is not int
            or not 0 <= i < 5
            or not 0 <= j < 5
        ):
            raise ReportError("Invalid mesh index")

        return self.values[j * 5 + i]

    def snapshot(self):
        if not self.present:
            raise ReportError(
                "Absent mesh cannot be treated as measured"
            )

        return {
            "values": [float(value) for value in self.values],
            "offset": float(self.offset)
        }


def normalize(line):
    if not isinstance(line, str):
        raise ReportError("Unexpected report line type")

    line = line.strip()

    if line.startswith("echo:"):
        line = line[len("echo:"):].strip()

    return line


def parse_mesh_report(lines):
    if isinstance(lines, (str, bytes)):
        raise ReportError("Expected iterable of report lines")

    prepared = []

    for line in lines:
        if len(prepared) >= 100:
            raise ReportError("Report too long")

        text = normalize(line)

        if len(text) > 1024:
            raise ReportError("Report line too long")

        if ERROR.search(text):
            raise ReportError("Firmware reported an error")

        if text:
            prepared.append(text)

    headers = [
        index
        for index, text in enumerate(prepared)
        if text.startswith("Mesh Bed Leveling ")
    ]

    if len(headers) != 1:
        raise ReportError(
            "Missing or ambiguous mesh report"
        )

    index = headers[0]
    header = prepared[index]

    # G29 S0 cannot distinguish every invalid or empty
    # internal mesh representation. Do not invent values.
    if MESH_EMPTY.fullmatch(header):
        trailing = prepared[index + 1:]

        if any(
            "mesh. Z offset:" in line
            or line == "Measured points:"
            for line in trailing
        ):
            raise ReportError("Conflicting empty mesh report")

        return MeshReport(False, False, None, ())

    match = MESH_HEADER.fullmatch(header)

    if not match:
        raise ReportError("Unknown mesh status")

    active = match.group(1).upper() == "ON"
    remaining = prepared[index + 1:]

    if len(remaining) < 8:
        raise ReportError("Truncated mesh table")

    geometry = GEOMETRY.fullmatch(remaining[0])

    if not geometry:
        raise ReportError("Unexpected mesh dimensions or offset")

    offset = Decimal(geometry.group(1))

    if remaining[1] != "Measured points:":
        raise ReportError("Missing measured points heading")

    if remaining[2].split() != ["0", "1", "2", "3", "4"]:
        raise ReportError("Invalid mesh column indices")

    values = []

    for row in range(5):
        tokens = remaining[row + 3].split()

        if len(tokens) != 6:
            raise ReportError("Invalid mesh row width")

        if tokens[0] != str(row):
            raise ReportError("Unexpected mesh row index")

        for token in tokens[1:]:
            if not SIGNED.fullmatch(token):
                raise ReportError(
                    "Missing or invalid mesh value"
                )

            values.append(Decimal(token))

    for text in remaining[8:]:
        if (
            re.match(r"^\d+\s+[+-]", text)
            or text == "Measured points:"
            or GEOMETRY.fullmatch(text)
        ):
            raise ReportError("Duplicate mesh data")

    if not any(values):
        raise ReportError(
            "All-zero table is inconsistent with valid mesh"
        )

    return MeshReport(
        True, active, offset, tuple(values)
    )


def parse_leveling_status(lines):
    states = []

    for raw in lines:
        text = normalize(raw)

        if ERROR.search(text):
            raise ReportError("Firmware reported an error")

        match = re.fullmatch(
            r"Bed Leveling (ON|OFF)",
            text,
            re.IGNORECASE
        )

        if match:
            states.append(
                match.group(1).upper() == "ON"
            )

    if len(states) != 1:
        raise ReportError(
            "Missing or ambiguous leveling status"
        )

    return states[0]


def verify_mesh_readback(report, expected, tolerance="0.00001"):
    if not isinstance(report, MeshReport):
        raise ReportError("Expected parsed mesh report")

    if not report.present:
        raise ReportError("No reported mesh to verify")

    if report.active:
        raise ReportError("Mesh compensation is active")

    if (
        not isinstance(expected, dict)
        or set(expected) != {"values", "offset"}
        or not isinstance(expected["values"], (tuple, list))
        or len(expected["values"]) != 25
    ):
        raise ReportError("Invalid expected mesh")

    try:
        limit = Decimal(str(tolerance))

        if (
            not limit.is_finite()
            or limit < 0
            or limit > Decimal("0.00005")
        ):
            raise ReportError("Invalid readback tolerance")

        wanted = tuple(
            Decimal(str(value))
            for value in expected["values"]
        )

        offset = Decimal(str(expected["offset"]))

    except ReportError:
        raise

    except Exception as exc:
        raise ReportError("Invalid numerical mesh data") from exc

    if not all(
        item.is_finite()
        for item in (*wanted, offset)
    ):
        raise ReportError("Nonfinite expected mesh")

    for index, (actual, target) in enumerate(
        zip(report.values, wanted)
    ):
        if abs(actual - target) > limit:
            raise ReportError(
                f"Mesh readback mismatch at {index % 5},"
                f"{index // 5}"
            )

    if abs(report.offset - offset) > limit:
        raise ReportError("Mesh offset mismatch")

    return True
