"""Offline state machine for job-scoped temperature offsets.

This module never calls a printer or authorizes physical printing.
Its actions are proposals for a future verified runtime adapter.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
import math
import re


VERSION = 1

TERMINAL_EVENTS = frozenset({
    "DONE",
    "FAILED",
    "CANCELLED",
    "START_REJECTED",
    "START_EXCEPTION",
})

RECOVERY_EVENTS = frozenset({
    "DISCONNECTED",
    "CONNECTION_LOST",
    "SERVER_SHUTDOWN",
    "SERVER_RESTART",
    "OFFSET_CONFLICT",
})


@dataclass(frozen=True)
class JobIdentity:
    job_id: str
    sha256: str
    spool_id: int


@dataclass(frozen=True)
class State:
    phase: str = "IDLE"
    job: JobIdentity | None = None
    tool_offset: float = 0.0


@dataclass(frozen=True)
class Transition:
    state: State
    status: str
    reason: str
    action: str = "NONE"
    offsets: tuple = ()
    print_authorized: bool = False


def number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def valid_job(job):
    return (
        isinstance(job, JobIdentity)
        and isinstance(job.job_id, str)
        and bool(job.job_id.strip())
        and isinstance(job.sha256, str)
        and re.fullmatch(r"[0-9a-f]{64}", job.sha256)
        is not None
        and type(job.spool_id) is int
        and job.spool_id > 0
    )


def observed_offsets(values):
    if not isinstance(values, Mapping):
        return None

    if "tool0" not in values or "bed" not in values:
        return None

    if any(not number(value) for value in values.values()):
        return None

    return dict(values)


def offsets_match(values, expected_tool):
    values = observed_offsets(values)

    if values is None:
        return False

    return (
        values["tool0"] == expected_tool
        and values["bed"] == 0
        and all(
            value == 0
            for key, value in values.items()
            if key not in ("tool0", "bed")
        )
    )


def outcome(state, status, reason, action="NONE", offsets=()):
    return Transition(
        state=state,
        status=status,
        reason=reason,
        action=action,
        offsets=offsets,
        print_authorized=False,
    )


def recovery(state, reason):
    return outcome(
        replace(state, phase="RECOVERY"),
        "REVIEW",
        reason,
    )


def prepare(
    state,
    job,
    plan,
    *,
    current_offsets,
    printer_idle,
    spoolmanager_offsets_enabled,
):
    if state.phase != "IDLE":
        return outcome(state, "BLOCK", "OFFSET_OWNER_EXISTS")

    if not valid_job(job):
        return outcome(state, "REVIEW", "INVALID_JOB_IDENTITY")

    if printer_idle is not True:
        return outcome(state, "BLOCK", "PRINTER_NOT_IDLE")

    if spoolmanager_offsets_enabled is not False:
        return outcome(
            state, "REVIEW", "SPOOLMANAGER_OFFSET_CONFLICT"
        )

    if not offsets_match(current_offsets, 0):
        return outcome(
            state, "REVIEW", "BASELINE_OFFSETS_NOT_ZERO"
        )

    if getattr(plan, "status", None) != "READY_OFFLINE":
        return outcome(state, "BLOCK", "PREFLIGHT_NOT_READY")

    if getattr(plan, "print_authorized", None) is not False:
        return outcome(
            state, "REVIEW", "INVALID_PREFLIGHT_AUTHORIZATION"
        )

    if (
        getattr(plan, "sha256", None) != job.sha256
        or type(getattr(plan, "spool_id", None)) is not int
        or plan.spool_id != job.spool_id
    ):
        return outcome(
            state, "BLOCK", "PREFLIGHT_JOB_IDENTITY_MISMATCH"
        )

    tool = getattr(plan, "tool_offset", None)
    bed = getattr(plan, "bed_offset", None)

    if not number(tool) or not number(bed) or bed != 0:
        return outcome(state, "REVIEW", "INVALID_OFFSET_PLAN")

    pending = State(
        phase="APPLY_PENDING",
        job=job,
        tool_offset=float(tool),
    )

    return outcome(
        pending,
        "PENDING",
        "OFFSET_APPLICATION_REQUIRED",
        "APPLY",
        (("tool0", float(tool)),),
    )


def confirm_application(
    state,
    job,
    *,
    current_offsets,
    printer_idle,
    spoolmanager_offsets_enabled,
):
    if state.phase != "APPLY_PENDING" or state.job != job:
        return outcome(state, "BLOCK", "NO_MATCHING_PENDING_JOB")

    if (
        printer_idle is not True
        or spoolmanager_offsets_enabled is not False
        or not offsets_match(
            current_offsets, state.tool_offset
        )
    ):
        return recovery(state, "OFFSET_APPLICATION_UNVERIFIED")

    return outcome(
        replace(state, phase="ARMED"),
        "READY_OFFLINE",
        "OFFSET_APPLICATION_CONFIRMED",
    )


def check_start(
    state,
    job,
    *,
    current_offsets,
    printer_idle,
    spoolmanager_offsets_enabled,
):
    if state.phase != "ARMED" or state.job != job:
        return outcome(state, "BLOCK", "JOB_NOT_ARMED")

    if (
        printer_idle is not True
        or spoolmanager_offsets_enabled is not False
        or not offsets_match(
            current_offsets, state.tool_offset
        )
    ):
        return recovery(state, "START_CONDITIONS_CHANGED")

    return outcome(
        replace(state, phase="START_PENDING"),
        "READY_OFFLINE",
        "START_CONDITIONS_VERIFIED",
    )


def request_reset(
    state,
    *,
    current_offsets,
    printer_idle,
):
    if state.phase == "IDLE":
        return outcome(state, "NOOP", "NO_OWNED_OFFSET")

    if printer_idle is not True:
        return recovery(state, "RESET_REQUIRES_IDLE_PRINTER")

    if offsets_match(current_offsets, 0):
        return outcome(
            State(),
            "COMPLETE",
            "OFFSETS_ALREADY_ZERO",
        )

    if not offsets_match(
        current_offsets, state.tool_offset
    ):
        return recovery(state, "OFFSET_OWNERSHIP_UNCERTAIN")

    return outcome(
        replace(state, phase="RESET_PENDING"),
        "PENDING",
        "OWNED_OFFSET_RESET_REQUIRED",
        "RESET",
        (("tool0", 0.0),),
    )


def event(
    state,
    name,
    job=None,
    *,
    current_offsets=None,
    printer_idle=None,
):
    if state.phase == "IDLE":
        if name in RECOVERY_EVENTS:
            if not offsets_match(current_offsets, 0):
                return recovery(
                    state, "UNKNOWN_OFFSETS_AFTER_RECOVERY_EVENT"
                )

        return outcome(state, "NOOP", "NO_ACTIVE_JOB")

    if name in RECOVERY_EVENTS:
        return recovery(state, "RECOVERY_REQUIRED_" + name)

    if state.job != job:
        return outcome(state, "BLOCK", "EVENT_JOB_MISMATCH")

    if name == "STARTED":
        if state.phase != "START_PENDING":
            return recovery(state, "UNEXPECTED_START_EVENT")

        return outcome(
            replace(state, phase="ACTIVE"),
            "ACTIVE",
            "JOB_STARTED",
        )

    if name == "PAUSED":
        if state.phase != "ACTIVE":
            return outcome(state, "BLOCK", "INVALID_PAUSE_STATE")

        return outcome(
            replace(state, phase="PAUSED"),
            "ACTIVE",
            "OFFSET_RETAINED_DURING_PAUSE",
        )

    if name == "RESUMED":
        if state.phase != "PAUSED":
            return outcome(state, "BLOCK", "INVALID_RESUME_STATE")

        if not offsets_match(
            current_offsets, state.tool_offset
        ):
            return recovery(state, "RESUME_OFFSET_CONFLICT")

        return outcome(
            replace(state, phase="ACTIVE"),
            "ACTIVE",
            "OFFSET_RETAINED_AFTER_RESUME",
        )

    if name in TERMINAL_EVENTS:
        return request_reset(
            state,
            current_offsets=current_offsets,
            printer_idle=printer_idle,
        )

    return outcome(state, "REVIEW", "UNKNOWN_EVENT")


def confirm_reset(
    state,
    *,
    current_offsets,
    printer_idle,
):
    if state.phase != "RESET_PENDING":
        return outcome(state, "BLOCK", "NO_PENDING_RESET")

    if (
        printer_idle is not True
        or not offsets_match(current_offsets, 0)
    ):
        return recovery(state, "OFFSET_RESET_UNVERIFIED")

    return outcome(
        State(),
        "COMPLETE",
        "OFFSET_RESET_CONFIRMED",
    )


def check_tower_baseline(
    state,
    *,
    current_offsets,
    printer_idle,
    spoolmanager_offsets_enabled,
):
    if state.phase != "IDLE":
        return outcome(state, "BLOCK", "NORMAL_JOB_OFFSET_OWNED")

    if printer_idle is not True:
        return outcome(state, "BLOCK", "PRINTER_NOT_IDLE")

    if spoolmanager_offsets_enabled is not False:
        return outcome(state, "REVIEW", "EXTERNAL_OFFSETS_ENABLED")

    if not offsets_match(current_offsets, 0):
        return outcome(state, "REVIEW", "TOWER_BASELINE_NOT_ZERO")

    return outcome(
        state,
        "READY_OFFLINE",
        "TOWER_OFFSET_BASELINE_CLEAR",
    )
