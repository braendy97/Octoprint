"""Run exact-file pilot acceptance without opening serial."""

import importlib.util
import json
import logging
import pathlib
import re
import sys

from threading import RLock
from types import SimpleNamespace

import native_serial_snapshot_probe as native_probe

from octoprint.printer.standard import Printer

ROOT = pathlib.Path(__file__).resolve().parents[1]

input_path = pathlib.Path(sys.argv[1])
data = json.loads(input_path.read_text(encoding="utf-8"))

root = input_path.parent
bundle = root / "bundle"
uploads = root / "uploads"

spec = importlib.util.spec_from_file_location(
    "native_pilot_factory_test",
    ROOT / "plugin/mv_native_pilot.py",
)

binding = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = binding
spec.loader.exec_module(binding)

binding.verify_native_sources()

modules = binding.load_bundle(bundle)

path = uploads / binding.APPROVED_PATH

assert binding.digest(path) == binding.APPROVED_SHA256


class FileManagerDouble:

    def path_in_storage(self, storage, name):
        assert storage == "local"
        return name

    def path_on_disk(self, storage, name):
        assert storage == "local"
        return str(uploads / name)

    def delete_recovery_data(self):
        pass


class SettingsDouble:

    def get_boolean(self, path):
        return data["offsets"][path[0]]


spool = SimpleNamespace(
    _settings=SettingsDouble(),
    loadSelectedSpools=lambda: [data["spool"]],
)

manager = SimpleNamespace(
    get_plugin_info=lambda name, require_enabled=True:
        SimpleNamespace(implementation=spool)
        if name == "SpoolManager" else None
)

components = {
    "file_manager": FileManagerDouble(),
    "plugin_manager": manager,
}


class Base(native_probe.DispatchPrinterDouble):

    def __init__(self):

        super().__init__()

        self._logger = logging.getLogger(
            "exact-file-pilot-probe"
        )

        self._file_manager = components["file_manager"]
        self._selected_job_mutex = RLock()

        self._selected_job = SimpleNamespace(
            storage="local",
            path=binding.APPROVED_PATH,
        )

        comm = self._connection._comm

        comm._currentFile = (
            native_probe.serial_comm.PrintingGcodeFileInformation(
                str(path),
                offsets_callback=comm.getOffsets,
                current_tool_callback=comm.getCurrentTool,
                user="offline-probe",
            )
        )

        def started(user=None):
            comm.started += 1
            self.on_printer_job_started(user=user)

        comm._callback = SimpleNamespace(
            on_comm_print_job_started=started
        )

        def native_start(pos=None, user=None, tags=None, **kwargs):
            native_probe.serial_comm.MachineCom.startPrint(
                comm, pos=pos, user=user, tags=tags
            )

        self._connection.start_print = native_start

    def _update_progress_data(self):
        pass

    def is_ready(self):
        return self._connection.is_ready()

    def is_operational(self):
        return self._connection.is_operational()

    def is_printing(self):
        return self._connection.is_printing()

    def is_paused(self):
        return self._connection.is_paused()

    def start_print(self, **kwargs):
        return Printer.start_print(self, **kwargs)

    def on_printer_job_started(self, suppress_script=False, user=None):
        pass

    def on_printer_job_done(self, suppress_script=False):
        pass


pilot_type = binding.build_printer_type(
    components,
    uploads,
    root / "registry.json",
    bundle / "offset-journal.json",
    bundle / "attempted",
    modules,
    Base,
    native_probe.serial_comm.PrintingGcodeFileInformation,
)

printer = pilot_type()

comm = printer._connection._comm

result = printer.start_print(
    user="offline-probe"
)

assert result.status == "PENDING"
assert printer._mv_session.controller.state.phase == "ACTIVE"
assert comm.started == 1
assert not comm.errors
assert comm.getOffsets()["tool0"] == 10

print("REAL_FILE_NATIVE_DISPATCH=PASS")

comm.state = "PRINTING"

reader = comm._currentFile
tool = set()
bed = set()
count = 0

while True:

    line, position, lineno = reader.getNext()

    if line is None:
        break

    count += 1

    match = re.match(
        r"^(M104|M109|M140|M190)\s+"
        r"(?:T0\s+)?[SR](-?\d+(?:\.\d+)?)",
        line.strip(),
    )

    if not match:
        continue

    command, value = match.groups()

    if command in ("M104", "M109"):
        tool.add(float(value))
    else:
        bed.add(float(value))

assert tool == {0.0, 210.0, 215.0}, tool
assert bed == {0.0, 60.0}, bed
assert count > 10000

print("NATIVE_TOOL_TARGETS=" + str(sorted(tool)))
print("NATIVE_BED_TARGETS=" + str(sorted(bed)))
print("NATIVE_PROCESSED_COMMANDS=" + str(count))
print("REAL_FILE_TEMPERATURE_CORRECTION=PASS")

assert binding.digest(path) == binding.APPROVED_SHA256

printer.on_printer_job_done()

comm.state = "IDLE"

printer._mv_cleanup()

assert printer._mv_session.controller.state.phase == "IDLE"
assert comm.getOffsets()["tool0"] == 0
assert printer._mv_session.released

print("NATIVE_OFFSET_RESET=PASS")
print("ORIGINAL_FILE_UNCHANGED=PASS")

try:
    printer.start_print(user="offline-probe")
except RuntimeError:
    pass
else:
    raise AssertionError("DUPLICATE_START_NOT_BLOCKED")

assert comm.started == 1

print("SINGLE_USE_GATE=PASS")
print("REAL_PILOT_FACTORY_ACCEPTANCE=PASS")
print("SERIAL_PORT_OPENED=NO")
print("PHYSICAL_PRINT_STARTED=NO")
