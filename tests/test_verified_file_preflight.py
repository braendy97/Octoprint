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
