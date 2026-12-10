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

# D2-C1: controller + real native reader integration.
# Native offset methods are invoked only on an in-memory object.

from types import SimpleNamespace

import offset_lifecycle as lifecycle
import offset_journal as journal
import offset_controller as controller_module

from verified_file_preflight import guarded_native_reader


class OfflineNativeOffsetPort:

    simulation_only = True

    def __init__(self):
        self.comm = SimpleNamespace(_tempOffsets={})
        self.idle = True
        self.external = False
        self.writes = []

    def read_offsets(self):
        return serial_comm.MachineCom.getOffsets(self.comm)

    def write_offsets(self, values):
        self.writes.append(dict(values))

        serial_comm.MachineCom.setTemperatureOffset(
            self.comm, dict(values)
        )

    def is_idle(self):
        return self.idle

    def external_offsets_enabled(self):
        return self.external


lifecycle_passed = []

def lifecycle_check(condition, name):

    if not condition:
        raise AssertionError(name)

    lifecycle_passed.append(name)

    print(
        "NATIVE_LIFECYCLE_CHECK=PASS:" + name,
        flush=True,
    )


def prepare_case(directory):

    path = pathlib.Path(directory) / "job.gcode"

    raw = (
        b"M104 S215\n"
        b"M109 S215\n"
        b"M140 S60\n"
        b"M104 S0\n"
    )

    path.write_bytes(raw)

    job = lifecycle.JobIdentity(
        "native-lifecycle-test",
        hashlib.sha256(raw).hexdigest(),
        123,
    )

    plan = SimpleNamespace(
        status="READY_OFFLINE",
        sha256=job.sha256,
        spool_id=job.spool_id,
        tool_offset=-10,
        bed_offset=0,
        print_authorized=False,
    )

    port = OfflineNativeOffsetPort()

    journal_path = pathlib.Path(directory) / "journal.json"

    ctl = controller_module.Controller(
        lifecycle,
        journal,
        journal_path,
        port,
    )

    assert ctl.initialize().status == "READY_OFFLINE"

    assert ctl.prepare(
        job, plan
    ).state.phase == "ARMED"

    assert ctl.check_start(
        job, plan
    ).state.phase == "START_PENDING"

    assert port.read_offsets()["tool0"] == -10

    return path, job, ctl, port, journal_path


def run_terminal_case(terminal, deferred=False):

    with tempfile.TemporaryDirectory(
        prefix="native-lifecycle-"
    ) as directory:

        path, job, ctl, port, journal_path = (
            prepare_case(directory)
        )

        with guarded_native_reader(
            path,
            job,
            ctl,
            serial_comm.PrintingGcodeFileInformation,
            1024 * 1024,
        ) as reader:

            port.idle = False

            assert ctl.event(
                "STARTED", job
            ).state.phase == "ACTIVE"

            line, _, _ = reader.getNext()

            assert temp(line, "M104", 205)

            if terminal == "DONE":

                assert ctl.event(
                    "PAUSED", job
                ).state.phase == "PAUSED"

                assert port.read_offsets()["tool0"] == -10

                assert ctl.check_resume(
                    job
                ).status == "READY_OFFLINE"

                assert ctl.event(
                    "RESUMED", job
                ).state.phase == "ACTIVE"

                line, _, _ = reader.getNext()

                assert temp(line, "M109", 205)

                line, _, _ = reader.getNext()

                assert line.strip() == "M140 S60"

                line, _, _ = reader.getNext()

                assert line.strip() == "M104 S0"

            if deferred:

                result = ctl.event(terminal, job)

                assert result.status == "PENDING"
                assert port.read_offsets()["tool0"] == -10

        port.idle = True

        if deferred:
            result = ctl.process_deferred_terminal()
        else:
            result = ctl.event(terminal, job)

        assert result.state.phase == "IDLE"

        assert port.read_offsets()["tool0"] == 0

        assert journal.load(
            journal_path, lifecycle
        ) == lifecycle.State()

        assert ctl.check_tower_baseline().status == "READY_OFFLINE"

        assert port.writes == [
            {"tool0": -10.0},
            {"tool0": 0.0},
        ]


