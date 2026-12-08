
"""Materialverwaltung: complete offline heat tower builder."""

import re
import hashlib
import pathlib
import importlib.util

from decimal import Decimal as D

ROOT = pathlib.Path.home() / ".config/octoprint-materialverwaltung"

SLICER_HASH = (
    "b06e29e17d23cfaf5e60088c2465f221339"
    "94dd7c15b823e03c4ba6bfa41e0bc"
)

VERSION = "0.1.0-offline"

INERT_HEADER = "; OFFLINE ONLY - NO EXECUTABLE COMMANDS"

PARK_X = D("100")
PARK_Y = D("150")
LIFT = D("3")
RETRACTION = D("6")

def require(condition, message):

    if not condition:
        raise ValueError(message)

def load_slicer():

    path = ROOT / "tower_slicer.py"

    require(
        hashlib.sha256(path.read_bytes()).hexdigest()
        == SLICER_HASH,
        "SLICER_HASH_MISMATCH"
    )

    spec = importlib.util.spec_from_file_location(
        "mv_slicer", path
    )

    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)

    return module

def executable(line):
    return line.split(";", 1)[0].strip().upper()

def commands(lines):

    return [
        code for line in lines
        if (code := executable(line))
    ]

def fmt(value):

    text = format(D(str(value)), "f")

    if "." in text:
        text = text.rstrip("0").rstrip(".")

    return text if text not in ("", "-0") else "0"

def decode_inert(preview):

    require(
        isinstance(preview, str),
        "PREVIEW_STRING_REQUIRED"
    )

    require(
        len(preview) <= 20_000_000,
        "PREVIEW_TOO_LARGE"
    )

    lines = preview.splitlines()

    require(
        bool(lines) and lines[0] == INERT_HEADER,
        "INERT_HEADER_MISSING"
    )

    require(
        all(line.startswith("; ") for line in lines[1:]),
        "PREVIEW_ENCODING_INVALID"
    )

    require(
        not commands(lines),
        "EXECUTABLE_PREVIEW_REJECTED"
    )

    return [line[2:] for line in lines[1:]]

def encode_inert(lines):

    result = (
        INERT_HEADER + "\n"
        + "\n".join("; " + line for line in lines)
        + "\n"
    )

    require(
        not commands(result.splitlines()),
        "PREVIEW_NOT_INERT"
    )

    return result

def make_start(temperature, bed):

    return [
        "; MV START BEGIN",
        "G21",
        "G90",
        "M82",
        "M107",
        f"M140 S{bed}",
        f"M190 S{bed}",
        f"M104 S{temperature}",
        f"M109 S{temperature}",
        "G28",
        "; LEVELING SUPPORT STILL TO BE VERIFIED",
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
        "M400",
        "; MV START END"
    ]

def make_end(height):

    height = D(str(height))

    require(
        D("0") < height <= D("295"),
        "UNSAFE_END_HEIGHT"
    )

    return [
        "; MV END BEGIN",
        "M400",
        "M104 S0",
        "M140 S0",
        "M107",
        "G90",
        "M82",
        f"G0 Z{fmt(height + D('10'))} F200",
        "G0 X100 Y220 F3000",
        "M400",
        "M84",
        "; MV END END"
    ]

def new_state():

    return {
        "X": None,
        "Y": None,
        "Z": None,
        "E": D("0"),
        "F": None,
        "debt": D("0"),
        "last_delta": D("0")
    }

def parameters(code):

    result = {}

    for token in code.split()[1:]:

        match = re.fullmatch(
            r"([A-Z])([+-]?\d+(?:\.\d+)?)",
            token
        )

        require(
            match is not None,
            "INVALID_PARAMETER=" + token
        )

        key, value = match.groups()

        require(
            key not in result,
            "DUPLICATE_PARAMETER"
        )

        result[key] = D(value)

    return result

