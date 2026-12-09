import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "plugin/helpers/offset_lifecycle.py"

spec = importlib.util.spec_from_file_location(
    "cura01o_lifecycle", PATH
)
life = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = life
spec.loader.exec_module(life)


JOB = life.JobIdentity("job-1", "a" * 64, 123)
OTHER = life.JobIdentity("job-2", "b" * 64, 456)

ZERO = {"tool0": 0, "bed": 0}
APPLIED = {"tool0": -10, "bed": 0}


def plan(**changes):
    values = {
        "status": "READY_OFFLINE",
        "sha256": JOB.sha256,
        "spool_id": JOB.spool_id,
        "tool_offset": -10,
        "bed_offset": 0,
        "print_authorized": False,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def prepare(state=None, job=JOB, value=None, **changes):
    options = {
        "current_offsets": ZERO,
        "printer_idle": True,
        "spoolmanager_offsets_enabled": False,
    }
    options.update(changes)

    return life.prepare(
        life.State() if state is None else state,
        job,
        plan() if value is None else value,
        **options,
    )


def pending():
    return prepare().state


def armed():
    result = life.confirm_application(
        pending(),
        JOB,
        current_offsets=APPLIED,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.state.phase == "ARMED"
    return result.state


def starting():
    result = life.check_start(
        armed(),
        JOB,
        current_offsets=APPLIED,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.state.phase == "START_PENDING"
    return result.state


def active():
    result = life.event(starting(), "STARTED", JOB)
    assert result.state.phase == "ACTIVE"
    return result.state


def test_prepare():
    result = prepare()
    assert result.state.phase == "APPLY_PENDING"
    assert result.action == "APPLY"
    assert result.offsets == (("tool0", -10.0),)
    assert result.print_authorized is False


def test_second_job_blocked():
    assert prepare(
        state=active(), job=OTHER
    ).status == "BLOCK"


@pytest.mark.parametrize(
    "status", ["BLOCK", "REVIEW", "UNKNOWN", "ALLOW"]
)
def test_unready_plan(status):
    assert prepare(
        value=plan(status=status)
    ).status == "BLOCK"


@pytest.mark.parametrize(
    "changes",
    [
        {"sha256": "b" * 64},
        {"spool_id": 456},
        {"spool_id": True},
        {"print_authorized": True},
        {"bed_offset": 5},
        {"tool_offset": None},
        {"tool_offset": float("nan")},
        {"tool_offset": float("inf")},
        {"tool_offset": True},
    ],
)
def test_invalid_plan(changes):
    result = prepare(value=plan(**changes))
    assert result.action == "NONE"
    assert result.status in ("BLOCK", "REVIEW")


@pytest.mark.parametrize(
    "values",
    [
        None,
        {},
        {"tool0": 0},
        {"tool0": 5, "bed": 0},
        {"tool0": 0, "bed": 5},
        {"tool0": 0, "bed": 0, "tool1": 5},
        {"tool0": False, "bed": 0},
    ],
)
def test_invalid_baseline(values):
    result = prepare(current_offsets=values)
    assert result.action == "NONE"
    assert result.status == "REVIEW"


@pytest.mark.parametrize("idle", [False, None, 1])
def test_printer_not_idle(idle):
    assert prepare(printer_idle=idle).status == "BLOCK"


@pytest.mark.parametrize("enabled", [True, None, 0])
def test_external_offset_conflict(enabled):
    assert prepare(
        spoolmanager_offsets_enabled=enabled
    ).status == "REVIEW"


def test_application_confirmation():
    assert armed().phase == "ARMED"


def test_application_not_confirmed():
    result = life.confirm_application(
        pending(),
        JOB,
        current_offsets=ZERO,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.state.phase == "RECOVERY"


def test_start_wrong_job():
    result = life.check_start(
        armed(),
        OTHER,
        current_offsets=APPLIED,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.status == "BLOCK"


def test_start_offset_changed():
    result = life.check_start(
        armed(),
        JOB,
        current_offsets=ZERO,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.state.phase == "RECOVERY"


def test_start_external_offset_enabled():
    result = life.check_start(
        armed(),
        JOB,
        current_offsets=APPLIED,
        printer_idle=True,
        spoolmanager_offsets_enabled=True,
    )
    assert result.state.phase == "RECOVERY"


def test_pause_and_resume():
    paused = life.event(active(), "PAUSED", JOB)
    assert paused.state.phase == "PAUSED"
    assert paused.action == "NONE"

    resumed = life.event(
        paused.state,
        "RESUMED",
        JOB,
        current_offsets=APPLIED,
    )
    assert resumed.state.phase == "ACTIVE"
    assert resumed.action == "NONE"


def test_resume_conflict():
    paused = life.event(active(), "PAUSED", JOB)

    result = life.event(
        paused.state,
        "RESUMED",
        JOB,
        current_offsets=ZERO,
    )
    assert result.state.phase == "RECOVERY"


@pytest.mark.parametrize(
    "name",
    [
        "DONE",
        "FAILED",
        "CANCELLED",
        "START_REJECTED",
        "START_EXCEPTION",
    ],
)
def test_terminal_reset(name):
    result = life.event(
        active(),
        name,
        JOB,
        current_offsets=APPLIED,
        printer_idle=True,
    )
    assert result.state.phase == "RESET_PENDING"
    assert result.action == "RESET"
    assert result.offsets == (("tool0", 0.0),)

    confirmed = life.confirm_reset(
        result.state,
        current_offsets=ZERO,
        printer_idle=True,
    )
    assert confirmed.state == life.State()


def test_start_exception_before_started():
    result = life.event(
        starting(),
        "START_EXCEPTION",
        JOB,
        current_offsets=APPLIED,
        printer_idle=True,
    )
    assert result.action == "RESET"


def test_reset_while_printing_rejected():
    result = life.request_reset(
        active(),
        current_offsets=APPLIED,
        printer_idle=False,
    )
    assert result.state.phase == "RECOVERY"
    assert result.action == "NONE"


def test_reset_foreign_offset_rejected():
    result = life.request_reset(
        active(),
        current_offsets={"tool0": 15, "bed": 0},
        printer_idle=True,
    )
    assert result.state.phase == "RECOVERY"
    assert result.action == "NONE"


def test_reset_already_zero():
    result = life.request_reset(
        active(),
        current_offsets=ZERO,
        printer_idle=True,
    )
    assert result.state == life.State()
    assert result.action == "NONE"


def test_reset_confirmation_failed():
    reset = life.request_reset(
        active(),
        current_offsets=APPLIED,
        printer_idle=True,
    )

    result = life.confirm_reset(
        reset.state,
        current_offsets=APPLIED,
        printer_idle=True,
    )
    assert result.state.phase == "RECOVERY"


@pytest.mark.parametrize(
    "name",
    [
        "DISCONNECTED",
        "CONNECTION_LOST",
        "SERVER_SHUTDOWN",
        "SERVER_RESTART",
        "OFFSET_CONFLICT",
    ],
)
def test_recovery_events(name):
    result = life.event(active(), name, JOB)
    assert result.state.phase == "RECOVERY"
    assert result.action == "NONE"


def test_recovery_after_restart_unknown_offset():
    result = life.event(
        life.State(),
        "SERVER_RESTART",
        current_offsets=APPLIED,
    )
    assert result.state.phase == "RECOVERY"


def test_unrelated_terminal_event():
    result = life.event(
        active(),
        "DONE",
        OTHER,
        current_offsets=APPLIED,
        printer_idle=True,
    )
    assert result.status == "BLOCK"
    assert result.action == "NONE"


def test_tower_clear_baseline():
    result = life.check_tower_baseline(
        life.State(),
        current_offsets=ZERO,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.status == "READY_OFFLINE"
    assert result.print_authorized is False


def test_tower_blocked_with_owned_offset():
    result = life.check_tower_baseline(
        active(),
        current_offsets=APPLIED,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.status == "BLOCK"


def test_tower_foreign_offset():
    result = life.check_tower_baseline(
        life.State(),
        current_offsets=APPLIED,
        printer_idle=True,
        spoolmanager_offsets_enabled=False,
    )
    assert result.status == "REVIEW"


def test_zero_offset_job():
    result = prepare(value=plan(tool_offset=0))
    assert result.state.tool_offset == 0
    assert result.print_authorized is False


def test_no_physical_authorization():
    results = [
        prepare(),
        life.event(starting(), "STARTED", JOB),
        life.event(active(), "PAUSED", JOB),
        life.request_reset(
            active(),
            current_offsets=APPLIED,
            printer_idle=True,
        ),
    ]

    assert all(
        result.print_authorized is False
        for result in results
    )
