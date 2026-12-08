
"""Materialverwaltung: offline temperature tower slicer."""

import os
import re
import math
import json
import time
import hashlib
import pathlib
import tempfile
import subprocess
import collections
import importlib.util
import fcntl

ROOT = pathlib.Path.home() / ".config/octoprint-materialverwaltung"

ENGINE = pathlib.Path("/usr/bin/CuraEngine")

ENGINE_HASH = (
    "b0b9a7863a92140cf351a529bb41ee461"
    "a64c99c425682bf188d05de2d101b61"
)

GEOMETRY_HASH = (
    "5994b742099d712856545532dec5a78da"
    "322344b49e89e74f2f3b8cfe93d94ee"
)

PROFILE = (
    ROOT
    / "MAT05-C4-B2-R1-OFFLINE-wp4nox_b"
    / "test-settings.json"
)

PROFILE_HASH = "5b6f148bd3d41523781537b49b491b5692ead94506787878db547272a157ff70"

RESOURCES = ROOT / "cura-4.13-resources"

VERSION = "0.1.0-offline"

def require(condition, message):

    if not condition:
        raise ValueError(message)

def sha256(path):

    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()

def validate_inputs(temperatures, bed):

    require(
        isinstance(temperatures, (list, tuple)),
        "TEMPERATURE_LIST_REQUIRED"
    )

    require(
        len(temperatures) in (5, 9),
        "STAGE_COUNT_MUST_BE_5_OR_9"
    )

    require(
        all(type(t) is int for t in temperatures),
        "INTEGER_TEMPERATURES_REQUIRED"
    )

    # Vorlaeufig ausschliesslich PLA-Testbereich.
    # Keine Hardware- oder Materialfreigabe.

    require(
        all(190 <= t <= 230 for t in temperatures),
        "OUTSIDE_PROVISIONAL_PLA_RANGE"
    )

    require(
        all(
            a > b
            for a, b in zip(
                temperatures, temperatures[1:]
            )
        ),
        "TEMPERATURES_MUST_DESCEND"
    )

    require(
        type(bed) is int and 1 <= bed <= 60,
        "BED_OUTSIDE_PROVISIONAL_PLA_RANGE"
    )

    return tuple(temperatures)

def load_geometry():

    path = ROOT / "tower_geometry.py"

    require(
        sha256(path) == GEOMETRY_HASH,
        "GEOMETRY_HASH_MISMATCH"
    )

    spec = importlib.util.spec_from_file_location(
        "mv_tower_geometry", path
    )

    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)

    return module

def settings_args(data):

    result = []

    for key, value in data.items():

        if isinstance(value, bool):
            value = str(value).lower()

        result.extend((
            "-s", key + "=" + str(value)
        ))

    return result

def code_lines(raw):

    return [
        code for line in raw.splitlines()
        if (code := line.split(";", 1)[0].strip())
    ]