def apply(state, line):

    code = executable(line)

    if not code:
        return

    command = code.split()[0]

    allowed = {
        "G0": set("XYZEF"),
        "G1": set("XYZEF"),
        "G92": {"E"},
        "M82": set(),
        "M106": {"S", "P"},
        "M107": {"P"},
        "M109": {"R"},
        "M400": set()
    }

    require(
        command in allowed,
        "UNEXPECTED_BODY_COMMAND=" + command
    )

    params = parameters(code)

    require(
        set(params) <= allowed[command],
        "UNEXPECTED_COMMAND_PARAMETER"
    )

    if command == "G92":

        require(
            params == {"E": D("0")},
            "POSITION_RESET_REJECTED"
        )

        state["E"] = D("0")

        return

    if command == "M109":

        require(
            set(params) == {"R"}
            and D("190") <= params["R"] <= D("230"),
            "INVALID_WAIT_TEMPERATURE"
        )

        return

    if command in ("M106", "M107"):

        require(
            params.get("P", D("0")) == 0,
            "UNSUPPORTED_FAN"
        )

        require(
            0 <= params.get("S", D("0")) <= 255,
            "INVALID_FAN_SPEED"
        )

        return

    if command not in ("G0", "G1"):
        return

    if "F" in params:

        require(
            0 < params["F"] <= 6000,
            "FEEDRATE_OUT_OF_RANGE"
        )

        state["F"] = params["F"]

    for axis, maximum in (
        ("X", 300), ("Y", 300), ("Z", 305)
    ):

        if axis in params:

            require(
                0 <= params[axis] <= maximum,
                "AXIS_OUT_OF_RANGE=" + axis
            )

            state[axis] = params[axis]

    if "E" in params:

        delta = params["E"] - state["E"]

        state["E"] = params["E"]

        state["last_delta"] = delta

        state["debt"] = max(
            D("0"), state["debt"] - delta
        )

def transition(state, temperature):

    require(
        all(state[key] is not None for key in "XYZEF"),
        "INCOMPLETE_POSITION"
    )

    require(
        100 < state["X"] < 200
        and 100 < state["Y"] < 200,
        "TRANSITION_OUTSIDE_TOWER"
    )

    require(
        D("190") <= temperature <= D("230"),
        "TRANSITION_TEMPERATURE_OUT_OF_RANGE"
    )

    require(
        D("0") <= state["debt"] <= RETRACTION,
        "INVALID_RETRACTION_DEBT"
    )

    raised = state["Z"] + LIFT

    require(
        0 < raised <= 305,
        "PARK_HEIGHT_OUT_OF_RANGE"
    )

    extra = RETRACTION - state["debt"]

    block = ["M400"]

    if extra:

        block.append(
            f"G1 E{fmt(state['E'] - extra)} F1800"
        )

    block.extend([
        f"G0 Z{fmt(raised)} F200",
        f"G0 X{fmt(PARK_X)} Y{fmt(PARK_Y)} F6000",
        "M400",
        f"M109 R{temperature}",
        f"G0 X{fmt(state['X'])} Y{fmt(state['Y'])} F6000",
        f"G0 Z{fmt(state['Z'])} F200"
    ])

    if extra:

        block.append(
            f"G1 E{fmt(state['E'])} F1800"
        )

    block.extend([
        f"G1 F{fmt(state['F'])}",
        "M400"
    ])

    simulated = dict(state)
    waits = 0

    for line in block:

        if line.startswith("M109 R"):

            require(
                simulated["X"] == PARK_X
                and simulated["Y"] == PARK_Y
                and simulated["Z"] == raised
                and simulated["debt"] == RETRACTION,
                "INVALID_WAIT_POSITION"
            )

            waits += 1

        apply(simulated, line)

    require(waits == 1, "WAIT_COUNT_INVALID")

    for key in ("X", "Y", "Z", "E", "F", "debt"):

        require(
            state[key] == simulated[key],
            "STATE_NOT_RESTORED=" + key
        )

    event = {
        "temperature_c": temperature,
        "position_before": {
            key: float(state[key])
            for key in "XYZEF"
        },
        "park_xyz": [
            float(PARK_X),
            float(PARK_Y),
            float(raised)
        ],
        "additional_retraction_mm": float(extra),
        "state_restored": True
    }

    return block, event

