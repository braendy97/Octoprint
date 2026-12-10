"""Explicit single-job native pilot.

Disabled until deliberately registered by the caller.
No module-level OctoPrint hook or automatic print start.
"""

from dataclasses import dataclass
from threading import RLock
import re


@dataclass(frozen=True)
class PilotApproval:
    path: str
    sha256: str
    spool_id: int

    def __post_init__(self):
        if (
            not isinstance(self.path, str)
            or not self.path.lower().endswith(".gcode")
            or "\\" in self.path
            or ":" in self.path
            or "\x00" in self.path
            or any(
                p in ("", ".", "..")
                for p in self.path.split("/")
            )
            or not isinstance(self.sha256, str)
            or not re.fullmatch(r"[a-f0-9]{64}", self.sha256)
            or type(self.spool_id) is not int
            or self.spool_id <= 0
        ):
            raise ValueError("INVALID_PILOT_APPROVAL")

    def matches(self, selected, identity):
        return (
            getattr(selected, "storage", None) == "local"
            and getattr(selected, "path", None) == self.path
            and getattr(identity, "sha256", None) == self.sha256
            and getattr(identity, "spool_id", None) == self.spool_id
        )


class ApprovedSource:
    """Bind all preflight and runtime checks to one approval."""

    def __init__(self, source, approval):
        self.source = source
        self.approval = approval
        self.material_core = source.material_core

    def identity_of(self, job):
        identity = self.source.identity_of(job)

        if not self.approval.matches(job, identity):
            raise ValueError("PILOT_JOB_NOT_APPROVED")

        return identity

    def file_path(self, job):
        self.identity_of(job)
        return self.source.file_path(job)

    def read_plan(self, job, expected, offsets):
        if self.identity_of(job) != expected:
            raise ValueError("PILOT_IDENTITY_CHANGED")

        return self.source.read_plan(job, expected, offsets)

    def capture_runtime(self, job, expected):
        if self.identity_of(job) != expected:
            raise ValueError("PILOT_IDENTITY_CHANGED")

        return self.source.capture_runtime(job, expected)

    def verify_runtime(self, job, expected, token):
        if not self.approval.matches(job, expected):
            return False

        return self.source.verify_runtime(job, expected, token)