run_terminal_case("DONE")

lifecycle_check(
    True,
    "START_PAUSE_RESUME_DONE_RESET",
)

run_terminal_case("CANCELLED")

lifecycle_check(
    True,
    "CANCELLED_RESET",
)

run_terminal_case("FAILED")

lifecycle_check(
    True,
    "FAILED_RESET",
)

run_terminal_case("DONE", deferred=True)

lifecycle_check(
    True,
    "RESET_DEFERRED_UNTIL_IDLE",
)


with tempfile.TemporaryDirectory(
    prefix="native-conflict-"
) as directory:

    path, job, ctl, port, journal_path = prepare_case(directory)

    rejected = False

    with guarded_native_reader(
        path,
        job,
        ctl,
        serial_comm.PrintingGcodeFileInformation,
        1024 * 1024,
    ) as reader:

        port.idle = False

        assert ctl.event(
            "STARTED", job
        ).state.phase == "ACTIVE"

        # Emulate an external writer, in memory only.
        serial_comm.MachineCom.setTemperatureOffset(
            port.comm, {"tool0": 7}
        )

        try:
            reader.getNext()

        except RuntimeError as exc:

            rejected = (
                str(exc) == "NATIVE_READER_OFFSET_CONFLICT"
            )

        assert rejected

        result = ctl.event("OFFSET_CONFLICT", job)

        assert result.state.phase == "RECOVERY"

    port.idle = True

    ctl.event("FAILED", job)

    lifecycle_check(
        port.read_offsets()["tool0"] == 7
        and len(port.writes) == 1
        and ctl.state.phase == "RECOVERY",
        "FOREIGN_OFFSET_NOT_OVERWRITTEN",
    )


with tempfile.TemporaryDirectory(
    prefix="native-rejected-"
) as directory:

    path, job, ctl, port, journal_path = prepare_case(directory)

    path.write_bytes(b"M104 S250\n")

    rejected = False

    try:

        with guarded_native_reader(
            path,
            job,
            ctl,
            serial_comm.PrintingGcodeFileInformation,
            1024 * 1024,
        ):
            raise AssertionError("UNVERIFIED_READER_OPENED")

    except ValueError as exc:

        rejected = (
            str(exc) == "SNAPSHOT_DIGEST_MISMATCH"
        )

    assert rejected

    result = ctl.event("START_REJECTED", job)

    lifecycle_check(
        result.state.phase == "IDLE"
        and port.read_offsets()["tool0"] == 0,
        "REJECTED_START_RESET",
    )

if len(lifecycle_passed) != 6:
    raise RuntimeError("INCOMPLETE_LIFECYCLE_TESTS")

print("NATIVE_LIFECYCLE_CHECKS_PASSED=6")
print("NATIVE_LIFECYCLE_ACCEPTANCE=PASS")
print("MACHINECOM_INSTANTIATED=NO")
print("SERIAL_PORT_OPENED=NO")
print("PRINTER_COMMANDS_SENT=NO")

# D2-C3: invoke the installed native start implementation
# on an isolated communication double. Never open serial.

from threading import RLock

from verified_file_preflight import NativeDispatchSession


class DispatchCommDouble:

    STATE_STARTING = "STARTING"
    STATE_PRINTING = "PRINTING"

    def __init__(self):
        import logging

        self._logger = logging.getLogger("offline-dispatch")
        self._tempOffsets = {}
        self._currentFile = None
        self._jobLock = RLock()
        self._heating = False
        self.state = "IDLE"
        self.queue = []
        self.errors = []
        self.started = 0

        self._callback = SimpleNamespace(
            on_comm_print_job_started=self.on_started
        )

        self.session = None

    def isOperational(self):
        return True

    def isPrinting(self):
        return self.state == "PRINTING"

    def isSdFileSelected(self):
        return False

    def getCurrentTool(self):
        return 0

    def getOffsets(self):
        return serial_comm.MachineCom.getOffsets(self)

    def resetLineNumbers(self, *args, **kwargs):
        pass

    def _changeState(self, state):
        self.state = state

    def sendCommand(self, command, *args, **kwargs):
        self.queue.append(command)

    def _continue_sending(self):
        # No real transport.
        pass

    def _trigger_error(self, *args, **kwargs):
        self.errors.append((args, kwargs))

    def on_started(self, user=None):
        self.started += 1

        result = self.session.event(
            "STARTED", self.session.job
        )

        assert result.state.phase == "ACTIVE"


