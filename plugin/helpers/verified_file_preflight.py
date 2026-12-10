"""Server-side file inspection and calibrated offline preflight.

The same immutable byte snapshot is inspected by both parsers.
No physical print authorization or printer access.
"""

import hashlib
import os
import stat
import tempfile
from pathlib import Path


VERSION = 1


def prepare_file(
    path,
    selection,
    spool_model,
    registry,
    material_core,
    adapter,
    policy,
    calibration_contract,
    material_preflight,
    calibrated_preflight,
    strict_inspector,
    **options,
):
    def review(reason, digest=None):
        return material_preflight.Preflight(
            "REVIEW",
            reason,
            sha256=digest,
        )

    if "strict_inspection" in options:
        return review("EXTERNAL_INSPECTION_NOT_ACCEPTED")

    try:
        path = Path(path)

        if path.is_symlink() or not path.is_file():
            return review("INVALID_GCODE_FILE")

        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())

            if not stat.S_ISREG(before.st_mode):
                return review("INVALID_GCODE_FILE")

            if not 0 < before.st_size <= material_core.MAX_BYTES:
                return review("INVALID_GCODE_SIZE")

            raw = stream.read(material_core.MAX_BYTES + 1)
            after = os.fstat(stream.fileno())

        if not raw or len(raw) > material_core.MAX_BYTES:
            return review("INVALID_GCODE_SIZE")

        if (
            before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or len(raw) != after.st_size
        ):
            return review("GCODE_CHANGED_DURING_READ")

    except (OSError, ValueError, TypeError):
        return review("GCODE_READ_FAILED")

    digest = hashlib.sha256(raw).hexdigest()

    # The strict inspector accepts a filesystem path.
    # Inspect a private temporary copy of the exact bytes
    # passed to the existing material preflight.
    try:
        with tempfile.TemporaryDirectory(
            prefix="mv-preflight-"
        ) as directory:
            snapshot = Path(directory) / "snapshot.gcode"
            snapshot.write_bytes(raw)

            inspection = strict_inspector.inspect_gcode(
                snapshot,
                policy,
            )

    except Exception:
        return review("STRICT_INSPECTION_FAILED", digest)

    if not isinstance(inspection, dict):
        return review("STRICT_INSPECTION_INVALID", digest)

    if inspection.get("sha256") != digest:
        return review("STRICT_INSPECTION_DIGEST_MISMATCH", digest)

    try:
        result = calibrated_preflight.prepare(
            raw,
            selection,
            spool_model,
            registry,
            material_core,
            adapter,
            policy,
            calibration_contract,
            material_preflight,
            strict_inspection=inspection,
            **options,
        )
    except Exception:
        return review("CALIBRATED_PREFLIGHT_FAILED", digest)

    if result.print_authorized is not False:
        return review("UNEXPECTED_AUTHORIZATION", digest)

    if result.status == "READY_OFFLINE":
        if result.sha256 != digest:
            return review("PREFLIGHT_DIGEST_MISMATCH", digest)

    return result