def inspect_gcode(raw, stages):

    require(
        ";FLAVOR:Marlin" in raw,
        "WRONG_GCODE_FLAVOR"
    )

    allowed = {
        "G0": set("XYZEF"),
        "G1": set("XYZEF"),
        "G92": {"E"},
        "M82": set(),
        "M104": {"S"},
        "M105": set(),
        "M106": {"S", "P"},
        "M107": {"P"},
        "M109": {"S"},
        "M140": {"S"},
        "M190": {"S"}
    }

    coordinates = {axis: [] for axis in "XYZ"}

    counts = collections.Counter()
    deposited = collections.defaultdict(list)

    pos = {}
    e = 0.0
    net = 0.0
    layer = None
    layers = []

    for line in raw.splitlines():

        marker = re.fullmatch(
            r";LAYER:(\d+)\s*", line
        )

        if marker:

            layer = int(marker.group(1))
            layers.append(layer)
            continue

        code = line.split(";", 1)[0].strip()

        if not code:
            continue

        parts = code.upper().split()
        command = parts[0]

        require(
            command in allowed,
            "UNKNOWN_COMMAND=" + command
        )

        counts[command] += 1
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
                axis in allowed[command]
                and axis not in params,
                "UNEXPECTED_PARAMETER=" + token
            )

            number = float(value)

            require(
                math.isfinite(number),
                "NONFINITE_PARAMETER"
            )

            params[axis] = number

        if command == "G92":

            require(
                params == {"E": 0.0},
                "UNSUPPORTED_POSITION_RESET"
            )

            e = 0.0
            continue

        if command in ("M104", "M109", "M140", "M190"):

            require(
                set(params) == {"S"},
                "INVALID_TEMPERATURE_COMMAND"
            )

            continue

        if command in ("M106", "M107"):

            require(
                params.get("P", 0) == 0,
                "UNSUPPORTED_FAN"
            )

            require(
                0 <= params.get("S", 0) <= 255,
                "INVALID_FAN_SPEED"
            )

            continue

        if command not in ("G0", "G1"):
            continue

        if "F" in params:

            require(
                0 < params["F"] <= 6000,
                "UNSAFE_FEEDRATE"
            )

        xy_changed = any(
            axis in params
            and params[axis] != pos.get(axis)
            for axis in "XY"
        )

        for axis in "XYZ":

            if axis in params:

                pos[axis] = params[axis]

                coordinates[axis].append(
                    params[axis]
                )

        delta = 0.0

        if "E" in params:

            delta = params["E"] - e
            e = params["E"]
            net += delta

        if delta > 0.000001 and xy_changed:

            require(
                layer is not None and "Z" in pos,
                "DEPOSITION_WITHOUT_LAYER"
            )

            deposited[layer].append(pos["Z"])

    expected_count = 4 + len(stages) * 36

    require(
        layers == list(range(expected_count)),
        "INVALID_LAYER_SEQUENCE"
    )

    require(
        set(deposited) == set(layers),
        "EMPTY_DEPOSITION_LAYER"
    )

    for layer, values in deposited.items():

        require(
            all(
                abs(z - (layer + 1) * 0.2) <= 0.025
                for z in values
            ),
            "INVALID_DEPOSITION_HEIGHT"
        )

    require(
        all(coordinates.values()),
        "MISSING_COORDINATES"
    )

    bounds = {}

    for axis, values in coordinates.items():

        bounds["MIN" + axis] = round(min(values), 4)
        bounds["MAX" + axis] = round(max(values), 4)

    for axis in "XY":

        low = bounds["MIN" + axis]
        high = bounds["MAX" + axis]

        require(
            100 < low < high < 200,
            "OUTSIDE_TOWER_AREA"
        )

        require(
            abs((low + high) / 2 - 150) <= 3,
            "TOWER_NOT_CENTERED"
        )

    require(
        bounds["MINZ"] >= 0
        and abs(
            bounds["MAXZ"] - stages[-1]["z_end_mm"]
        ) <= 0.025,
        "INVALID_TOWER_HEIGHT"
    )

    require(net > 0, "NO_FILAMENT_EXTRUSION")

    return bounds, net, dict(counts)