class DispatchConnectionDouble:

    def __init__(self):
        self._comm = DispatchCommDouble()

        self.current_printer_capabilities = SimpleNamespace(
            temperature_offsets=True
        )

    @property
    def temperature_offsets(self):
        return self._comm.getOffsets()

    def set_temperature_offset(self, offsets, tags=None):
        serial_comm.MachineCom.setTemperatureOffset(
            self._comm, offsets
        )

    def is_operational(self):
        return True

    def is_ready(self):
        return self._comm.state == "IDLE"

    def is_printing(self):
        return self._comm.state in {
            "STARTING", "PRINTING"
        }

    def is_paused(self):
        return self._comm.state == "PAUSED"


class DispatchPrinterDouble:

    def __init__(self):
        self._connection = DispatchConnectionDouble()
        self._selected_job = None
        self.published = {}

    def _set_offsets(self, values):
        self.published = dict(values)


class DispatchSourceDouble:

    material_core = SimpleNamespace(MAX_BYTES=1024 * 1024)

    def __init__(self, path):
        self.path = path
        self.blocked = False

    def file_path(self, job):
        return job.path, self.path

    def identity_of(self, job):
        if job is None:
            raise ValueError("NO_JOB")

        return lifecycle.JobIdentity(
            job.path,
            hashlib.sha256(
                self.path.read_bytes()
            ).hexdigest(),
            123,
        )

    def read_plan(self, job, expected, offsets):
        return SimpleNamespace(
            status="BLOCK" if self.blocked else "READY_OFFLINE",
            sha256=expected.sha256,
            spool_id=expected.spool_id,
            tool_offset=-10,
            bed_offset=0,
            print_authorized=False,
        )

    def capture_runtime(self, job, expected):
        assert self.identity_of(job) == expected
        return expected.sha256

    def verify_runtime(self, job, expected, token):
        return (
            self.identity_of(job) == expected
            and expected.sha256 == token
        )


def dispatch_case(directory):

    path = pathlib.Path(directory) / "dispatch.gcode"

    path.write_bytes(
        b"M104 S215\n"
        b"M109 S215\n"
        b"M140 S60\n"
        b"M104 S0\n"
    )

    printer = DispatchPrinterDouble()
    connection = printer._connection
    comm = connection._comm

    printer._selected_job = SimpleNamespace(
        storage="local",
        path="dispatch.gcode",
    )

    original = serial_comm.PrintingGcodeFileInformation(
        str(path),
        offsets_callback=comm.getOffsets,
        current_tool_callback=comm.getCurrentTool,
        user="offline-test",
    )

    comm._currentFile = original

    port = controller_module.NativeOffsetPort(
        printer, lambda: False
    )

    ctl = controller_module.Controller(
        lifecycle,
        journal,
        pathlib.Path(directory) / "dispatch-journal.json",
        port,
        native_mode=True,
    )

    assert ctl.initialize().status == "READY_OFFLINE"

    source = DispatchSourceDouble(path)

    session = NativeDispatchSession(
        printer,
        ctl,
        source,
        serial_comm.PrintingGcodeFileInformation,
    )

    comm.session = session

    def dispatch():
        serial_comm.MachineCom.startPrint(
            comm, user="offline-test"
        )

    return SimpleNamespace(
        path=path,
        printer=printer,
        comm=comm,
        ctl=ctl,
        session=session,
        source=source,
        original=original,
        dispatch=dispatch,
    )


dispatch_passed = []

def dispatch_check(name):
    dispatch_passed.append(name)
    print("NATIVE_DISPATCH_CHECK=PASS:" + name, flush=True)