def assemble(result):

    slicer = load_slicer()

    require(
        result.get("print_approved") is False
        and result.get("offline_only") is True
        and result.get("temperature_transitions_applied") is False,
        "INVALID_SOURCE_STATUS"
    )

    temperatures = list(
        slicer.validate_inputs(
            result["temperatures"],
            result["bed_temperature"]
        )
    )

    bed = result["bed_temperature"]
    stages = result["stages"]

    preview = result["preview"]

    require(
        hashlib.sha256(preview.encode("utf-8")).hexdigest()
        == result["preview_sha256"],
        "SOURCE_PREVIEW_HASH_MISMATCH"
    )

    source = decode_inert(preview)

    require(
        len(stages) == len(temperatures),
        "STAGE_COUNT_MISMATCH"
    )

    targets = {}

    for index, stage in enumerate(stages):

        start = D("0.8") + index * D("7.2")

        require(
            stage["stage"] == index + 1
            and stage["temperature_label"] == temperatures[index]
            and stage["label_voxels"] > 0,
            "STAGE_LABEL_MISMATCH"
        )

        require(
            abs(D(str(stage["z_start_mm"])) - start)
            < D("0.00001")
            and abs(
                D(str(stage["z_end_mm"]))
                - start - D("7.2")
            ) < D("0.00001"),
            "STAGE_GEOMETRY_MISMATCH"
        )

        if index:

            layer = int(start / D("0.2"))

            targets[layer] = temperatures[index]

    # Bereits geprueften Slicer-Validator erneut anwenden.

    bounds, net, inventory = slicer.inspect_gcode(
        "\n".join(source),
        stages
    )

    require(
        inventory == result["command_inventory"],
        "COMMAND_INVENTORY_MISMATCH"
    )

    require(
        bounds == result["bounds_mm"],
        "SOURCE_BOUNDS_MISMATCH"
    )

    first_body = next(
        (
            index
            for index, line in enumerate(source)
            if executable(line) == "M82"
        ),
        -1
    )

    last_body = next(
        (
            index
            for index, line in enumerate(source)
            if executable(line) == "M140 S0"
        ),
        -1
    )

    require(
        0 < first_body < last_body,
        "BODY_BOUNDARIES_INVALID"
    )

    require(
        commands(source[:first_body]) == [
            f"M140 S{bed}",
            "M105",
            f"M190 S{bed}",
            f"M104 S{temperatures[0]}",
            "M105",
            f"M109 S{temperatures[0]}"
        ],
        "SOURCE_START_SEQUENCE_INVALID"
    )

    require(
        commands(source[last_body:]) == [
            "M140 S0",
            "M107",
            "M82",
            "M104 S0"
        ],
        "SOURCE_END_SEQUENCE_INVALID"
    )

    body = source[first_body:last_body]

    require(
        commands(body)[:4] == [
            "M82", "G92 E0", "G92 E0", "G1 F1800 E-6"
        ],
        "BODY_INITIALIZATION_INVALID"
    )

    state = new_state()

    assembled_body = []
    transitions = []
    layers = []

    for line in body:

        marker = re.fullmatch(
            r";LAYER:(\d+)\s*", line
        )

        if marker:

            layer = int(marker.group(1))

            layers.append(layer)
            assembled_body.append(line)

            if layer in targets:

                expected_z = D(layer + 1) * D("0.2")

                require(
                    state["Z"] is not None
                    and abs(
                        state["Z"] - expected_z
                    ) <= D("0.025"),
                    "TRANSITION_LAYER_HEIGHT_INVALID"
                )

                block, event = transition(
                    state,
                    targets[layer]
                )

                event["layer"] = layer

                transitions.append(event)

                assembled_body.extend([
                    "; MV PARK TRANSITION BEGIN",
                    *block,
                    "; MV PARK TRANSITION END"
                ])

            continue

        # Kein Temperaturwechsel im Quell-Druckkoerper.
        require(
            not executable(line).startswith("M109"),
            "UNEXPECTED_SOURCE_WAIT"
        )

        apply(state, line)

        assembled_body.append(line)

    layer_count = 4 + len(stages) * 36

    require(
        layers == list(range(layer_count)),
        "LAYER_SEQUENCE_INVALID"
    )

    require(
        result["layer_count"] == layer_count,
        "SOURCE_LAYER_COUNT_MISMATCH"
    )

    require(
        [event["layer"] for event in transitions]
        == list(targets),
        "TRANSITION_LAYER_SEQUENCE_INVALID"
    )

    require(
        state["last_delta"] == D("-6"),
        "FINAL_RETRACTION_MISSING"
    )

    require(
        state["debt"] == D("6"),
        "FINAL_RETRACTION_STATE_INVALID"
    )

    # Urspruenglichen Druckpfad ohne eingefuegte
    # Parkbloecke rekonstruieren und exakt vergleichen.

    projected = []
    inside = False

    for line in assembled_body:

        if line == "; MV PARK TRANSITION BEGIN":

            require(not inside, "NESTED_PARK_BLOCK")
            inside = True
            continue

        if line == "; MV PARK TRANSITION END":

            require(inside, "UNMATCHED_PARK_END")
            inside = False
            continue

        if not inside:
            projected.append(line)

    require(
        not inside and projected == body,
        "ORIGINAL_PRINT_PATH_CHANGED"
    )

    height = round(
        float(stages[-1]["z_end_mm"]), 3
    )

    require(
        abs(state["Z"] - D(str(height)))
        <= D("0.025"),
        "FINAL_HEIGHT_MISMATCH"
    )

    start = make_start(temperatures[0], bed)
    end = make_end(height)

    candidate = [
        "; MV COMPLETE OFFLINE DRAFT",
        "; NOT APPROVED FOR PRINTING",
        "; BASE SLICER TIME ONLY: "
        + str(result["base_print_seconds"]),
        "; ADDITIONAL HEATING AND WAIT TIME UNKNOWN",
        *start,
        "; MV PRINT BODY BEGIN",
        *assembled_body,
        "; MV PRINT BODY END",
        *end
    ]

    all_commands = commands(candidate)

    thermal = [
        code for code in all_commands
        if re.match(
            r"^M(104|109|140|190)\b", code
        )
    ]

    required_thermal = [
        f"M140 S{bed}",
        f"M190 S{bed}",
        f"M104 S{temperatures[0]}",
        f"M109 S{temperatures[0]}",
        *[
            f"M109 R{t}"
            for t in temperatures[1:]
        ],
        "M104 S0",
        "M140 S0"
    ]

    require(
        thermal == required_thermal,
        "FINAL_TEMPERATURE_SEQUENCE_INVALID"
    )

    require(
        all_commands.count("G28") == 1,
        "HOMING_COUNT_INVALID"
    )

    require(
        all_commands[-1] == "M84",
        "FINAL_COMMAND_INVALID"
    )

    require(
        not any(
            re.match(
                r"^(M500|M501|M502|M999|G29|G91|M83)\b",
                code
            )
            for code in all_commands
        ),
        "FORBIDDEN_COMMAND"
    )

    inert = encode_inert(candidate)

    return {
        "version": VERSION,
        "temperatures": temperatures,
        "bed_temperature": bed,
        "stage_count": len(stages),
        "layer_count": layer_count,
        "tower_height_mm": height,
        "geometry_sha256": result["geometry_sha256"],
        "base_print_seconds": result["base_print_seconds"],
        "additional_time_seconds": None,
        "model_filament_mm": result["filament_mm"],
        "prime_filament_mm": 8,
        "transition_count": len(transitions),
        "transitions": transitions,
        "source_preview_sha256": result["preview_sha256"],
        "preview_sha256": hashlib.sha256(
            inert.encode("utf-8")
        ).hexdigest(),
        "temperature_transitions_applied": True,
        "firmware_wait_behavior_verified": False,
        "thermal_protection_verified": False,
        "firmware_leveling_verified": False,
        "physical_clearance_verified": False,
        "offline_only": True,
        "print_approved": False,
        "preview": inert
    }

def build_tower(temperatures, bed=60):

    slicer = load_slicer()

    return assemble(
        slicer.slice_tower(temperatures, bed)
    )