def estimates(log):

    headers = re.findall(
        r"Gcode header after slicing:\s*"
        r"(.*?)End of gcode header\.",
        log,
        re.I | re.S
    )

    require(bool(headers), "FINAL_HEADER_MISSING")

    header = headers[-1]

    match = re.search(
        r"(?m)^;TIME:\s*(\d+)\s*$",
        header
    )

    require(match is not None, "FINAL_TIME_MISSING")

    seconds = int(match.group(1))

    readable = re.findall(
        r"Print time\s*\(hr\|min\|s\):\s*"
        r"(\d+)h\s*(\d+)m\s*(\d+)s",
        log, re.I
    )

    require(bool(readable), "READABLE_TIME_MISSING")

    h, m, s = map(int, readable[-1])

    require(
        seconds == h * 3600 + m * 60 + s,
        "TIME_CROSSCHECK_FAILED"
    )

    require(
        0 < seconds < 86400,
        "IMPLAUSIBLE_PRINT_TIME"
    )

    volumes = re.findall(
        r"Filament\s*\(mm\^3\):\s*(\d+(?:\.\d+)?)",
        log, re.I
    )

    require(bool(volumes), "FILAMENT_VOLUME_MISSING")

    volume = float(volumes[-1])

    match = re.search(
        r"(?im)^;Filament used:\s*"
        r"(\d+(?:\.\d+)?)\s*(mm|m)\s*$",
        header
    )

    require(match is not None, "FILAMENT_LENGTH_MISSING")

    length = float(match.group(1))

    if match.group(2).lower() == "m":
        length *= 1000

    area = math.pi * 0.875 ** 2

    require(
        volume > 0
        and length > 0
        and abs(length - volume / area) <= 2,
        "FILAMENT_CROSSCHECK_FAILED"
    )

    return seconds, volume, length

