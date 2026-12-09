"""Read-only inspection of G-code for material planning.

No printer access, G-code rewriting or print authorization.
Native slicer metadata support is provisional until verified
against actual files from the installed slicers.
"""

import hashlib
import math
import re


META = re.compile(
    r"^\s*;\s*(MV_MATERIAL_TYPE|MV_FILAMENT_DIAMETER"
    r"|filament_type|filament_diameter|MATERIAL"
    r"|MATERIAL_DIAMETER)\s*[:=]\s*(.*?)\s*$",
    re.IGNORECASE,
)

HEAT = re.compile(
    r"^\s*(?:N\d+\s*)?(M104|M109|M140|M190)"
    r"(?=\s|[A-Z]|$)(.*)$",
    re.IGNORECASE,
)

HEAT_PREFIX = re.compile(
    r"^\s*(?:N\d+\s*)?M(?:104|109|140|190)(?!\d)",
    re.IGNORECASE,
)

PARAM = re.compile(
    r"([A-Z])\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))",
    re.IGNORECASE,
)

UNSUPPORTED_HEAT = re.compile(
    r"^\s*(?:N\d+\s*)?M(?:116|141|191|568)(?!\d)",
    re.IGNORECASE,
)

TOOL_CHANGE = re.compile(
    r"^\s*(?:N\d+\s*)?T(\d+)(?!\d)",
    re.IGNORECASE,
)

SLICER = re.compile(
    r"^\s*;\s*(?:generated\s+(?:with|by)\s+)?"
    r"(Cura_SteamEngine|OrcaSlicer|Orca Slicer)\b",
    re.IGNORECASE,
)

MAX_LINE_BYTES = 1024 * 1024
MAX_METADATA_VALUES = 32
MAX_DISTINCT_TARGETS = 256


def finite_number(value):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None

    if not math.isfinite(value):
        return None

    return value


def inspect_gcode(path, policy):
    digest = hashlib.sha256()
    materials = set()
    diameters = set()
    slicers = set()
    sources = set()
    issues = set()
    tool_targets = set()
    bed_targets = set()
    line_count = 0

    with open(path, "rb") as stream:
        while True:
            raw = stream.readline(MAX_LINE_BYTES + 1)

            if not raw:
                break

            if len(raw) > MAX_LINE_BYTES:
                raise ValueError("GCODE_LINE_TOO_LONG")

            digest.update(raw)
            line_count += 1

            try:
                line = raw.decode(
                    "utf-8-sig" if line_count == 1 else "utf-8"
                ).rstrip("\r\n")
            except UnicodeDecodeError:
                issues.add("INVALID_ENCODING")
                continue

            if "\x00" in line:
                issues.add("BINARY_CONTENT")
                continue

            slicer = SLICER.match(line)

            if slicer:
                name = slicer.group(1).lower()
                slicers.add(
                    "Cura" if name.startswith("cura")
                    else "OrcaSlicer"
                )

            meta = META.fullmatch(line)

            if meta:
                key = meta.group(1).upper()
                value = meta.group(2).strip()

                if key.startswith("MV_"):
                    sources.add("EXPLICIT_MV")
                else:
                    sources.add("NATIVE_PROVISIONAL")

                if key in (
                    "MV_MATERIAL_TYPE",
                    "FILAMENT_TYPE",
                    "MATERIAL",
                ):
                    material = policy.normalize_material(value)

                    if material is None:
                        issues.add("UNKNOWN_MATERIAL_VALUE")
                    else:
                        materials.add(material)

                else:
                    diameter = finite_number(value)

                    if diameter is None or diameter <= 0:
                        issues.add("INVALID_DIAMETER")
                    else:
                        diameters.add(diameter)

                if (
                    len(materials) > MAX_METADATA_VALUES
                    or len(diameters) > MAX_METADATA_VALUES
                ):
                    raise ValueError("TOO_MANY_METADATA_VALUES")

            command = line.split(";", 1)[0].strip()

            if not command:
                continue

            tool_change = TOOL_CHANGE.match(command)

            if tool_change and int(tool_change.group(1)) != 0:
                issues.add("MULTIPLE_TOOLS_UNSUPPORTED")

            if UNSUPPORTED_HEAT.match(command):
                issues.add("UNSUPPORTED_HEATING_COMMAND")

            heat = HEAT.fullmatch(command)

            if not heat:
                if HEAT_PREFIX.match(command):
                    issues.add("INVALID_HEATING_COMMAND")
                continue

            code = heat.group(1).upper()
            tail = heat.group(2).strip()
            parameters = {}
            cursor = 0
            valid = True

            for match in PARAM.finditer(tail):
                if tail[cursor:match.start()].strip():
                    valid = False
                    break

                key = match.group(1).upper()
                value = finite_number(match.group(2))

                if key in parameters or value is None:
                    valid = False
                    break

                parameters[key] = value
                cursor = match.end()

            if tail[cursor:].strip():
                valid = False

            if not valid:
                issues.add("INVALID_HEATING_COMMAND")
                continue

            allowed = (
                {"S", "R", "T"}
                if code in ("M104", "M109")
                else {"S", "R"}
            )

            if set(parameters) - allowed:
                issues.add("UNSUPPORTED_HEATING_PARAMETER")
                continue

            if parameters.get("T", 0) != 0:
                issues.add("MULTIPLE_TOOLS_UNSUPPORTED")
                continue

            if "R" in parameters and code in ("M104", "M140"):
                issues.add("UNSUPPORTED_HEATING_PARAMETER")
                continue

            targets = [
                parameters[key]
                for key in ("S", "R")
                if key in parameters
            ]

            if len(targets) != 1 or targets[0] < 0:
                issues.add("INVALID_HEATING_TARGET")
                continue

            collection = (
                tool_targets
                if code in ("M104", "M109")
                else bed_targets
            )

            collection.add(targets[0])

            if len(collection) > MAX_DISTINCT_TARGETS:
                raise ValueError("TOO_MANY_HEATING_TARGETS")

    if not line_count:
        issues.add("EMPTY_FILE")

    if len(materials) > 1:
        issues.add("CONFLICTING_MATERIAL")

    if len(diameters) > 1:
        issues.add("CONFLICTING_DIAMETER")

    if len(slicers) > 1:
        issues.add("CONFLICTING_SLICER")

    if not materials:
        issues.add("MATERIAL_UNKNOWN")

    if not diameters:
        issues.add("DIAMETER_UNKNOWN")

    if not any(target > 0 for target in tool_targets):
        issues.add("NO_POSITIVE_TOOL_TARGET")

    if "NATIVE_PROVISIONAL" in sources and "EXPLICIT_MV" not in sources:
        issues.add("NATIVE_METADATA_NOT_YET_VERIFIED")

    return {
        "status": "REVIEW" if issues else "INSPECTED",
        "sha256": digest.hexdigest(),
        "lines": line_count,
        "material": (
            next(iter(materials))
            if len(materials) == 1 else None
        ),
        "diameter": (
            next(iter(diameters))
            if len(diameters) == 1 else None
        ),
        "slicer": (
            next(iter(slicers))
            if len(slicers) == 1 else None
        ),
        "metadata_sources": sorted(sources),
        "tool_targets": sorted(tool_targets),
        "bed_targets": sorted(bed_targets),
        "issues": sorted(issues),
        "print_authorized": False,
    }