class ReadOnlyJobSource:
    """Read-only bridge from selected job and spool to preflight.

    This module does not dispatch jobs or write printer state.
    It does not establish immutable execution of a live job.
    """

    MODEL_FIELDS = (
        "databaseId", "code", "displayName", "vendor",
        "material", "isActive", "isTemplate", "diameter",
        "density", "totalWeight", "usedWeight",
        "remainingWeight", "totalLength", "usedLength",
        "temperature", "bedTemperature",
        "offsetTemperature", "offsetBedTemperature",
        "offsetEnclosureTemperature", "labels", "noteText",
    )

    def __init__(
        self,
        *,
        file_manager,
        upload_root,
        spool_plugin,
        registry_reader,
        external_offsets_reader,
        lifecycle,
        material_core,
        adapter,
        policy,
        calibration_contract,
        material_preflight,
        calibrated_preflight,
        strict_inspector,
        tool_limits,
        bed_limits,
        reserve_length_mm=0,
        length_inventory_verified=False,
    ):
        self.file_manager = file_manager
        self.upload_root = Path(upload_root).resolve(strict=True)

        if not self.upload_root.is_dir():
            raise ValueError("INVALID_UPLOAD_ROOT")

        self.spool_plugin = spool_plugin
        self.registry_reader = registry_reader
        self.external_offsets_reader = external_offsets_reader
        self.lifecycle = lifecycle
        self.material_core = material_core
        self.adapter = adapter
        self.policy = policy
        self.calibration_contract = calibration_contract
        self.material_preflight = material_preflight
        self.calibrated_preflight = calibrated_preflight
        self.strict_inspector = strict_inspector
        self.tool_limits = tuple(tool_limits)
        self.bed_limits = tuple(bed_limits)
        self.reserve_length_mm = reserve_length_mm
        self.length_inventory_verified = length_inventory_verified

    @staticmethod
    def require(condition, reason):
        if not condition:
            raise ValueError(reason)

    def file_path(self, job):
        storage = getattr(job, "storage", None)
        name = getattr(job, "path", None)

        self.require(
            storage == "local",
            "UNSUPPORTED_JOB_STORAGE",
        )

        self.require(
            isinstance(name, str) and bool(name),
            "INVALID_JOB_PATH",
        )

        self.require(
            "\\" not in name
            and ":" not in name
            and "\x00" not in name,
            "INVALID_JOB_PATH",
        )

        parts = name.split("/")

        self.require(
            all(part not in ("", ".", "..") for part in parts),
            "NONCANONICAL_JOB_PATH",
        )

        self.require(
            name.lower().endswith(".gcode"),
            "UNSUPPORTED_JOB_FILETYPE",
        )

        canonical = self.file_manager.path_in_storage(
            "local", name
        )

        self.require(
            canonical == name,
            "CANONICAL_JOB_PATH_MISMATCH",
        )

        expected = self.upload_root.joinpath(*parts)
        actual = Path(
            self.file_manager.path_on_disk("local", name)
        )

        self.require(
            actual.is_absolute() and actual == expected,
            "NATIVE_FILE_PATH_MISMATCH",
        )

        candidate = self.upload_root

        for part in parts:
            candidate = candidate / part

            self.require(
                not candidate.is_symlink()
                and not getattr(
                    candidate, "is_junction", lambda: False
                )(),
                "JOB_PATH_LINK_REJECTED",
            )

        self.require(
            actual.resolve(strict=True) == expected
            and actual.is_file(),
            "JOB_FILE_UNAVAILABLE",
        )

        return name, actual

    @staticmethod
    def stat_identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def file_digest(self, path):
        maximum = self.material_core.MAX_BYTES
        flags = os.O_RDONLY

        flags |= getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)

        self.require(
            not path.is_symlink(),
            "JOB_FILE_LINK_REJECTED",
        )

        # Compare metadata from identical APIs.
        # Windows path.stat and descriptor fstat
        # can expose different file identifiers.
        path_before = path.stat()

        self.require(
            stat.S_ISREG(path_before.st_mode),
            "INVALID_JOB_FILE_TYPE",
        )

        descriptor = os.open(path, flags)

        with os.fdopen(descriptor, "rb") as stream:

            before = os.fstat(stream.fileno())

            self.require(
                stat.S_ISREG(before.st_mode)
                and 0 < before.st_size <= maximum
                and path_before.st_size == before.st_size,
                "INVALID_JOB_FILE_SIZE",
            )

            digest = hashlib.sha256()
            count = 0

            while True:

                block = stream.read(1024 * 1024)

                if not block:
                    break

                count += len(block)

                self.require(
                    count <= maximum,
                    "JOB_FILE_TOO_LARGE",
                )

                digest.update(block)

            after = os.fstat(stream.fileno())

            # Keep the first handle open while opening
            # the same path again. Check the second
            # handle using the same metadata API.
            self.require(
                not path.is_symlink(),
                "JOB_FILE_LINK_REJECTED",
            )

            second_descriptor = os.open(path, flags)

            with os.fdopen(
                second_descriptor, "rb"
            ) as confirmation:

                observed = os.fstat(
                    confirmation.fileno()
                )

                path_after = path.stat()

                self.require(
                    stat.S_ISREG(observed.st_mode)
                    and stat.S_ISREG(path_after.st_mode)
                    and self.stat_identity(before)
                    == self.stat_identity(after)
                    == self.stat_identity(observed)
                    and count == before.st_size,
                    "JOB_FILE_CHANGED_DURING_READ",
                )

                self.require(
                    self.stat_identity(path_before)
                    == self.stat_identity(path_after)
                    and path_after.st_size == count,
                    "JOB_PATH_CHANGED_DURING_READ",
                )

                self.require(
                    not path.is_symlink(),
                    "JOB_FILE_LINK_REJECTED",
                )

        return digest.hexdigest()

    def capture_spool(self):
        import copy
        import re
        from collections.abc import Mapping
        from types import SimpleNamespace

        loader = getattr(
            self.spool_plugin,
            "loadSelectedSpools",
            None,
        )

        self.require(
            callable(loader),
            "SPOOL_SELECTION_API_UNAVAILABLE",
        )

        models = loader()

        self.require(
            isinstance(models, (list, tuple)),
            "INVALID_SELECTED_SPOOL_RESPONSE",
        )

        frozen = []

        for model in models:
            if model is None:
                frozen.append(None)
                continue

            frozen.append({
                key: copy.deepcopy(
                    self.adapter.field(model, key)
                )
                for key in self.MODEL_FIELDS
            })

        snapshot_plugin = SimpleNamespace(
            loadSelectedSpools=lambda: frozen
        )

        selection = self.adapter.selected_spool(
            snapshot_plugin
        )

        self.require(
            selection.status == "AVAILABLE",
            selection.reason,
        )

        model = frozen[0]
        code = model.get("code")

        self.require(
            isinstance(code, str)
            and re.fullmatch(r"F[0-9]{4}", code)
            and code != "F0000",
            "INVALID_REGISTERED_ROLL_CODE",
        )

        registry = self.registry_reader()

        self.require(
            isinstance(registry, Mapping),
            "INVALID_ROLL_REGISTRY",
        )

        registry = copy.deepcopy(dict(registry))
        entry = registry.get(code)

        self.require(
            isinstance(entry, Mapping)
            and entry.get("state") == "registered"
            and str(entry.get("databaseId"))
            == str(selection.spool.database_id),
            "ROLL_REGISTRY_IDENTITY_MISMATCH",
        )

        calibration = (
            self.calibration_contract.read_calibration(
                model
            )
        )

        return selection, model, registry, calibration

    def capture(self, job):
        import json
        from dataclasses import asdict

        name, path = self.file_path(job)
        digest = self.file_digest(path)

        selection, model, registry, calibration = (
            self.capture_spool()
        )

        # The complete pre-start identity includes
        # material, remaining stock and calibration.
        # It is not a suitable running-job identity.
        fingerprint = {
            "storage": "local",
            "path": name,
            "sha256": digest,
            "roll_code": model["code"],
            "spool": asdict(selection.spool),
            "calibration": asdict(calibration),
            "registry_entry": registry[model["code"]],
        }

        encoded = json.dumps(
            fingerprint,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

        identity = self.lifecycle.JobIdentity(
            job_id=hashlib.sha256(encoded).hexdigest(),
            sha256=digest,
            spool_id=selection.spool.database_id,
        )

        self.require(
            self.lifecycle.valid_job(identity),
            "INVALID_CAPTURED_JOB_IDENTITY",
        )

        return (
            identity, path, selection,
            model, registry,
        )

    def identity_of(self, job):
        return self.capture(job)[0]

    def read_plan(self, job, expected, offsets):
        def review(reason):
            return self.material_preflight.Preflight(
                "REVIEW",
                reason,
                print_authorized=False,
            )

        try:
            if self.external_offsets_reader() is not False:
                return review("EXTERNAL_OFFSETS_NOT_DISABLED")

            identity, path, selection, model, registry = (
                self.capture(job)
            )

            if identity != expected:
                return review("PRESTART_IDENTITY_CHANGED")

            result = prepare_file(
                path=path,
                selection=selection,
                spool_model=model,
                registry=registry,
                material_core=self.material_core,
                adapter=self.adapter,
                policy=self.policy,
                calibration_contract=self.calibration_contract,
                material_preflight=self.material_preflight,
                calibrated_preflight=self.calibrated_preflight,
                strict_inspector=self.strict_inspector,
                spoolmanager_offsets_enabled=False,
                current_offsets=dict(offsets),
                tool_limits=self.tool_limits,
                bed_limits=self.bed_limits,
                reserve_length_mm=self.reserve_length_mm,
                length_inventory_verified=(
                    self.length_inventory_verified
                ),
            )

            if self.external_offsets_reader() is not False:
                return review("EXTERNAL_OFFSETS_CHANGED")

            try:
                current_identity = self.identity_of(job)

            except (OSError, ValueError, RuntimeError):
                return review(
                    "IDENTITY_UNVERIFIABLE_DURING_PREFLIGHT"
                )

            if current_identity != expected:
                return review("IDENTITY_CHANGED_DURING_PREFLIGHT")

            if result.print_authorized is not False:
                return review("UNEXPECTED_PRINT_AUTHORIZATION")

            if result.status == "READY_OFFLINE":
                if (
                    result.sha256 != expected.sha256
                    or result.spool_id != expected.spool_id
                ):
                    return review("PREFLIGHT_IDENTITY_MISMATCH")

            return result

        except Exception:
            return review("READ_ONLY_JOB_SOURCE_FAILED")

    def _runtime_fingerprint(self, captured):
        """Stable material identity without consumed inventory."""

        import json
        from dataclasses import asdict

        identity, path, selection, model, registry = captured

        calibration = (
            self.calibration_contract.read_calibration(model)
        )

        self.require(
            calibration.confirmed is True,
            "RUNTIME_CALIBRATION_UNCONFIRMED",
        )

        self.require(
            self.external_offsets_reader() is False,
            "RUNTIME_EXTERNAL_OFFSETS_UNVERIFIED",
        )

        spool = asdict(selection.spool)

        # These fields may change through normal consumption.
        # All other material properties remain bound.
        for key in (
            "used_weight_g",
            "remaining_weight_g",
            "used_length_mm",
            "remaining_length_mm",
        ):
            spool.pop(key)

        payload = {
            "version": 1,
            "storage": "local",
            "path": str(path),
            "sha256": identity.sha256,
            "roll_code": model["code"],
            "spool": spool,
            "calibration": asdict(calibration),
            "registry_entry": registry[model["code"]],
        }

        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

        return hashlib.sha256(encoded).hexdigest()

    def capture_runtime(self, job, expected):
        """Bind runtime token to the exact approved prestart job."""

        captured = self.capture(job)

        self.require(
            captured[0] == expected,
            "RUNTIME_PRESTART_IDENTITY_CHANGED",
        )

        return self._runtime_fingerprint(captured)

    def verify_runtime(self, job, expected, token):
        """Read-only runtime verification. Never authorizes print."""

        import hmac
        import re

        try:
            if (
                not self.lifecycle.valid_job(expected)
                or not isinstance(token, str)
                or not re.fullmatch(r"[a-f0-9]{64}", token)
            ):
                return False

            captured = self.capture(job)
            current = captured[0]

            if (
                current.sha256 != expected.sha256
                or current.spool_id != expected.spool_id
            ):
                return False

            observed = self._runtime_fingerprint(captured)

            return hmac.compare_digest(token, observed)

        except Exception:
            return False

from contextlib import contextmanager


@contextmanager
def sealed_execution_snapshot(
    path, expected_sha256, max_bytes
):
    """Linux-only immutable byte snapshot for offline testing.

    Not a production dispatch mechanism. The descriptor must
    remain open throughout the reader lifetime.
    """

    import re
    import sys

    if (
        not sys.platform.startswith("linux")
        or not hasattr(os, "memfd_create")
        or not hasattr(os, "MFD_ALLOW_SEALING")
    ):
        raise RuntimeError("SEALED_SNAPSHOT_UNSUPPORTED")

    import fcntl

    if (
        not isinstance(expected_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256)
        or type(max_bytes) is not int
        or max_bytes <= 0
    ):
        raise ValueError("INVALID_SNAPSHOT_ARGUMENTS")

    path = Path(path)

    if path.is_symlink():
        raise ValueError("SNAPSHOT_SOURCE_LINK_REJECTED")

    target_fd = os.memfd_create(
        "mv-verified-gcode",
        os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING,
    )

    try:
        flags = (
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC
        )

        source_fd = os.open(path, flags)

        with os.fdopen(source_fd, "rb") as stream:

            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or not 0 < before.st_size <= max_bytes
            ):
                raise ValueError("INVALID_SNAPSHOT_SOURCE_SIZE")

            digest = hashlib.sha256()
            count = 0

            while True:
                block = stream.read(1024 * 1024)

                if not block:
                    break

                count += len(block)

                if count > max_bytes:
                    raise ValueError("SNAPSHOT_TOO_LARGE")

                digest.update(block)
                view = memoryview(block)

                while view:
                    written = os.write(target_fd, view)

                    if written <= 0:
                        raise OSError("SNAPSHOT_WRITE_FAILED")

                    view = view[written:]

            after = os.fstat(stream.fileno())

            if (
                ReadOnlyJobSource.stat_identity(before)
                != ReadOnlyJobSource.stat_identity(after)
                or count != before.st_size
            ):
                raise ValueError(
                    "SNAPSHOT_SOURCE_CHANGED_DURING_READ"
                )

        if digest.hexdigest() != expected_sha256:
            raise ValueError("SNAPSHOT_DIGEST_MISMATCH")

        seals = (
            fcntl.F_SEAL_WRITE
            | fcntl.F_SEAL_GROW
            | fcntl.F_SEAL_SHRINK
            | fcntl.F_SEAL_SEAL
        )

        fcntl.fcntl(
            target_fd,
            fcntl.F_ADD_SEALS,
            seals,
        )

        observed = fcntl.fcntl(
            target_fd, fcntl.F_GET_SEALS
        )

        if observed & seals != seals:
            raise RuntimeError("SNAPSHOT_SEAL_FAILED")

        os.lseek(target_fd, 0, os.SEEK_SET)

        snapshot = Path("/proc/self/fd") / str(target_fd)

        if not snapshot.is_file():
            raise RuntimeError("SNAPSHOT_DESCRIPTOR_UNAVAILABLE")

        # Verify the exact bytes that the native reader can open.
        verification = hashlib.sha256()

        with snapshot.open("rb") as stream:
            while True:
                block = stream.read(1024 * 1024)

                if not block:
                    break

                verification.update(block)

        if verification.hexdigest() != expected_sha256:
            raise RuntimeError("SEALED_SNAPSHOT_DIGEST_MISMATCH")

        yield snapshot

    finally:
        os.close(target_fd)