def slice_tower(temperatures, bed=60):

    temperatures = validate_inputs(temperatures, bed)

    require(
        sha256(ENGINE) == ENGINE_HASH,
        "CURAENGINE_HASH_MISMATCH"
    )

    require(
        sha256(PROFILE) == PROFILE_HASH,
        "PROFILE_HASH_MISMATCH"
    )

    geometry = load_geometry()

    profile = json.loads(PROFILE.read_text())

    resource_manifest = json.loads(
        (RESOURCES / "manifest.json").read_text()
    )

    require(
        resource_manifest["cura_version"] == "4.13.0-1",
        "RESOURCE_VERSION_MISMATCH"
    )

    machine = RESOURCES / "definitions" / (
        resource_manifest["machine_definition"]
        + ".def.json"
    )

    extruder = RESOURCES / "extruders" / (
        resource_manifest["extruder_definition"]
        + ".def.json"
    )

    env = dict(os.environ)

    env["LC_ALL"] = "C"
    env["OMP_NUM_THREADS"] = "2"

    env["CURA_ENGINE_SEARCH_PATH"] = os.pathsep.join(
        (
            str(RESOURCES / "definitions"),
            str(RESOURCES / "extruders")
        )
    )

    lockfile = ROOT / "tower-slicer.lock"

    fd = os.open(
        lockfile,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600
    )

    with os.fdopen(fd, "r+") as lock:

        try:

            fcntl.flock(
                lock,
                fcntl.LOCK_EX | fcntl.LOCK_NB
            )

        except BlockingIOError:

            raise RuntimeError("TOWER_SLICER_BUSY")

        with tempfile.TemporaryDirectory(
            prefix=".mv-tower-",
            dir=ROOT
        ) as directory:

            work = pathlib.Path(directory)

            stl = work / "tower.stl"
            gcode = work / "tower.NOT-FOR-PRINT.txt"
            logfile = work / "engine.log"

            cells, stages = geometry.generate(
                list(temperatures)
            )

            mesh = geometry.export_stl(stl, cells)

            require(
                [s["temperature_label"] for s in stages]
                == list(temperatures),
                "GEOMETRY_LABEL_MISMATCH"
            )

            require(
                all(s["label_voxels"] > 0 for s in stages),
                "MISSING_GEOMETRY_LABEL"
            )

            require(
                mesh["closed_mesh"] and mesh["connected_mesh"],
                "INVALID_TOWER_MESH"
            )

            require(
                0 < stl.stat().st_size <= 16_000_000,
                "INVALID_STL_SIZE"
            )

            global_settings = dict(
                profile["global_settings"]
            )

            extruder_settings = dict(
                profile["extruder_settings"]
            )

            for settings in (
                global_settings, extruder_settings
            ):

                for key in (
                    "material_print_temperature",
                    "material_print_temperature_layer_0",
                    "material_initial_print_temperature",
                    "material_final_print_temperature"
                ):

                    if key in settings:
                        settings[key] = temperatures[0]

                for key in (
                    "material_bed_temperature",
                    "material_bed_temperature_layer_0"
                ):

                    if key in settings:
                        settings[key] = bed

            for key in (
                "machine_start_gcode",
                "machine_end_gcode"
            ):

                global_settings[key] = (
                    "; OFFLINE TEST - DO NOT PRINT"
                )

            command = [
                "nice", "-n", "10",
                str(ENGINE),
                "slice", "-v",
                "-j", str(machine)
            ]

            command.extend(
                settings_args(global_settings)
            )

            command.extend((
                "-e0", "-j", str(extruder)
            ))

            command.extend(
                settings_args(extruder_settings)
            )

            command.extend((
                "-l", str(stl),
                "-o", str(gcode)
            ))

            start = time.monotonic()

            with logfile.open("w") as log:

                process = subprocess.run(
                    command,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    timeout=180,
                    check=False
                )

            elapsed = time.monotonic() - start

            engine_log = logfile.read_text(
                errors="replace"
            )

            require(
                process.returncode == 0,
                "SLICER_EXIT=" + str(process.returncode)
                + "\n" + engine_log[-3000:]
            )

            require(
                not re.search(
                    r"\[(error|critical|fatal)\]",
                    engine_log, re.I
                ),
                "ENGINE_ERROR"
            )

            require(
                0 < gcode.stat().st_size <= 16_000_000,
                "INVALID_GCODE_SIZE"
            )

            raw = gcode.read_text()

            bounds, net, inventory = inspect_gcode(
                raw, stages
            )

            seconds, volume, length = estimates(
                engine_log
            )

            require(
                abs(net - length) <= max(
                    20, length * 0.05
                ),
                "EXTRUSION_CROSSCHECK_FAILED"
            )

            thermal_commands = [
                c for c in code_lines(raw)
                if re.match(
                    r"^M(104|109|140|190)\b", c
                )
            ]

            require(
                thermal_commands == [
                    f"M140 S{bed}",
                    f"M190 S{bed}",
                    f"M104 S{temperatures[0]}",
                    f"M109 S{temperatures[0]}",
                    "M140 S0",
                    "M104 S0"
                ],
                "UNEXPECTED_SLICER_TEMPERATURES"
            )

            corrected = raw

            metadata = {
                **bounds,
                "TIME": seconds,
                "Filament used": f" {length / 1000:.5f}m"
            }

            for key, value in metadata.items():

                corrected, count = re.subn(
                    r"(?m)^;" + re.escape(key)
                    + r":[^\r\n]*",
                    ";" + key + ":" + str(value),
                    corrected,
                    count=1
                )

                require(
                    count == 1,
                    "METADATA_MISSING=" + key
                )

            require(
                code_lines(corrected) == code_lines(raw),
                "COMMANDS_CHANGED_DURING_METADATA_FIX"
            )

            # Keine ausfuehrbare Druckdatei zurueckgeben.

            inert = (
                "; OFFLINE ONLY - NO EXECUTABLE COMMANDS\n"
                + "\n".join(
                    "; " + line
                    for line in corrected.splitlines()
                )
                + "\n"
            )

            require(
                not code_lines(inert),
                "PREVIEW_NOT_INERT"
            )

            return {
                "version": VERSION,
                "temperatures": list(temperatures),
                "bed_temperature": bed,
                "stages": stages,
                "mesh": mesh,
                "geometry_sha256": sha256(stl),
                "bounds_mm": bounds,
                "layer_count": 4 + len(stages) * 36,
                "slicing_seconds": round(elapsed, 2),
                "base_print_seconds": seconds,
                "filament_mm": round(length, 3),
                "filament_volume_mm3": volume,
                "example_pla_grams": round(
                    volume / 1000 * 1.24, 3
                ),
                "command_inventory": inventory,
                "preview_sha256": hashlib.sha256(
                    inert.encode("utf-8")
                ).hexdigest(),
                "offline_only": True,
                "temperature_transitions_applied": False,
                "print_approved": False,
                "preview": inert
            }
