import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "plugin" / "helpers"


def load_module(name):
    key = "journal_test_" + name
    spec = importlib.util.spec_from_file_location(
        key, HELPERS / (name + ".py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


lc = load_module("offset_lifecycle")
journal = load_module("offset_journal")

JOB = lc.JobIdentity(
    "local:test.gcode",
    "a" * 64,
    42,
)


@pytest.mark.parametrize("phase", sorted(journal.PHASES))
def test_roundtrip(tmp_path, phase):
    state = (
        lc.State()
        if phase == "IDLE"
        else lc.State(phase, JOB, -10.0)
    )
    path = tmp_path / "offset.json"
    journal.save(path, state, lc)
    assert journal.load(path, lc) == state
    assert list(tmp_path.iterdir()) == [path]


def test_missing(tmp_path):
    assert journal.load(
        tmp_path / "missing.json", lc
    ) is None


def test_atomic_replace(tmp_path):
    path = tmp_path / "offset.json"
    journal.save(
        path, lc.State("ACTIVE", JOB, -10), lc
    )
    journal.save(path, lc.State(), lc)
    assert journal.load(path, lc) == lc.State()


@pytest.mark.parametrize("raw", [
    b"",
    b"invalid",
    b"{}",
    b"x" * 16385,
    b'{"body":{},"body":{},"sha256":"x"}',
])
def test_corrupt(tmp_path, raw):
    path = tmp_path / "offset.json"
    path.write_bytes(raw)

    with pytest.raises(journal.JournalError):
        journal.load(path, lc)


def test_checksum(tmp_path):
    path = tmp_path / "offset.json"
    journal.save(
        path, lc.State("ACTIVE", JOB, -10), lc
    )
    path.write_bytes(
        path.read_bytes().replace(b"ACTIVE", b"PAUSED")
    )
    with pytest.raises(journal.JournalError):
        journal.load(path, lc)


@pytest.mark.parametrize("state", [
    lc.State("UNKNOWN"),
    lc.State("ACTIVE"),
    lc.State("IDLE", JOB, 0),
    lc.State("IDLE", None, 10),
    lc.State("ACTIVE", JOB, float("nan")),
    lc.State("ACTIVE", JOB, True),
    lc.State(
        "ACTIVE",
        lc.JobIdentity("job", "bad", 42),
        0,
    ),
])
def test_invalid_state(state):
    with pytest.raises(journal.JournalError):
        journal.encode(state, lc)


def test_unowned_recovery_roundtrip(tmp_path):
    state = lc.State(phase="RECOVERY")
    path = tmp_path / "offset.json"
    journal.save(path, state, lc)
    assert journal.load(path, lc) == state


@pytest.mark.parametrize("raw,expected", [
    ({}, {"tool0": 0.0, "bed": 0.0}),
    (
        {"tool0": -10},
        {"tool0": -10, "bed": 0.0},
    ),
    (
        {"chamber": 5},
        {"chamber": 5, "tool0": 0.0, "bed": 0.0},
    ),
])
def test_sparse_offsets(raw, expected):
    original = dict(raw)
    assert journal.normalize_native_offsets(
        raw, lc
    ) == expected
    assert raw == original


@pytest.mark.parametrize("raw", [
    None,
    [],
    {"tool0": None},
    {"tool0": True},
    {"bed": float("inf")},
    {1: 0},
])
def test_invalid_native_offsets(raw):
    with pytest.raises(journal.JournalError):
        journal.normalize_native_offsets(raw, lc)


def restore(path, offsets=None, idle=True, enabled=False):
    return journal.restore(
        path,
        lc,
        native_offsets=offsets,
        printer_idle=idle,
        spoolmanager_offsets_enabled=enabled,
    )


def test_clean_startup(tmp_path):
    result = restore(
        tmp_path / "offset.json", {}
    )
    assert result.status == "READY_OFFLINE"
    assert result.state.phase == "IDLE"
    assert result.action == "NONE"
    assert result.print_authorized is False


@pytest.mark.parametrize("phase", [
    "APPLY_PENDING",
    "ARMED",
    "START_PENDING",
    "ACTIVE",
    "PAUSED",
    "RESET_PENDING",
    "RECOVERY",
])
def test_restart_requires_recovery(tmp_path, phase):
    path = tmp_path / "offset.json"
    state = lc.State(phase, JOB, -10)
    journal.save(path, state, lc)

    result = restore(path, {"tool0": -10})

    assert result.state.phase == "RECOVERY"
    assert result.state.job == JOB
    assert result.state.tool_offset == -10
    assert result.action == "NONE"
    assert result.print_authorized is False
    assert journal.load(path, lc) == state


@pytest.mark.parametrize("offsets,idle,enabled", [
    (None, True, False),
    ({}, False, False),
    ({}, True, True),
    ({}, True, None),
    ({"tool0": -10}, True, False),
    ({"bed": 5}, True, False),
    ({"chamber": 5}, True, False),
])
def test_uncertain_baseline(
    tmp_path, offsets, idle, enabled
):
    result = restore(
        tmp_path / "offset.json",
        offsets, idle, enabled,
    )
    assert result.state.phase == "RECOVERY"
    assert result.action == "NONE"
    assert result.print_authorized is False


def test_corrupt_startup_preserves_evidence(tmp_path):
    path = tmp_path / "offset.json"
    path.write_bytes(b"broken")

    result = restore(path, {})

    assert result.state.phase == "RECOVERY"
    assert result.reason == "PERSISTENT_JOURNAL_INVALID"
    assert result.action == "NONE"
    assert path.read_bytes() == b"broken"


def test_failed_replace_preserves_previous(
    tmp_path, monkeypatch
):
    path = tmp_path / "offset.json"
    state = lc.State("ACTIVE", JOB, -10)
    journal.save(path, state, lc)

    def fail(*args):
        raise OSError("simulated failure")

    monkeypatch.setattr(journal.os, "replace", fail)

    with pytest.raises(journal.JournalError):
        journal.save(path, lc.State(), lc)

    assert journal.load(path, lc) == state
    assert list(tmp_path.iterdir()) == [path]


def test_invalid_directory(tmp_path):
    with pytest.raises(journal.JournalError):
        journal.load(
            tmp_path / "missing" / "offset.json", lc
        )


def test_no_automatic_journal_creation(tmp_path):
    path = tmp_path / "offset.json"
    restore(path, {})
    assert not path.exists()


def test_no_automatic_offset_reset(tmp_path):
    path = tmp_path / "offset.json"
    journal.save(
        path, lc.State("ACTIVE", JOB, -10), lc
    )
    offsets = {"tool0": -10}
    result = restore(path, offsets)

    assert result.action == "NONE"
    assert offsets == {"tool0": -10}
