
"""Independent offline validation of Mega X calibration towers."""

import re
import hashlib

from decimal import Decimal as D

VERSION = "0.1.0-offline"

HEADER = "; OFFLINE ONLY - NO EXECUTABLE COMMANDS"

def require(condition, message):

    if not condition:
        raise ValueError(message)

def code(line):
    return line.split(";", 1)[0].strip().upper()

def commands(lines):
    return [c for line in lines if (c := code(line))]

def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def command_digest(lines):
    return digest("\n".join(commands(lines)))

def fmt(value):

    text = format(D(str(value)), "f")

    if "." in text:
        text = text.rstrip("0").rstrip(".")

    return text if text not in ("", "-0") else "0"

def decode(preview):

    require(
        isinstance(preview, str)
        and len(preview) <= 20_000_000,
        "INVALID_PREVIEW_SIZE_OR_TYPE"
    )

    lines = preview.splitlines()

    require(
        bool(lines) and lines[0] == HEADER,
        "INVALID_PREVIEW_HEADER"
    )

    require(
        all(line.startswith("; ") for line in lines[1:]),
        "EXECUTABLE_OR_INVALID_PREVIEW"
    )

    return [line[2:] for line in lines[1:]]

def parse(line):

    parts = line.split()

    require(bool(parts), "EMPTY_COMMAND")

    name = parts[0]
    params = {}

    for token in parts[1:]:

        match = re.fullmatch(
            r"([A-Z])([+-]?\d+(?:\.\d+)?)",
            token
        )

        require(
            match is not None,
            "INVALID_PARAMETER=" + token
        )

        axis, value = match.groups()

        require(
            axis not in params,
            "DUPLICATE_PARAMETER"
        )

        require(
            len(value) <= 20,
            "PARAMETER_TOO_LONG"
        )

        number = D(value)

        require(
            number.is_finite(),
            "NONFINITE_PARAMETER"
        )

        params[axis] = number

    return name, params

def expected_start(first, bed):

    return [
        "G21",
        "G90",
        "M82",
        "M107",
        f"M140 S{bed}",
        f"M190 S{bed}",
        f"M104 S{first}",
        f"M109 S{first}",
        "G28",
        "M420 S1",
        "M420 Z2.0",
        "G90",
        "M82",
        "G0 Z2 F200",
        "G0 X10 Y10 F3000",
        "G0 Z0.3 F200",
        "G92 E0",
        "G1 X80 E8 F500",
        "G92 E0",
        "G0 Z2 F200",
        "M400"
    ]

def expected_end(height):

    return [
        "M400",
        "M104 S0",
        "M140 S0",
        "M107",
        "G90",
        "M82",
        f"G0 Z{fmt(height + D('10'))} F200",
        "G0 X100 Y220 F3000",
        "M400",
        "M84"
    ]

def find_once(lines, marker):

    require(
        lines.count(marker) == 1,
        "MARKER_COUNT_INVALID=" + marker
    )

    return lines.index(marker)