@contextmanager
def guarded_native_reader(
    path,
    job,
    controller,
    reader_factory,
    max_bytes,
):
    """Offline bridge between offset ownership and native reader.

    Retains the sealed file for the entire reader lifetime.
    No live printer or production dispatch is supported.
    """

    if getattr(
        controller.port, "simulation_only", None
    ) is not True:
        raise ValueError("SIMULATION_PORT_REQUIRED")

    lifecycle = controller.lifecycle

    def observe(allowed_phases):

        with controller.lock:

            if (
                not controller.available()
                or controller.state.job != job
                or controller.state.phase not in allowed_phases
                or controller.deferred_terminal_job is not None
            ):
                raise RuntimeError("NATIVE_READER_OWNER_INVALID")

            values = controller.observations()

            if values["spoolmanager_offsets_enabled"] is not False:
                raise RuntimeError("NATIVE_READER_EXTERNAL_OFFSETS")

            if not lifecycle.offsets_match(
                values["current_offsets"],
                controller.state.tool_offset,
            ):
                raise RuntimeError("NATIVE_READER_OFFSET_CONFLICT")

            return values

    def start_check():

        values = observe({"START_PENDING"})

        if values["printer_idle"] is not True:
            raise RuntimeError("NATIVE_READER_PRINTER_NOT_IDLE")

    def read_offsets():

        values = observe({"START_PENDING", "ACTIVE"})

        return dict(values["current_offsets"])

    if not lifecycle.valid_job(job):
        raise ValueError("INVALID_NATIVE_READER_JOB")

    start_check()

    with sealed_execution_snapshot(
        path, job.sha256, max_bytes
    ) as snapshot:

        start_check()

        reader = reader_factory(
            str(snapshot),
            offsets_callback=read_offsets,
            current_tool_callback=lambda: 0,
            user=None,
        )

        try:
            start_check()

            reader.start()

            yield reader

        finally:
            reader.close()

