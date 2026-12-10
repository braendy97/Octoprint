import hashlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "plugin/helpers"


def load_path(name, path):
    key = "cura01n_" + name
    spec = importlib.util.spec_from_file_location(key, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


def load(name):
    return load_path(name, HELPERS / (name + ".py"))


fixtures = load_path(
    "fixtures",
    ROOT / "tests/test_calibrated_preflight.py",
)

core = fixtures.core
adapter = fixtures.adapter
policy = fixtures.policy
calibration = fixtures.calibration
preflight = fixtures.preflight
integration = fixtures.integration

strict = load("print_gcode_inspector")
verified = load("verified_file_preflight")


def execute(path, model=None, **changes):
    if model is None:
        model = fixtures.row()

    options = {
        "path": path,
        "selection": adapter.Selection(
            "AVAILABLE",
            "TEST",
            adapter.snapshot(model),
        ),
        "spool_model": model,
        "registry": {
            "TEST-123": {
                "state": "registered",
                "databaseId": 123,
            }
        },
        "material_core": core,
        "adapter": adapter,
        "policy": policy,
        "calibration_contract": calibration,
        "material_preflight": preflight,
        "calibrated_preflight": integration,
        "strict_inspector": strict,
        "spoolmanager_offsets_enabled": False,
        "current_offsets": {"tool0": 0, "bed": 0},
        "tool_limits": (190, 230),
        "bed_limits": (40, 80),
    }

    options.update(changes)
    return verified.prepare_file(**options)


def create_file(tmp_path, raw=None):
    path = tmp_path / "test.gcode"

    if raw is None:
        raw = fixtures.gcode()

    path.write_bytes(raw)
    return path


def test_real_strict_inspector(tmp_path):
    path = create_file(tmp_path)
    result = execute(path)

    assert result.status == "READY_OFFLINE", result
    assert result.tool_offset == -10
    assert result.bed_offset == 0
    assert result.print_authorized is False


def test_original_file_unchanged(tmp_path):
    path = create_file(tmp_path)
    original = path.read_bytes()
    timestamp = path.stat().st_mtime_ns

    result = execute(path)

    assert result.sha256 == hashlib.sha256(original).hexdigest()
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == timestamp


def test_material_mismatch(tmp_path):
    path = create_file(
        tmp_path,
        fixtures.gcode("PETG", 245, 80),
    )

    result = execute(path)

    assert result.status == "BLOCK", result


def test_missing_file(tmp_path):
    result = execute(tmp_path / "missing.gcode")

    assert result.status == "REVIEW"
    assert result.print_authorized is False


def test_directory_rejected(tmp_path):
    result = execute(tmp_path)

    assert result.status == "REVIEW"


def test_empty_file(tmp_path):
    path = create_file(tmp_path, b"")

    assert execute(path).reason == "INVALID_GCODE_SIZE"


def test_oversized_file(tmp_path, monkeypatch):
    path = create_file(tmp_path)

    monkeypatch.setattr(core, "MAX_BYTES", 10)

    assert execute(path).reason == "INVALID_GCODE_SIZE"


def test_external_inspection_rejected(tmp_path):
    path = create_file(tmp_path)

    result = execute(
        path,
        strict_inspection={
            "status": "INSPECTED",
            "issues": [],
        },
    )

    assert result.reason == "EXTERNAL_INSPECTION_NOT_ACCEPTED"


def test_inspector_failure(tmp_path):
    path = create_file(tmp_path)

    def fail(*args):
        raise RuntimeError("test")

    result = execute(
        path,
        strict_inspector=SimpleNamespace(
            inspect_gcode=fail
        ),
    )

    assert result.reason == "STRICT_INSPECTION_FAILED"


def test_inspector_digest_mismatch(tmp_path):
    path = create_file(tmp_path)

    def wrong_digest(*args):
        return {"sha256": "wrong"}

    result = execute(
        path,
        strict_inspector=SimpleNamespace(
            inspect_gcode=wrong_digest
        ),
    )

    assert result.reason == "STRICT_INSPECTION_DIGEST_MISMATCH"


@pytest.mark.parametrize(
    "extra",
    [
        b"M104 S225\n",
        b"M104S215\n",
        b"M104 S215 S220\n",
        b"M109 T1 S215\n",
        b"M141 S50\n",
        b"M104 Sbad\n",
    ],
)
def test_unusual_heating_requires_review(tmp_path, extra):
    raw = fixtures.gcode().replace(
        b"G1 X10",
        extra + b"G1 X10",
    )

    path = create_file(tmp_path, raw)
    result = execute(path)

    assert result.status == "REVIEW", result
    assert result.print_authorized is False


def test_uncalibrated_spool(tmp_path):
    path = create_file(tmp_path)

    result = execute(
        path,
        model=fixtures.row(labels=["Unkalibriert"]),
    )

    assert result.status == "REVIEW"
    assert result.tool_offset is None


def test_empty_spool(tmp_path):
    path = create_file(tmp_path)

    result = execute(
        path,
        model=fixtures.row(labels=["Leer"]),
    )

    assert result.status == "BLOCK"


def test_optional_density(tmp_path):
    path = create_file(tmp_path)

    result = execute(
        path,
        model=fixtures.row(density=None),
    )

    assert result.status == "REVIEW"


def test_conflicting_offsets(tmp_path):
    path = create_file(tmp_path)

    result = execute(
        path,
        current_offsets={"tool0": 10, "bed": 0},
    )

    assert result.status == "REVIEW"


def test_spoolmanager_offsets_enabled(tmp_path):
    path = create_file(tmp_path)

    result = execute(
        path,
        spoolmanager_offsets_enabled=True,
    )

    assert result.status == "REVIEW"


def test_temporary_snapshot_removed(tmp_path):
    path = create_file(tmp_path)
    inspected_paths = []

    def inspect(snapshot, selected_policy):
        inspected_paths.append(Path(snapshot))

        assert Path(snapshot).read_bytes() == path.read_bytes()

        return strict.inspect_gcode(
            snapshot,
            selected_policy,
        )

    result = execute(
        path,
        strict_inspector=SimpleNamespace(
            inspect_gcode=inspect
        ),
    )

    assert result.status == "READY_OFFLINE", result
    assert len(inspected_paths) == 1
    assert not inspected_paths[0].exists()

class ReadOnlyTestFileManager:
    def __init__(self, root):
        self.root = root
        self.outside = None

    def path_in_storage(self, storage, name):
        assert storage == "local"
        return name

    def path_on_disk(self, storage, name):
        assert storage == "local"

        if self.outside is not None:
            return str(self.outside)

        return str(self.root / name)


@pytest.fixture
def readonly_job(tmp_path):
    native = load_path(
        "native_controller_fixtures",
        ROOT / "tests/test_offset_controller.py",
    )

    root = tmp_path / "uploads"
    root.mkdir()

    file = root / "test.gcode"
    file.write_bytes(fixtures.gcode())

    manager = ReadOnlyTestFileManager(root)

    model = fixtures.row(code="F0123")

    registry = {
        "F0123": {
            "state": "registered",
            "databaseId": 123,
        }
    }

    external = {"enabled": False}
    selected = [model]

    source = verified.ReadOnlyJobSource(
        file_manager=manager,
        upload_root=root,
        spool_plugin=SimpleNamespace(
            loadSelectedSpools=lambda: selected
        ),
        registry_reader=lambda: registry,
        external_offsets_reader=lambda: external["enabled"],
        lifecycle=native.lc,
        material_core=core,
        adapter=adapter,
        policy=policy,
        calibration_contract=calibration,
        material_preflight=preflight,
        calibrated_preflight=integration,
        strict_inspector=strict,
        tool_limits=(190, 230),
        bed_limits=(40, 80),
    )

    job = SimpleNamespace(
        storage="local",
        path="test.gcode",
    )

    return SimpleNamespace(
        source=source,
        job=job,
        file=file,
        root=root,
        model=model,
        registry=registry,
        selected=selected,
        external=external,
        manager=manager,
        native=native,
        tmp_path=tmp_path,
    )


def readonly_plan(context, identity):
    return context.source.read_plan(
        context.job,
        identity,
        {"tool0": 0, "bed": 0},
    )


def test_readonly_job_valid_real_preflight(readonly_job):
    c = readonly_job

    identity = c.source.identity_of(c.job)

    assert identity == c.source.identity_of(c.job)

    assert identity.sha256 == hashlib.sha256(
        c.file.read_bytes()
    ).hexdigest()

    assert identity.spool_id == 123

    result = readonly_plan(c, identity)

    assert result.status == "READY_OFFLINE", result
    assert result.tool_offset == -10
    assert result.bed_offset == 0
    assert result.print_authorized is False


def test_readonly_job_file_unchanged(readonly_job):
    c = readonly_job

    original = c.file.read_bytes()
    timestamp = c.file.stat().st_mtime_ns

    result = readonly_plan(
        c, c.source.identity_of(c.job)
    )

    assert result.status == "READY_OFFLINE", result
    assert c.file.read_bytes() == original
    assert c.file.stat().st_mtime_ns == timestamp


def test_readonly_job_changed_file(readonly_job):
    c = readonly_job
    identity = c.source.identity_of(c.job)

    c.file.write_bytes(
        c.file.read_bytes() + b"\n; changed"
    )

    assert c.source.identity_of(c.job) != identity
    assert readonly_plan(c, identity).status == "REVIEW"


def test_readonly_job_other_path_same_bytes(readonly_job):
    c = readonly_job
    identity = c.source.identity_of(c.job)

    other = c.root / "other.gcode"
    other.write_bytes(c.file.read_bytes())

    c.job.path = "other.gcode"

    changed = c.source.identity_of(c.job)

    assert changed.sha256 == identity.sha256
    assert changed != identity

    assert readonly_plan(c, identity).status == "REVIEW"


@pytest.mark.parametrize(
    "change",
    [
        "roll",
        "temperature",
        "calibration_date",
        "remaining",
        "material",
        "density",
        "diameter",
        "registry",
        "empty",
    ],
)
def test_readonly_job_material_changes(
    readonly_job, change
):
    c = readonly_job
    identity = c.source.identity_of(c.job)

    if change == "roll":
        c.model["databaseId"] = 456
        c.registry["F0123"]["databaseId"] = 456

    elif change == "temperature":
        c.model["temperature"] = 210

    elif change == "calibration_date":
        c.model["labels"][2] = (
            "Kalibriert am: 2026-12-10T00:00:00+00:00"
        )

    elif change == "remaining":
        c.model["remainingWeight"] = 790
        c.model["usedWeight"] = 210

    elif change == "material":
        c.model["material"] = "PETG"

    elif change == "density":
        c.model["density"] = 1.25

    elif change == "diameter":
        c.model["diameter"] = 2.85

    elif change == "registry":
        c.registry["F0123"]["state"] = "archived"

    elif change == "empty":
        c.model["remainingWeight"] = 0
        c.model["usedWeight"] = 1000

    result = readonly_plan(c, identity)

    assert result.status != "READY_OFFLINE"
    assert result.print_authorized is False


@pytest.mark.parametrize(
    "path",
    [
        "../test.gcode",
        "/test.gcode",
        "folder/../test.gcode",
        "folder//test.gcode",
        "C:/test.gcode",
        "test.stl",
    ],
)
def test_readonly_job_invalid_path(readonly_job, path):
    c = readonly_job
    c.job.path = path

    with pytest.raises(ValueError):
        c.source.identity_of(c.job)


def test_readonly_job_external_file(readonly_job):
    c = readonly_job

    outside = c.tmp_path / "outside.gcode"
    outside.write_bytes(c.file.read_bytes())

    c.manager.outside = outside

    with pytest.raises(
        ValueError, match="NATIVE_FILE_PATH_MISMATCH"
    ):
        c.source.identity_of(c.job)


def test_readonly_job_nonlocal_storage(readonly_job):
    c = readonly_job
    c.job.storage = "sdcard"

    with pytest.raises(
        ValueError, match="UNSUPPORTED_JOB_STORAGE"
    ):
        c.source.identity_of(c.job)


@pytest.mark.parametrize(
    "enabled", [True, None]
)
def test_readonly_job_external_offsets(
    readonly_job, enabled
):
    c = readonly_job
    identity = c.source.identity_of(c.job)

    c.external["enabled"] = enabled

    result = readonly_plan(c, identity)

    assert result.reason == "EXTERNAL_OFFSETS_NOT_DISABLED"
    assert result.print_authorized is False


def test_readonly_job_no_spool(readonly_job):
    c = readonly_job
    c.selected.clear()

    with pytest.raises(
        ValueError, match="NO_SELECTED_SPOOL"
    ):
        c.source.identity_of(c.job)


def test_readonly_job_multiple_spools(readonly_job):
    c = readonly_job

    c.selected.append(
        fixtures.row(
            databaseId=456,
            code="F0456",
        )
    )

    with pytest.raises(
        ValueError, match="MULTIPLE_TOOLS_SELECTED"
    ):
        c.source.identity_of(c.job)


def test_readonly_job_missing_file(readonly_job):
    c = readonly_job
    identity = c.source.identity_of(c.job)

    c.file.unlink()

    assert readonly_plan(c, identity).status == "REVIEW"


def test_readonly_job_change_during_preflight(
    readonly_job, monkeypatch
):
    c = readonly_job
    identity = c.source.identity_of(c.job)
    original = verified.prepare_file

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        c.file.write_bytes(
            c.file.read_bytes() + b"\n; changed"
        )

        return result

    monkeypatch.setattr(
        verified, "prepare_file", changed
    )

    result = readonly_plan(c, identity)

    assert result.reason == (
        "IDENTITY_CHANGED_DURING_PREFLIGHT"
    )

    assert result.print_authorized is False


def test_readonly_job_roll_change_during_preflight(
    readonly_job, monkeypatch
):
    c = readonly_job
    identity = c.source.identity_of(c.job)
    original = verified.prepare_file

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        c.model["databaseId"] = 456
        c.registry["F0123"]["databaseId"] = 456

        return result

    monkeypatch.setattr(
        verified, "prepare_file", changed
    )

    result = readonly_plan(c, identity)

    assert result.reason == (
        "IDENTITY_CHANGED_DURING_PREFLIGHT"
    )


@pytest.mark.parametrize("immediate", [False, True])
def test_readonly_job_native_simulation(
    readonly_job, immediate
):
    c = readonly_job
    n = c.native

    port = n.Port()

    ctl = n.controller.Controller(
        n.lc,
        n.journal,
        c.tmp_path / "controller.json",
        port,
    )

    assert ctl.initialize().status == "READY_OFFLINE"

    printer_type = (
        n.controller.make_simulated_native_printer(
            n.FakeNativePrinter,
            ctl,
            c.source.identity_of,
            lambda printer: printer.selected,
            lambda printer, identity, offsets:
                c.source.read_plan(
                    printer.selected,
                    identity,
                    offsets,
                ),
        )
    )

    printer = printer_type()

    if immediate:
        result = printer.set_job(
            c.job,
            print_after_select=True,
        )
    else:
        printer.set_job(c.job)
        result = printer.start_print()

    assert result.status == "PENDING", result
    assert result.print_authorized is False
    assert ctl.state.phase == "START_PENDING"
    assert len(printer.start_calls) == 1
    assert port.offsets["tool0"] == -10


def test_readonly_job_path_api_metadata_independent(
    readonly_job, monkeypatch
):
    c = readonly_job

    path_type = type(c.file)
    original_stat = path_type.stat

    def alternate_stat(path, *args, **kwargs):

        info = original_stat(path, *args, **kwargs)

        if (
            path != c.file
            or kwargs.get("follow_symlinks") is False
        ):
            return info

        # Emulate a platform whose path API returns
        # a different inode representation.
        return SimpleNamespace(
            st_dev=info.st_dev,
            st_ino=info.st_ino + 987654321,
            st_size=info.st_size,
            st_mode=info.st_mode,
            st_mtime_ns=info.st_mtime_ns,
            st_ctime_ns=info.st_ctime_ns,
        )

    monkeypatch.setattr(
        path_type, "stat", alternate_stat
    )

    digest = c.source.file_digest(c.file)

    assert digest == hashlib.sha256(
        c.file.read_bytes()
    ).hexdigest()


def test_readonly_job_descriptor_identity_conflict(
    readonly_job, monkeypatch
):
    c = readonly_job

    original_fstat = verified.os.fstat
    calls = []

    def changed_fstat(descriptor):

        info = original_fstat(descriptor)
        calls.append(descriptor)

        if len(calls) != 3:
            return info

        # Simulate a different file behind the
        # path when the confirmation handle opens.
        return SimpleNamespace(
            st_dev=info.st_dev,
            st_ino=info.st_ino + 1,
            st_size=info.st_size,
            st_mode=info.st_mode,
            st_mtime_ns=info.st_mtime_ns,
            st_ctime_ns=info.st_ctime_ns,
        )

    monkeypatch.setattr(
        verified.os, "fstat", changed_fstat
    )

    with pytest.raises(
        ValueError,
        match="JOB_FILE_CHANGED_DURING_READ",
    ):
        c.source.file_digest(c.file)

    assert len(calls) == 3


def test_readonly_job_removed_during_preflight(
    readonly_job, monkeypatch
):
    c = readonly_job
    identity = c.source.identity_of(c.job)

    original = verified.prepare_file

    def removed(*args, **kwargs):

        result = original(*args, **kwargs)
        c.file.unlink()

        return result

    monkeypatch.setattr(
        verified, "prepare_file", removed
    )

    result = readonly_plan(c, identity)

    assert result.status == "REVIEW"
    assert result.reason == (
        "IDENTITY_UNVERIFIABLE_DURING_PREFLIGHT"
    )
    assert result.print_authorized is False

def make_runtime_printer(context):
    c = context
    n = c.native
    port = n.Port()

    ctl = n.controller.Controller(
        n.lc,
        n.journal,
        c.tmp_path / "runtime-controller.json",
        port,
    )

    assert ctl.initialize().status == "READY_OFFLINE"

    printer_type = (
        n.controller.make_simulated_native_printer(
            n.FakeNativePrinter,
            ctl,
            c.source.identity_of,
            lambda printer: printer.selected,
            lambda printer, identity, offsets:
                c.source.read_plan(
                    printer.selected, identity, offsets
                ),
            runtime_capture=c.source.capture_runtime,
            runtime_verify=c.source.verify_runtime,
        )
    )

    return printer_type(), ctl, port


def pause_runtime_printer(c, immediate=False):
    printer, ctl, port = make_runtime_printer(c)

    if immediate:
        result = printer.set_job(
            c.job, print_after_select=True
        )
    else:
        printer.set_job(c.job)
        result = printer.start_print()

    assert result.status == "PENDING", result
    assert result.print_authorized is False

    original = ctl.state.job

    port.idle = False

    assert ctl.event(
        "STARTED", original
    ).state.phase == "ACTIVE"

    assert ctl.event(
        "PAUSED", original
    ).state.phase == "PAUSED"

    printer.ready = False
    printer.paused = True

    return printer, ctl, port, original


@pytest.mark.parametrize("immediate", [False, True])
def test_runtime_identity_normal_consumption(
    readonly_job, immediate
):
    c = readonly_job

    printer, ctl, port, original = pause_runtime_printer(
        c, immediate
    )

    c.model["usedWeight"] = 225
    c.model["remainingWeight"] = 775

    # Full prestart identity has changed.
    assert c.source.identity_of(c.job) != original

    assert readonly_plan(
        c, original
    ).status != "READY_OFFLINE"

    # But a valid running-job identity remains.
    result = printer.resume_print()

    assert result.status == "PENDING", result
    assert result.print_authorized is False
    assert len(printer.resume_calls) == 1
    assert ctl.state.job == original
    assert port.offsets["tool0"] == -10


@pytest.mark.parametrize(
    "change",
    [
        "roll",
        "file",
        "calibration",
        "material",
        "archive",
        "empty",
        "external",
        "registry",
    ],
)
def test_runtime_identity_change_blocks(
    readonly_job, change
):
    c = readonly_job

    printer, ctl, port, original = pause_runtime_printer(c)

    if change == "roll":
        c.model["databaseId"] = 456
        c.registry["F0123"]["databaseId"] = 456

    elif change == "file":
        c.file.write_bytes(
            c.file.read_bytes() + b"\n; changed"
        )

    elif change == "calibration":
        c.model["labels"][2] = (
            "Kalibriert am: 2026-12-10T01:00:00+00:00"
        )

    elif change == "material":
        c.model["material"] = "PETG"

    elif change == "archive":
        c.model["isActive"] = False

    elif change == "empty":
        c.model["remainingWeight"] = 0
        c.model["usedWeight"] = 1000

    elif change == "external":
        c.external["enabled"] = True

    elif change == "registry":
        c.registry["F0123"]["state"] = "archived"

    result = printer.resume_print()

    assert result.status in ("BLOCK", "REVIEW")
    assert result.print_authorized is False
    assert printer.resume_calls == []
    assert port.offsets["tool0"] == -10


def test_runtime_identity_missing_binding(
    readonly_job
):
    c = readonly_job

    printer, ctl, port, original = pause_runtime_printer(c)

    # Simulate loss of the in-memory runtime context.
    another = type(printer)()
    another.selected = c.job
    another.ready = False
    another.paused = True

    result = another.resume_print()

    assert result.status in ("BLOCK", "REVIEW")
    assert result.print_authorized is False
    assert another.resume_calls == []


def test_runtime_identity_callback_pair_required(
    readonly_job
):
    c = readonly_job

    printer, ctl, port = make_runtime_printer(c)
    n = c.native

    with pytest.raises(
        ValueError,
        match="RUNTIME_CALLBACK_PAIR_REQUIRED",
    ):
        n.controller.make_simulated_native_printer(
            n.FakeNativePrinter,
            ctl,
            c.source.identity_of,
            lambda printer: printer.selected,
            lambda *args: None,
            runtime_capture=c.source.capture_runtime,
        )


def test_runtime_identity_stale_prestart_rejected(
    readonly_job
):
    c = readonly_job
    original = c.source.identity_of(c.job)

    c.model["usedWeight"] = 225
    c.model["remainingWeight"] = 775

    with pytest.raises(
        ValueError,
        match="RUNTIME_PRESTART_IDENTITY_CHANGED",
    ):
        c.source.capture_runtime(c.job, original)
