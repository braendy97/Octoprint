"""Explicit Raspberry Pi native reader acceptance probe.

No serial device, MachineCom instance, printer connection,
or physical printer is opened by this test.
"""

import errno
import hashlib
import importlib.metadata
import os
import pathlib
import re
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]

sys.path.insert(0, str(ROOT / "plugin/helpers"))

from verified_file_preflight import sealed_execution_snapshot

from octoprint.settings import settings

base = pathlib.Path.home() / ".octoprint"
base.mkdir(parents=True, exist_ok=True)

settings(init=True, basedir=str(base))

from octoprint.plugins.serial_connector import serial_comm

VERSION = importlib.metadata.version("OctoPrint")

if VERSION != "2.0.3":
    raise RuntimeError("OCTOPRINT_VERSION_CHANGED")

native_hash = hashlib.sha256(
    pathlib.Path(serial_comm.__file__).read_bytes()
).hexdigest()

if native_hash != (
    "35e85787edfd0f61f93a48170926314f"
    "207e37f6047b5e55957f0a6a95333e0f"
):
    raise RuntimeError("NATIVE_SERIAL_SOURCE_CHANGED")

print("REAL_OCTOPRINT_VERSION=" + VERSION)
print("NATIVE_SERIAL_SHA256=" + native_hash)

offsets = {"tool0": -10, "bed": 0}
apply = serial_comm.apply_temperature_offsets

passed = []

def check(condition, name):
    if not condition:
        raise AssertionError(name)

    passed.append(name)
    print("NATIVE_CHECK=PASS:" + name, flush=True)

def temp(line, command, expected):
    match = re.fullmatch(
        command + r"\s+S(-?\d+(?:\.\d+)?)",
        line.strip(),
    )

    return (
        match is not None
        and float(match.group(1)) == expected
    )

check(
    temp(apply("M104 S215", offsets, 0), "M104", 205)
    and temp(apply("M109 S215", offsets, 0), "M109", 205),
    "HOTEND_TEMPERATURE_CORRECTION",
)

check(
    apply("M140 S60", offsets, 0) == "M140 S60"
    and apply("M190 S60", offsets, 0) == "M190 S60",
    "BED_TEMPERATURE_UNCHANGED",
)

check(
    apply("M104 S0", offsets, 0) == "M104 S0"
    and apply("M109 S0", offsets, 0) == "M109 S0",
    "HEATER_SHUTDOWN_UNCHANGED",
)

check(
    apply("G1 X10 Y10", offsets, 0) == "G1 X10 Y10",
    "MOVEMENT_COMMAND_UNCHANGED",
)

raw = (
    b"M104 S215\n"
    b"M109 S215\n"
    b"M140 S60\n"
    b"G1 X10 Y10\n"
    b"M104 S0\n"
)

digest = hashlib.sha256(raw).hexdigest()

with tempfile.TemporaryDirectory(
    prefix="native-reader-"
) as directory:

    path = pathlib.Path(directory) / "test.gcode"
    path.write_bytes(raw)

    with sealed_execution_snapshot(
        path, digest, 1024 * 1024
    ) as snapshot:

        fd = os.open(snapshot, os.O_RDWR)

        denied = []

        try:
            for operation in (
                lambda: os.write(fd, b"X"),
                lambda: os.ftruncate(fd, 0),
            ):
                try:
                    operation()
                except OSError as exc:
                    denied.append(exc.errno == errno.EPERM)
                else:
                    denied.append(False)
        finally:
            os.close(fd)

        check(
            denied == [True, True]
            and snapshot.read_bytes() == raw,
            "SEALED_SNAPSHOT_IMMUTABLE",
        )

        # Replace the source after the verified snapshot exists.
        replacement = path.with_suffix(".replacement")
        replacement.write_bytes(b"M104 S250\n")
        os.replace(replacement, path)

        # The real native OctoPrint file reader is used.
        reader = serial_comm.PrintingGcodeFileInformation(
            str(snapshot),
            offsets_callback=lambda: dict(offsets),
            current_tool_callback=lambda: 0,
            user=None,
        )

        commands = []

        try:
            reader.start()

            for index in range(30):
                line, position, number = reader.getNext()

                if line is None:
                    break

                if line.strip():
                    commands.append(line.strip())
            else:
                raise RuntimeError("NATIVE_READER_EOF_NOT_REACHED")

        finally:
            reader.close()

        for line in commands:
            print("REAL_NATIVE_READER_OUTPUT=" + line)

        check(
            len(commands) == 5
            and temp(commands[0], "M104", 205)
            and temp(commands[1], "M109", 205)
            and commands[2] == "M140 S60"
            and commands[3] == "G1 X10 Y10"
            and commands[4] == "M104 S0"
            and path.read_bytes() == b"M104 S250\n",
            "REAL_READER_USES_VERIFIED_SNAPSHOT",
        )

    rejected = False

    try:
        with sealed_execution_snapshot(
            path, digest, 1024 * 1024
        ):
            pass
    except ValueError as exc:
        rejected = str(exc) == "SNAPSHOT_DIGEST_MISMATCH"

    check(rejected, "WRONG_DIGEST_REJECTED")

    rejected = False

    try:
        with sealed_execution_snapshot(
            path, digest, 1
        ):
            pass
    except ValueError as exc:
        rejected = str(exc) == "INVALID_SNAPSHOT_SOURCE_SIZE"

    check(rejected, "OVERSIZE_FILE_REJECTED")

if len(passed) != 8:
    raise RuntimeError("INCOMPLETE_NATIVE_CHECKS")

print("NATIVE_CHECKS_PASSED=8")
print("REAL_NATIVE_READER_TEST=PASS")
print("MACHINECOM_INSTANTIATED=NO")
print("SERIAL_PORT_OPENED=NO")
print("PRINTER_COMMANDS_SENT=NO")