class NativeDispatchSession:
    """Single-use native execution candidate.

    The caller must exclusively gate native job dispatch and
    supply trusted, session-specific native events.

    This module does not register a printer factory or hooks.
    """

    def __init__(
        self, printer, controller, source, reader_type
    ):
        from contextlib import ExitStack

        if controller.native_mode is not True:
            raise ValueError("NATIVE_CONTROLLER_REQUIRED")

        if controller.port.printer is not printer:
            raise ValueError("NATIVE_PRINTER_MISMATCH")

        self.printer = printer
        self.controller = controller
        self.source = source
        self.reader_type = reader_type

        self.connection = controller.port._connection()
        self.comm = getattr(self.connection, "_comm", None)

        if self.comm is None:
            raise ValueError("NATIVE_COMM_REQUIRED")

        self.resources = ExitStack()
        self.job = None
        self.original_reader = None
        self.reader = None
        self.runtime_token = None
        self.attempted = False
        self.dispatched = False
        self.released = False
        self.resume_pending = False

    def _bound_connection(self):

        connection = self.controller.port._connection()

        if (
            connection is not self.connection
            or getattr(connection, "_comm", None)
            is not self.comm
        ):
            raise RuntimeError("NATIVE_COMM_CHANGED")

    def _offsets(self):

        # No controller lock acquisition from the native
        # reader's file-handle mutex.
        ctl = self.controller

        self._bound_connection()

        state = ctl.state

        if (
            state.job != self.job
            or state.phase not in {
                "START_PENDING", "ACTIVE", "PAUSED"
            }
            or ctl.deferred_terminal_job is not None
            or ctl.port.external_offsets_enabled() is not False
        ):
            raise RuntimeError("NATIVE_EXECUTION_OWNER_INVALID")

        values = ctl.journal.normalize_native_offsets(
            ctl.port.read_offsets(),
            ctl.lifecycle,
        )

        if not ctl.lifecycle.offsets_match(
            values, state.tool_offset
        ):
            raise RuntimeError("NATIVE_EXECUTION_OFFSET_CONFLICT")

        return values

    def _current_tool(self):

        tool = self.comm.getCurrentTool()

        if type(tool) is not int or tool != 0:
            raise RuntimeError("UNEXPECTED_NATIVE_TOOL")

        return tool

    def _selected(self):
        return getattr(self.printer, "_selected_job", None)

    def _release_idle(self):

        self._bound_connection()

        if self.controller.port.is_idle() is not True:
            raise RuntimeError("EXECUTION_RELEASE_REQUIRES_IDLE")

        if self.reader is not None:

            self.reader.close()

            if self.comm._currentFile is self.reader:
                self.comm._currentFile = self.original_reader

        self.resources.close()
        self.released = True

    def _reject_before_dispatch(self, reason):

        ctl = self.controller

        try:
            self._release_idle()

            if (
                ctl.state.job == self.job
                and self.job is not None
                and ctl.state.phase in {
                    "ARMED", "START_PENDING"
                }
            ):
                ctl.event("START_REJECTED", self.job)

            if ctl.state.phase == "RECOVERY":
                return ctl.result("REVIEW", reason)

            return ctl.result("BLOCK", reason)

        except Exception:
            return ctl.recovery("PRE_DISPATCH_CLEANUP_FAILED")

    def start(self, dispatch):

        ctl = self.controller

        with ctl.lock:

            if (
                self.attempted
                or not ctl.available()
                or ctl.state.phase != "IDLE"
            ):
                return ctl.result(
                    "BLOCK", "NATIVE_EXECUTION_ALREADY_OWNED"
                )

            self.attempted = True

            try:
                self._bound_connection()

                if ctl.port.is_idle() is not True:
                    return ctl.result("BLOCK", "PRINTER_NOT_IDLE")

                selected = self._selected()
                self.job = self.source.identity_of(selected)

                _, path = self.source.file_path(selected)

                original = self.comm._currentFile

                if (
                    type(original) is not self.reader_type
                    or Path(original.getFilename()).resolve()
                    != Path(path).resolve()
                ):
                    return self._reject_before_dispatch(
                        "NATIVE_SELECTED_FILE_MISMATCH"
                    )

                self.original_reader = original

                snapshot = self.resources.enter_context(
                    sealed_execution_snapshot(
                        path,
                        self.job.sha256,
                        self.source.material_core.MAX_BYTES,
                    )
                )

                initial = self.source.read_plan(
                    selected,
                    self.job,
                    ctl.observations()["current_offsets"],
                )

                if self.source.identity_of(
                    self._selected()
                ) != self.job:
                    return self._reject_before_dispatch(
                        "IDENTITY_CHANGED_BEFORE_APPLY"
                    )

                armed = ctl.prepare(self.job, initial)

                if (
                    armed.status != "READY_OFFLINE"
                    or armed.state.phase != "ARMED"
                ):
                    self._release_idle()
                    return armed

                fresh = self.source.read_plan(
                    self._selected(),
                    self.job,
                    ctl.owned_offset_baseline(self.job),
                )

                checked = ctl.check_start(self.job, fresh)

                if (
                    checked.status != "READY_OFFLINE"
                    or checked.state.phase != "START_PENDING"
                ):
                    self._release_idle()
                    return checked

                self.runtime_token = self.source.capture_runtime(
                    self._selected(), self.job
                )

                source_name = original.getFilename()

                base_reader = self.reader_type

                class BoundReader(base_reader):

                    def __init__(inner, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        inner._mv_started_once = False

                    def getFilename(inner):
                        return source_name

                    def start(inner):

                        if inner._mv_started_once:
                            raise RuntimeError(
                                "SEALED_READER_RESTART_REJECTED"
                            )

                        inner._mv_started_once = True
                        return super().start()

                self.reader = BoundReader(
                    str(snapshot),
                    offsets_callback=self._offsets,
                    current_tool_callback=self._current_tool,
                    user=original.getUser(),
                )

                self._bound_connection()

                if (
                    self.comm._currentFile is not original
                    or ctl.port.is_idle() is not True
                    or self.source.identity_of(
                        self._selected()
                    ) != self.job
                    or self.source.verify_runtime(
                        self._selected(),
                        self.job,
                        self.runtime_token,
                    ) is not True
                ):
                    return self._reject_before_dispatch(
                        "NATIVE_DISPATCH_BINDING_CHANGED"
                    )

                self._offsets()

                self.comm._currentFile = self.reader

                self.dispatched = True

            except Exception:
                return self._reject_before_dispatch(
                    "NATIVE_PRE_DISPATCH_EXCEPTION"
                )

        # Native start may synchronously emit callbacks.
        # Do not retain the controller lock across dispatch.
        try:
            dispatch()

        except Exception:
            with ctl.lock:
                return ctl.recovery(
                    "NATIVE_DISPATCH_OUTCOME_UNCERTAIN"
                )

        return ctl.result(
            "PENDING", "NATIVE_DISPATCH_RETURNED"
        )

    def resume(self, dispatch):

        ctl = self.controller

        with ctl.lock:

            if (
                not self.dispatched
                or self.released
                or self.resume_pending
                or ctl.state.phase != "PAUSED"
            ):
                return ctl.result(
                    "BLOCK", "NATIVE_RESUME_UNAVAILABLE"
                )

            try:
                self._bound_connection()

                if (
                    self.comm._currentFile is not self.reader
                    or self.source.verify_runtime(
                        self._selected(),
                        self.job,
                        self.runtime_token,
                    ) is not True
                ):
                    return ctl.recovery(
                        "NATIVE_RESUME_IDENTITY_CHANGED"
                    )

                result = ctl.check_resume(self.job)

                if result.status != "READY_OFFLINE":
                    return result

                self._offsets()

                self.resume_pending = True

            except Exception:
                return ctl.recovery(
                    "NATIVE_RESUME_CHECK_FAILED"
                )

        try:
            dispatch()

        except Exception:
            with ctl.lock:
                return ctl.recovery(
                    "NATIVE_RESUME_OUTCOME_UNCERTAIN"
                )

        return ctl.result(
            "PENDING", "NATIVE_RESUME_RETURNED"
        )

    def event(self, name, job):

        ctl = self.controller

        with ctl.lock:

            if (
                not self.dispatched
                or self.released
                or job != self.job
                or ctl.state.job != self.job
            ):
                return ctl.result(
                    "BLOCK", "NATIVE_SESSION_EVENT_MISMATCH"
                )

            try:
                self._bound_connection()

                if name in ctl.lifecycle.TERMINAL_EVENTS:

                    if ctl.port.is_idle() is True:
                        self._release_idle()

                    return ctl.event(name, job)

                result = ctl.event(name, job)

                if name == "RESUMED":
                    self.resume_pending = False

                return result

            except Exception:
                return ctl.recovery(
                    "NATIVE_SESSION_EVENT_FAILED"
                )

    def poll_idle(self):

        ctl = self.controller

        with ctl.lock:

            if ctl.deferred_terminal_job != self.job:
                return ctl.result(
                    "NOOP", "NO_NATIVE_TERMINAL_CLEANUP"
                )

            if self.job is None:
                return ctl.result(
                    "NOOP", "NO_NATIVE_EXECUTION"
                )

            try:
                self._bound_connection()

                if ctl.port.is_idle() is not True:
                    return ctl.result(
                        "PENDING", "WAITING_FOR_PRINTER_IDLE"
                    )

                if not self.released:
                    self._release_idle()

                return ctl.process_deferred_terminal()

            except Exception:
                return ctl.recovery(
                    "NATIVE_TERMINAL_CLEANUP_FAILED"
                )
