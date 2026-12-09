"""Persistent offset ownership journal.

No printer access, database access or print authorization.
A single runtime owner must serialize journal operations.
"""

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
import hashlib
import hmac
import json
import math
import os
import stat
import tempfile


VERSION = 1
MAX_BYTES = 16384

PHASES = frozenset({
    "IDLE",
    "APPLY_PENDING",
    "ARMED",
    "START_PENDING",
    "ACTIVE",
    "PAUSED",
    "RESET_PENDING",
    "RECOVERY",
})


class JournalError(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise JournalError(reason)


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_JOURNAL_KEY")
        result[key] = value
    return result


def validate_state(state, lifecycle):
    require(
        isinstance(state, lifecycle.State),
        "INVALID_STATE_TYPE",
    )
    require(
        state.phase in PHASES,
        "INVALID_PHASE",
    )
    require(
        lifecycle.number(state.tool_offset),
        "INVALID_OFFSET",
    )

    if state.phase == "IDLE":
        require(
            state.job is None and state.tool_offset == 0,
            "INVALID_IDLE_STATE",
        )
    elif state.job is None:
        require(
            state.phase == "RECOVERY"
            and state.tool_offset == 0,
            "MISSING_JOB_IDENTITY",
        )
    else:
        require(
            lifecycle.valid_job(state.job),
            "INVALID_JOB_IDENTITY",
        )

    return state


def encode(state, lifecycle):
    validate_state(state, lifecycle)

    body = {
        "version": VERSION,
        "state": asdict(state),
    }

    result = canonical({
        "body": body,
        "sha256": hashlib.sha256(
            canonical(body)
        ).hexdigest(),
    })

    require(
        len(result) <= MAX_BYTES,
        "JOURNAL_TOO_LARGE",
    )

    return result


def decode(raw, lifecycle):
    require(
        isinstance(raw, bytes)
        and 0 < len(raw) <= MAX_BYTES,
        "INVALID_JOURNAL_SIZE",
    )

    try:
        envelope = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_object,
        )

        require(
            isinstance(envelope, dict)
            and set(envelope) == {"body", "sha256"},
            "INVALID_ENVELOPE",
        )

        body = envelope["body"]
        digest = envelope["sha256"]

        require(
            isinstance(digest, str)
            and hmac.compare_digest(
                digest,
                hashlib.sha256(
                    canonical(body)
                ).hexdigest(),
            ),
            "JOURNAL_CHECKSUM_MISMATCH",
        )

        require(
            isinstance(body, dict)
            and set(body) == {"version", "state"}
            and type(body["version"]) is int
            and body["version"] == VERSION,
            "UNSUPPORTED_JOURNAL_VERSION",
        )

        record = body["state"]

        require(
            isinstance(record, dict)
            and set(record) == {
                "phase", "job", "tool_offset"
            },
            "INVALID_STATE_RECORD",
        )

        job = record["job"]

        if job is not None:
            require(
                isinstance(job, dict)
                and set(job) == {
                    "job_id", "sha256", "spool_id"
                },
                "INVALID_JOB_RECORD",
            )
            job = lifecycle.JobIdentity(**job)

        state = lifecycle.State(
            phase=record["phase"],
            job=job,
            tool_offset=record["tool_offset"],
        )

        return validate_state(state, lifecycle)

    except JournalError:
        raise
    except Exception as exc:
        raise JournalError(
            "JOURNAL_DECODE_FAILED"
        ) from exc


def validate_path(path):
    path = Path(path)

    require(
        path.parent.is_dir()
        and not path.parent.is_symlink(),
        "INVALID_JOURNAL_DIRECTORY",
    )

    require(
        not path.is_symlink(),
        "JOURNAL_SYMLINK_REJECTED",
    )

    if path.exists():
        require(
            path.is_file(),
            "INVALID_JOURNAL_FILE",
        )

    return path


def load(path, lifecycle):
    """Missing journal is not proof of a clean baseline."""
    path = validate_path(path)

    if not path.exists():
        return None

    try:
        flags = os.O_RDONLY | getattr(
            os, "O_NOFOLLOW", 0
        )

        fd = os.open(path, flags)

        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())

            require(
                stat.S_ISREG(info.st_mode),
                "INVALID_JOURNAL_FILE",
            )

            require(
                0 < info.st_size <= MAX_BYTES,
                "INVALID_JOURNAL_SIZE",
            )

            raw = stream.read(MAX_BYTES + 1)

        return decode(raw, lifecycle)

    except JournalError:
        raise
    except OSError as exc:
        raise JournalError(
            "JOURNAL_READ_FAILED"
        ) from exc


def sync_directory(directory):
    if os.name == "nt":
        # Windows offline tests do not establish
        # Linux directory durability.
        return

    fd = os.open(
        directory,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, state, lifecycle):
    """Atomic replacement, with Linux directory fsync."""
    path = validate_path(path)
    payload = encode(state, lifecycle)
    temporary = None

    try:
        fd, name = tempfile.mkstemp(
            prefix=".offset-journal-",
            suffix=".tmp",
            dir=path.parent,
        )

        temporary = Path(name)

        with os.fdopen(fd, "wb") as stream:
            if os.name != "nt":
                os.fchmod(stream.fileno(), 0o600)

            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())

        validate_path(path)

        os.replace(temporary, path)
        temporary = None

        sync_directory(path.parent)

        require(
            load(path, lifecycle) == state,
            "JOURNAL_READBACK_MISMATCH",
        )

    except JournalError:
        raise
    except OSError as exc:
        raise JournalError(
            "JOURNAL_WRITE_FAILED"
        ) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def normalize_native_offsets(raw, lifecycle):
    """OctoPrint stores offsets in a sparse dictionary.

    Missing tool0/bed entries mean no configured offset.
    A missing or unreadable dictionary is not a zero baseline.
    """

    require(
        isinstance(raw, Mapping),
        "NATIVE_OFFSETS_UNAVAILABLE",
    )

    require(
        all(
            isinstance(key, str)
            and lifecycle.number(value)
            for key, value in raw.items()
        ),
        "INVALID_NATIVE_OFFSETS",
    )

    result = dict(raw)
    result.setdefault("tool0", 0.0)
    result.setdefault("bed", 0.0)

    return result


def restore(
    path,
    lifecycle,
    *,
    native_offsets,
    printer_idle,
    spoolmanager_offsets_enabled,
):
    """Restore ownership without changing native offsets.

    A previous non-idle state always requires recovery.
    No automatic reset or physical authorization is issued.
    """

    try:
        state = load(path, lifecycle)
    except JournalError:
        return lifecycle.outcome(
            lifecycle.State(phase="RECOVERY"),
            "REVIEW",
            "PERSISTENT_JOURNAL_INVALID",
        )

    try:
        offsets = normalize_native_offsets(
            native_offsets, lifecycle
        )
    except JournalError:
        offsets = None

    if state is None:
        state = lifecycle.State()

    if state.phase != "IDLE":
        return lifecycle.recovery(
            state,
            "PERSISTENT_OFFSET_OWNER_REQUIRES_RECOVERY",
        )

    if (
        printer_idle is not True
        or spoolmanager_offsets_enabled is not False
        or not lifecycle.offsets_match(offsets, 0)
    ):
        return lifecycle.recovery(
            state,
            "STARTUP_BASELINE_UNVERIFIED",
        )

    return lifecycle.outcome(
        state,
        "READY_OFFLINE",
        "PERSISTENT_BASELINE_CLEAR",
    )
