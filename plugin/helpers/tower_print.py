"""Supervised PLA heat tower release for mechanical leveling.

The original generator remains inert. Only a fully validated
prepared tower can be converted into a normal OctoPrint job.
No automatic print starts during registration or preparation.
"""

import hashlib
import hmac
import io
import json
import os
import pathlib
import re
import time

from decimal import Decimal
from octoprint.filemanager.util import StreamWrapper


VERSION = "0.1.0-supervised"
TOKEN = re.compile(r"[a-f0-9]{64}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def preparation(mobile, row, storage=None):
    path = mobile.path_for(
        row["code"],
        mobile.STORE if storage is None else storage
    )

    require(
        path.is_file() and not path.is_symlink(),
        "Bitte zuerst einen Heat-Tower vorbereiten."
    )

    before = path.stat()

    require(
        0 < before.st_size <= 24_000_000,
        "Vorbereitungsspeicher ungueltig."
    )

    payload = path.read_bytes()
    after = path.stat()

    require(
        (before.st_ino, before.st_size, before.st_mtime_ns)
        == (after.st_ino, after.st_size, after.st_mtime_ns),
        "Vorbereitung wurde geaendert."
    )

    record = json.loads(payload)
    plan = mobile.verify_record(record, row)

    token = digest(
        payload
        + b"\0"
        + str(before.st_mtime_ns).encode("ascii")
    )

    return token, plan


def release(mobile, row, token, storage=None):
    require(
        isinstance(token, str)
        and TOKEN.fullmatch(token),
        "Ungueltige Druckanforderung."
    )

    current, plan = preparation(
        mobile, row, storage
    )

    require(
        hmac.compare_digest(current, token),
        "Vorbereitung wurde geaendert. Seite neu laden."
    )

    require(
        plan["material"] == "PLA",
        "Nur der gepruefte PLA-Bereich ist freigegeben."
    )

    p = mobile.planner()

    builder = p.load_dependency("tower_builder.py")
    validator = p.load_dependency("tower_validator.py")

    count = len(plan["temperatures"])

    # Reconstruct the original offline validator input.
    # No hardware approval flags are fabricated.
    result = dict(plan)

    result.update({
        "stage_count": count,
        "tower_height_mm": str(
            Decimal("0.8") + Decimal("7.2") * count
        ),
        "transition_count": count - 1,
        "temperature_transitions_applied": True,
        "firmware_wait_behavior_verified": False,
        "thermal_protection_verified": False,
        "firmware_leveling_verified": False,
        "physical_clearance_verified": False,
    })

    checked = validator.validate(result)

    require(
        checked.get("offline_validation_passed") is True
        and checked == plan["validation"],
        "Erneute Tower-Validierung fehlgeschlagen."
    )

    original = builder.decode_inert(plan["preview"])

    require(
        original.count("G28") == 1
        and original.count("M420 S1") == 1
        and original.count("M420 Z2.0") == 1,
        "Unerwarteter Start-G-Code."
    )

    index = original.index("G28")

    expected = [
        "G28",
        "; LEVELING SUPPORT STILL TO BE VERIFIED",
        "M420 S1",
        "M420 Z2.0",
    ]

    require(
        original[index:index + 4] == expected,
        "Leveling-Startsequenz nicht eindeutig."
    )

    replacement = [
        "M420 S0",
        "G28",
        "M420 S0",
        "; Mechanical leveling - mesh disabled",
    ]

    lines = (
        original[:index]
        + replacement
        + original[index + 4:]
    )

    # Only the validated start section is changed.
    require(
        lines[:index] == original[:index]
        and lines[index + 4:] == original[index + 4:],
        "Druckpfad unerwartet geaendert."
    )

    commands = builder.commands(lines)

    require(
        [cmd for cmd in commands
         if cmd.startswith("M420")] ==
        ["M420 S0", "M420 S0"],
        "Mesh-Kompensation muss deaktiviert bleiben."
    )

    require(
        not any(
            re.match(
                r"^(G29|M500|M501|M502|M999)\b",
                cmd
            )
            for cmd in commands
        ),
        "Unzulaessiger Druckbefehl."
    )

    lines = [
        (
            "; SUPERVISED PLA TEST - MECHANICAL LEVELING"
            if line == "; NOT APPROVED FOR PRINTING"
            else line
        )
        for line in lines
    ]

    gcode = (
        "; Materialverwaltung supervised first test\n"
        + "\n".join(lines)
        + "\n"
    ).encode("utf-8")

    require(
        0 < len(gcode) <= 20_000_000,
        "Druckdatei ungueltig."
    )

    return gcode


def request_path(directory, token):
    require(
        isinstance(token, str)
        and TOKEN.fullmatch(token),
        "Ungueltige Druckanforderung."
    )

    return pathlib.Path(directory) / (token + ".json")


def exclusive_record(path, value):
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600
    )

    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(value, file, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())

    directory_fd = os.open(
        path.parent, os.O_RDONLY
    )

    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def submit(
    row,
    token,
    gcode,
    variant,
    file_manager,
    printer,
    user,
    guard,
    observe,
    directory,
):
    """Submit one confirmed native OctoPrint job.

    A duplicate request never starts the same preparation
    twice. An uncertain native start is not retried.
    """

    require(
        variant in {"quick", "full"},
        "Ungueltige Tower-Variante."
    )

    require(
        re.fullmatch(r"F[0-9]{4}", row["code"]),
        "Ungueltige Rollennummer."
    )

    require(
        isinstance(gcode, bytes) and gcode,
        "Druckdatei fehlt."
    )

    directory = pathlib.Path(directory)

    require(
        not directory.is_symlink(),
        "Ungueltiger Druckanforderungsspeicher."
    )

    directory.mkdir(
        mode=0o700, parents=True, exist_ok=True
    )

    marker = request_path(directory, token)
    pending = directory / "pending.json"

    require(
        not marker.exists(),
        "Diese Vorbereitung wurde bereits angefordert. "
        "Bitte OctoPrint-Druckstatus pruefen."
    )

    require(
        not pending.exists(),
        "Ein frueherer Druckstart ist noch ungeklärt. "
        "Bitte zuerst den OctoPrint-Druckstatus pruefen."
    )

    filename = (
        f"HeatTower_{row['code']}_{variant}_"
        f"{token[:16]}.gcode"
    )

    record = {
        "roll": row["code"],
        "databaseId": row["databaseId"],
        "filename": filename,
        "sha256": digest(gcode),
        "requested_at": time.time(),
    }

    guard()

    try:
        exclusive_record(pending, record)
    except FileExistsError as exc:
        raise ValueError(
            "Ein anderer Druckstart ist noch offen."
        ) from exc

    requested = False
    marker_created = False
    confirmed = False

    try:
        guard()

        if not file_manager.file_exists(
            "local", filename
        ):
            added = file_manager.add_file(
                "local",
                filename,
                StreamWrapper(
                    filename, io.BytesIO(gcode)
                ),
                allow_overwrite=False,
                user=user
            )

            require(
                added == filename,
                "Unerwarteter Dateiname nach Upload."
            )

        path = pathlib.Path(
            file_manager.path_on_disk(
                "local", filename
            )
        )

        require(
            path.is_file()
            and digest(path.read_bytes()) == digest(gcode),
            "Druckdatei stimmt nach Upload nicht ueberein."
        )

        guard()

        job = file_manager.create_job(
            "local", filename, owner=user
        )

        require(
            job is not None,
            "Druckauftrag konnte nicht erstellt werden."
        )

        exclusive_record(marker, record)
        marker_created = True

        guard()

        # Native select-and-print, as used by the
        # OctoPrint 2.0.3 files API.
        #
        # Mark the attempt before calling it:
        # no automatic retry after uncertain dispatch.
        requested = True

        printer.set_job(
            job,
            print_after_select=True,
            user=user
        )

        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:
            if observe(filename):
                confirmed = True
                break

            time.sleep(0.25)

        return filename, confirmed

    finally:
        if not requested:
            if marker_created:
                marker.unlink(missing_ok=True)

            pending.unlink(missing_ok=True)

        elif confirmed:
            pending.unlink(missing_ok=True)

        # Otherwise retain pending.json for manual
        # review. Do not submit a second job.