def validate(result):

    require(
        result.get("offline_only") is True
        and result.get("print_approved") is False,
        "UNAPPROVED_SOURCE_STATE_REQUIRED"
    )

    for field in (
        "firmware_wait_behavior_verified",
        "thermal_protection_verified",
        "firmware_leveling_verified",
        "physical_clearance_verified"
    ):

        require(
            result.get(field) is False,
            "UNSUPPORTED_HARDWARE_APPROVAL=" + field
        )

    require(
        result.get("temperature_transitions_applied") is True,
        "TRANSITIONS_NOT_APPLIED"
    )

    temperatures = result["temperatures"]
    bed = result["bed_temperature"]

    require(
        isinstance(temperatures, list)
        and len(temperatures) in (5, 9),
        "INVALID_STAGE_COUNT"
    )

    require(
        all(
            type(t) is int and 190 <= t <= 230
            for t in temperatures
        ),
        "INVALID_NOZZLE_TEMPERATURE"
    )

    require(
        all(
            a > b for a, b in zip(
                temperatures, temperatures[1:]
            )
        ),
        "TEMPERATURES_NOT_DESCENDING"
    )

    require(
        type(bed) is int and 1 <= bed <= 60,
        "INVALID_BED_TEMPERATURE"
    )

    height = D("0.8") + len(temperatures) * D("7.2")

    layer_count = 4 + 36 * len(temperatures)

    require(
        result["stage_count"] == len(temperatures)
        and result["layer_count"] == layer_count
        and D(str(result["tower_height_mm"])) == height,
        "TOWER_DIMENSIONS_INVALID"
    )

    preview = result["preview"]

    require(
        isinstance(preview, str)
        and digest(preview) == result["preview_sha256"],
        "PREVIEW_HASH_MISMATCH"
    )

    lines = decode(preview)

    sb = find_once(lines, "; MV START BEGIN")
    se = find_once(lines, "; MV START END")
    bb = find_once(lines, "; MV PRINT BODY BEGIN")
    be = find_once(lines, "; MV PRINT BODY END")
    eb = find_once(lines, "; MV END BEGIN")
    ee = find_once(lines, "; MV END END")

    require(
        sb < se < bb < be < eb < ee,
        "INVALID_SECTION_ORDER"
    )

    for outside in (
        lines[:sb],
        lines[se+1:bb],
        lines[be+1:eb],
        lines[ee+1:]
    ):

        require(
            not commands(outside),
            "COMMAND_OUTSIDE_VALIDATED_SECTIONS"
        )

    require(
        commands(lines[sb+1:se])
        == expected_start(temperatures[0], bed),
        "START_SEQUENCE_MISMATCH"
    )

    require(
        commands(lines[eb+1:ee])
        == expected_end(height),
        "END_SEQUENCE_MISMATCH"
    )

    body = lines[bb+1:be]

    # Bekannter Zustand unmittelbar nach der Startsequenz.

    pos = {
        "X": D("80"),
        "Y": D("10"),
        "Z": D("2")
    }

    e = D("0")
    feed = D("200")
    debt = D("0")
    last_delta = D("0")

    targets = {
        4 + index * 36: temperature
        for index, temperature in enumerate(temperatures)
        if index > 0
    }

    layer = -1
    thermal = temperatures[0]

    deposits = {}
    transitions = []
    projected = []

    entered_model = False
    initialized = 0

    largest_feed = D("0")

    initial = [
        "M82",
        "G92 E0",
        "G92 E0",
        "G1 F1800 E-6"
    ]

    allowed = {
        "G0": set("XYZEF"),
        "G1": set("XYZEF"),
        "G92": {"E"},
        "M82": set(),
        "M106": {"S", "P"},
        "M107": {"P"}
    }

    i = 0

    while i < len(body):

        line = body[i]
        i += 1

        marker = re.fullmatch(
            r";LAYER:(\d+)\s*", line
        )

        if line.startswith(";LAYER:"):

            require(
                marker is not None,
                "INVALID_LAYER_MARKER"
            )

        if marker:

            new_layer = int(marker.group(1))

            require(
                new_layer == layer + 1
                and new_layer < layer_count,
                "INVALID_LAYER_SEQUENCE"
            )

            layer = new_layer

            if layer in targets:

                require(
                    pos["Z"] == D(layer + 1) * D("0.2"),
                    "PARK_LAYER_HEIGHT_MISMATCH"
                )

                require(
                    100 < pos["X"] < 200
                    and 100 < pos["Y"] < 200,
                    "PARK_START_OUTSIDE_MODEL"
                )

                require(
                    D("0") <= debt <= D("6"),
                    "PARK_RETRACTION_INVALID"
                )

                require(
                    i < len(body)
                    and body[i] == "; MV PARK TRANSITION BEGIN",
                    "PARK_BLOCK_MISSING"
                )

                i += 1
                block = []

                while (
                    i < len(body)
                    and body[i] != "; MV PARK TRANSITION END"
                ):

                    require(
                        bool(code(body[i])),
                        "INVALID_PARK_BLOCK_LINE"
                    )

                    block.append(code(body[i]))
                    i += 1

                require(
                    i < len(body),
                    "PARK_BLOCK_NOT_CLOSED"
                )

                i += 1

                target = targets[layer]
                extra = D("6") - debt
                lifted = pos["Z"] + D("3")

                require(
                    lifted < D("305"),
                    "PARK_HEIGHT_OUT_OF_BOUNDS"
                )

                # Den Sollablauf unabhaengig aus dem
                # tatsaechlichen Bewegungszustand ableiten.

                expected = ["M400"]

                if extra:

                    expected.append(
                        f"G1 E{fmt(e-extra)} F1800"
                    )

                expected.extend([
                    f"G0 Z{fmt(lifted)} F200",
                    "G0 X100 Y150 F6000",
                    "M400",
                    f"M109 R{target}",
                    f"G0 X{fmt(pos['X'])} Y{fmt(pos['Y'])} F6000",
                    f"G0 Z{fmt(pos['Z'])} F200"
                ])

                if extra:

                    expected.append(
                        f"G1 E{fmt(e)} F1800"
                    )

                expected.extend([
                    f"G1 F{fmt(feed)}",
                    "M400"
                ])

                require(
                    block == expected,
                    "PARK_SEQUENCE_OR_STATE_MISMATCH"
                )

                thermal = target

                transitions.append({
                    "layer": layer,
                    "temperature_c": target,
                    "state_restored": True
                })

            continue

        require(
            not line.startswith("; MV PARK"),
            "UNEXPECTED_PARK_BLOCK"
        )

        c = code(line)

        if not c:
            continue

        projected.append(c)

        name, params = parse(c)

        require(
            name in allowed,
            "COMMAND_NOT_ALLOWED=" + name
        )

        require(
            set(params) <= allowed[name],
            "PARAMETER_NOT_ALLOWED=" + name
        )

        if initialized < len(initial):

            require(
                c == initial[initialized],
                "BODY_INITIALIZATION_MISMATCH"
            )

            initialized += 1

        elif name in ("M82", "G92"):

            raise ValueError(
                "UNEXPECTED_MODE_OR_POSITION_RESET"
            )

        if name == "M82":
            continue

        if name == "G92":

            require(
                params == {"E": D("0")},
                "INVALID_EXTRUDER_RESET"
            )

            e = D("0")
            continue

        if name in ("M106", "M107"):

            require(
                params.get("P", D("0")) == 0,
                "UNSUPPORTED_FAN"
            )

            require(
                D("0") <= params.get("S", D("0")) <= D("255"),
                "FAN_SPEED_OUT_OF_BOUNDS"
            )

            continue

        if "F" in params:

            feed = params["F"]

            require(
                0 < feed <= 6000,
                "FEEDRATE_OUT_OF_BOUNDS"
            )

            largest_feed = max(largest_feed, feed)

        old = dict(pos)

        for axis in "XYZ":

            if axis in params:
                pos[axis] = params[axis]

        for axis, maximum in (
            ("X", 300),
            ("Y", 300),
            ("Z", 305)
        ):

            require(
                0 <= pos[axis] <= maximum,
                "AXIS_OUT_OF_BOUNDS=" + axis
            )

        xy_changed = (
            pos["X"] != old["X"]
            or pos["Y"] != old["Y"]
        )

        z_changed = pos["Z"] != old["Z"]

        if xy_changed:

            require(
                100 < pos["X"] < 200
                and 100 < pos["Y"] < 200,
                "BODY_MOVEMENT_OUTSIDE_MODEL"
            )

            entered_model = True

        if entered_model:

            require(
                D("0.2") <= pos["Z"] <= height,
                "BODY_Z_OUT_OF_BOUNDS"
            )

        delta = D("0")

        if "E" in params:

            delta = params["E"] - e

            require(
                abs(delta) <= D("6.00001"),
                "EXTRUSION_DELTA_OUT_OF_BOUNDS"
            )

            e = params["E"]
            last_delta = delta

            debt = max(
                D("0"),
                debt - delta
            )

            require(
                debt <= D("6.00001"),
                "RETRACTION_DEBT_OUT_OF_BOUNDS"
            )

            if not xy_changed and not z_changed:

                require(
                    feed <= 1800,
                    "EXTRUDER_ONLY_FEED_TOO_HIGH"
                )

        if z_changed and not xy_changed:

            require(
                feed <= 1200,
                "Z_ONLY_FEED_TOO_HIGH"
            )

        if xy_changed and delta > D("0.000001"):

            require(
                layer >= 0,
                "DEPOSITION_BEFORE_FIRST_LAYER"
            )

            require(
                abs(
                    pos["Z"]
                    - D(layer + 1) * D("0.2")
                ) <= D("0.025"),
                "DEPOSITION_HEIGHT_INVALID"
            )

            stage_index = min(
                len(temperatures) - 1,
                max(0, (layer - 4) // 36)
            )

            require(
                thermal == temperatures[stage_index],
                "DEPOSITION_TEMPERATURE_INVALID"
            )

            deposits[layer] = deposits.get(layer, 0) + 1

    require(
        initialized == len(initial),
        "BODY_INITIALIZATION_INCOMPLETE"
    )

    require(
        layer == layer_count - 1
        and set(deposits) == set(range(layer_count)),
        "INCOMPLETE_PRINT_LAYERS"
    )

    require(
        len(transitions) == len(temperatures) - 1,
        "TRANSITION_COUNT_MISMATCH"
    )

    require(
        result["transition_count"] == len(transitions),
        "REPORTED_TRANSITION_COUNT_MISMATCH"
    )

    require(
        pos["Z"] == height,
        "FINAL_HEIGHT_MISMATCH"
    )

    require(
        last_delta == D("-6") and debt == D("6"),
        "FINAL_RETRACTION_INVALID"
    )

    return {
        "validator_version": VERSION,
        "offline_validation_passed": True,
        "layers_validated": layer_count,
        "deposition_moves": sum(deposits.values()),
        "transitions_validated": len(transitions),
        "maximum_body_feed_mm_min": float(largest_feed),
        "projected_body_sha256": command_digest(projected),
        "preview_sha256": result["preview_sha256"],
        "firmware_verification_required": True,
        "physical_acceptance_required": True,
        "print_approved": False
    }