def make_pilot_printer(
    base_type,
    approval,
    source_factory,
    controller_factory,
    session_type,
    reader_type,
):
    """Build a deliberately restricted printer subclass.

    The factory caller must verify the installed OctoPrint
    version and native implementation before registration.

    Only the explicitly approved local job may be started.
    No native dispatch is retried automatically.
    """

    if type(approval) is not PilotApproval:
        raise ValueError("PILOT_APPROVAL_REQUIRED")

    if not callable(source_factory):
        raise ValueError("SOURCE_FACTORY_REQUIRED")

    if not callable(controller_factory):
        raise ValueError("CONTROLLER_FACTORY_REQUIRED")

    class PilotPrinter(base_type):

        mv_pilot_mode = True

        def __init__(self, *args, **kwargs):
            self._mv_gate = RLock()
            self._mv_session = None
            self._mv_attempted = False
            self._mv_fault = None

            super().__init__(*args, **kwargs)

        def _mv_block(self, reason):
            self._logger.warning("MV_PILOT_BLOCK=%s", reason)
            raise RuntimeError(reason)

        def _mv_event(self, name):
            session = self._mv_session

            if session is None:
                return

            if not session.dispatched or session.released:
                return

            try:
                # The native callback must still belong to
                # this exact communication and reader object.
                session._bound_connection()

                if session.comm._currentFile is not session.reader:
                    raise RuntimeError("PILOT_EVENT_READER_MISMATCH")

                result = session.event(name, session.job)

                self._logger.info(
                    "MV_PILOT_EVENT=%s;STATUS=%s;PHASE=%s",
                    name, result.status, result.state.phase,
                )

                if result.state.phase == "RECOVERY":
                    self._mv_fault = result.reason

            except Exception:
                self._mv_fault = "PILOT_EVENT_UNCERTAIN"

                with session.controller.lock:
                    session.controller.recovery(self._mv_fault)

                self._logger.exception("MV_PILOT_EVENT_FAILED")

        def _mv_cleanup(self):
            session = self._mv_session

            if session is None or session.released:
                return

            try:
                if session.controller.deferred_terminal_job is None:
                    return

                result = session.poll_idle()

                if result.state.phase == "IDLE":
                    self._logger.info(
                        "MV_PILOT_COMPLETE;OFFSET_RESET=YES"
                    )

                elif result.state.phase == "RECOVERY":
                    self._mv_fault = result.reason

            except Exception:
                self._mv_fault = "PILOT_CLEANUP_UNCERTAIN"
                self._logger.exception("MV_PILOT_CLEANUP_FAILED")

        def set_job(
            self, job, print_after_select=False,
            pos=None, tags=None, user=None, *args, **kwargs
        ):
            with self._mv_gate:

                self._mv_cleanup()

                if self._mv_attempted or self._mv_fault:
                    return self._mv_block("PILOT_SESSION_ALREADY_USED")

                if pos is not None or args or kwargs:
                    return self._mv_block("PILOT_POSITION_UNSUPPORTED")

                if job is not None and (
                    getattr(job, "storage", None) != "local"
                    or getattr(job, "path", None) != approval.path
                ):
                    return self._mv_block("PILOT_FILE_NOT_APPROVED")

                # Suppress the implicit native print-after-select
                # callback, then route through our own start gate.
                super().set_job(
                    job,
                    print_after_select=False,
                    pos=None,
                    tags=tags,
                    user=user,
                )

                if print_after_select:
                    if job is None:
                        return self._mv_block("PILOT_JOB_MISSING")

                    return self.start_print(tags=tags, user=user)

        def start_print(
            self, pos=None, user=None, tags=None,
            params=None, *args, **kwargs
        ):
            with self._mv_gate:

                self._mv_cleanup()

                if self._mv_attempted or self._mv_fault:
                    return self._mv_block("PILOT_SESSION_ALREADY_USED")

                if pos is not None or params or args or kwargs:
                    return self._mv_block("PILOT_START_UNSUPPORTED")

                if not (
                    self.is_ready() is True
                    and self.is_operational() is True
                    and self.is_printing() is False
                    and self.is_paused() is False
                ):
                    return self._mv_block("PILOT_PRINTER_NOT_READY")

                selected = getattr(self, "_selected_job", None)

                source = ApprovedSource(
                    source_factory(self), approval
                )

                # No controller or offset changes until exact
                # file and spool approval has been checked.
                source.identity_of(selected)

                ctl = controller_factory(self, source)

                if (
                    ctl.initialize().status != "READY_OFFLINE"
                    or ctl.state.phase != "IDLE"
                ):
                    self._mv_fault = "PILOT_CONTROLLER_NOT_READY"
                    return self._mv_block(self._mv_fault)

                session = session_type(
                    self, ctl, source, reader_type
                )

                self._mv_session = session
                self._mv_attempted = True

                native_start = super().start_print

                result = session.start(
                    lambda: native_start(
                        pos=None, user=user, tags=tags,
                        params=params,
                    )
                )

                self._logger.info(
                    "MV_PILOT_START=%s;REASON=%s;PHASE=%s",
                    result.status, result.reason,
                    result.state.phase,
                )

                if result.status != "PENDING":
                    return self._mv_block(result.reason)

                return result

        def resume_print(
            self, user=None, tags=None,
            params=None, *args, **kwargs
        ):
            with self._mv_gate:

                if (
                    self._mv_session is None
                    or self._mv_fault
                    or params or args or kwargs
                ):
                    return self._mv_block("PILOT_RESUME_UNAVAILABLE")

                native_resume = super().resume_print

                result = self._mv_session.resume(
                    lambda: native_resume(
                        user=user, tags=tags, params=params
                    )
                )

                if result.status != "PENDING":
                    return self._mv_block(result.reason)

                return result

        def set_temperature_offset(
            self, offsets=None, tags=None, *args, **kwargs
        ):
            with self._mv_gate:
                session = self._mv_session

                if session is not None and not session.released:
                    return self._mv_block("PILOT_OFFSET_OWNED")

                return super().set_temperature_offset(
                    offsets=offsets, tags=tags, *args, **kwargs
                )

        def on_printer_job_started(
            self, suppress_script=False, user=None
        ):
            self._mv_event("STARTED")

            return super().on_printer_job_started(
                suppress_script=suppress_script, user=user
            )

        def on_printer_job_paused(
            self, suppress_script=False, user=None
        ):
            self._mv_event("PAUSED")

            return super().on_printer_job_paused(
                suppress_script=suppress_script, user=user
            )

        def on_printer_job_resumed(
            self, suppress_script=False, user=None
        ):
            self._mv_event("RESUMED")

            return super().on_printer_job_resumed(
                suppress_script=suppress_script, user=user
            )

        def on_printer_job_done(self, suppress_script=False):
            result = super().on_printer_job_done(
                suppress_script=suppress_script
            )

            self._mv_event("DONE")
            self._mv_cleanup()

            return result

        def on_printer_job_cancelled(
            self, suppress_script=False, user=None
        ):
            result = super().on_printer_job_cancelled(
                suppress_script=suppress_script, user=user
            )

            self._mv_event("CANCELLED")
            self._mv_cleanup()

            return result

        def on_printer_state_changed(
            self, state, state_str=None, error_str=None
        ):
            session = self._mv_session

            state_name = getattr(state, "name", str(state))

            if (
                session is not None
                and not session.released
                and state_name in {
                    "CLOSED", "ERROR", "CLOSED_WITH_ERROR"
                }
            ):
                self._mv_fault = "PILOT_CONNECTION_LOST"

                with session.controller.lock:
                    session.controller.recovery(self._mv_fault)

            result = super().on_printer_state_changed(
                state,
                state_str=state_str,
                error_str=error_str,
            )

            if not self._mv_fault:
                self._mv_cleanup()

            return result

    return PilotPrinter