with tempfile.TemporaryDirectory(
    prefix="native-dispatch-"
) as directory:

    c = dispatch_case(directory)

    result = c.session.start(c.dispatch)

    assert result.status == "PENDING"
    assert c.ctl.state.phase == "ACTIVE"
    assert c.comm.started == 1
    assert not c.comm.errors
    assert c.comm._currentFile is c.session.reader

    assert (
        c.session.reader.getFilename()
        == str(c.path)
    )

    assert c.session.reader.getUser() == "offline-test"

    snapshot = pathlib.Path(c.session.reader._filename)

    assert snapshot.is_file()

    dispatch_check("ACTUAL_NATIVE_START_FUNCTION")

    result = c.session.start(c.dispatch)

    assert result.status == "BLOCK"
    assert c.comm.started == 1

    dispatch_check("DUPLICATE_NATIVE_START_BLOCKED")

    line, _, _ = c.comm._currentFile.getNext()

    assert temp(line, "M104", 205)

    c.comm.state = "PAUSED"

    assert c.session.event(
        "PAUSED", c.session.job
    ).state.phase == "PAUSED"

    resume_calls = []

    def resume():
        resume_calls.append(True)

    assert c.session.resume(resume).status == "PENDING"

    assert c.session.resume(resume).status == "BLOCK"
    assert resume_calls == [True]

    c.comm.state = "PRINTING"

    assert c.session.event(
        "RESUMED", c.session.job
    ).state.phase == "ACTIVE"

    dispatch_check("RESUME_OWNERSHIP_AND_DUPLICATE_GUARD")

    # The original upload can change without altering
    # the exact bytes that are already being executed.
    c.path.write_bytes(b"M104 S250\n")

    line, _, _ = c.comm._currentFile.getNext()
    assert temp(line, "M109", 205)

    line, _, _ = c.comm._currentFile.getNext()
    assert line.strip() == "M140 S60"

    line, _, _ = c.comm._currentFile.getNext()
    assert line.strip() == "M104 S0"

    dispatch_check("SEALED_NATIVE_EXECUTION_BYTES")

    result = c.session.event("DONE", c.session.job)

    assert result.status == "PENDING"
    assert c.comm.getOffsets()["tool0"] == -10

    c.comm.state = "IDLE"

    result = c.session.poll_idle()

    assert result.state.phase == "IDLE"
    assert c.session.released is True
    assert c.comm.getOffsets()["tool0"] == 0
    assert c.comm._currentFile is c.original
    assert not snapshot.exists()

    dispatch_check("TERMINAL_RESET_AND_DESCRIPTOR_RELEASE")


with tempfile.TemporaryDirectory(
    prefix="native-dispatch-blocked-"
) as directory:

    c = dispatch_case(directory)
    c.source.blocked = True

    result = c.session.start(c.dispatch)

    assert result.status == "BLOCK"
    assert c.comm.started == 0
    assert c.comm._currentFile is c.original
    assert c.ctl.state.phase == "IDLE"
    assert c.comm.getOffsets() == {}
    assert c.session.released is True

    dispatch_check("BLOCKED_PREFLIGHT_NO_NATIVE_START")


with tempfile.TemporaryDirectory(
    prefix="native-dispatch-mismatch-"
) as directory:

    c = dispatch_case(directory)

    c.comm._currentFile = (
        serial_comm.PrintingGcodeFileInformation(
            str(c.path),
            user="offline-test",
        )
    )

    c.comm._currentFile._filename = str(
        pathlib.Path(directory) / "different.gcode"
    )

    result = c.session.start(c.dispatch)

    assert result.status == "BLOCK"
    assert c.comm.started == 0
    assert c.comm.getOffsets() == {}

    dispatch_check("NATIVE_FILE_SELECTION_MISMATCH")


if len(dispatch_passed) != 7:
    raise RuntimeError("INCOMPLETE_NATIVE_DISPATCH_TESTS")

print("NATIVE_DISPATCH_CHECKS_PASSED=7")
print("NATIVE_DISPATCH_ACCEPTANCE=PASS")
print("REAL_MACHINECOM_START_METHOD_USED=YES")
print("REAL_MACHINECOM_INSTANCE_CREATED=NO")
print("SERIAL_PORT_OPENED=NO")
print("PRINTER_COMMANDS_SENT=NO")
