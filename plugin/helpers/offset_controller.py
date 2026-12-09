"""Serialized offset controller for offline integration tests.

The supplied port must be a simulation. This module does
not register OctoPrint hooks or authorize physical printing.
"""

from threading import RLock


VERSION = 1


class Controller:
    def __init__(
        self,
        lifecycle,
        journal,
        path,
        port,
    ):
        if getattr(port, "simulation_only", None) is not True:
            raise ValueError("SIMULATION_PORT_REQUIRED")

        self.lifecycle = lifecycle
        self.journal = journal
        self.path = path
        self.port = port
        self.lock = RLock()

        self.state = lifecycle.State(phase="RECOVERY")
        self.initialized = False
        self.persistence_fault = False
        self.deferred_terminal_job = None

    def result(self, status, reason):
        return self.lifecycle.outcome(
            self.state,
            status,
            reason,
        )

    def recovery(self, reason):
        self.state = self.lifecycle.recovery(
            self.state, reason
        ).state

        if not self.persistence_fault:
            try:
                self.journal.save(
                    self.path,
                    self.state,
                    self.lifecycle,
                )
            except Exception:
                self.persistence_fault = True

        return self.result("REVIEW", reason)

    def persist(self, transition):
        try:
            self.journal.save(
                self.path,
                transition.state,
                self.lifecycle,
            )
        except Exception:
            self.persistence_fault = True
            self.state = self.lifecycle.recovery(
                transition.state,
                "JOURNAL_PERSISTENCE_FAILED",
            ).state
            return False

        self.state = transition.state
        return True

    def observations(self):
        raw = self.port.read_offsets()

        offsets = self.journal.normalize_native_offsets(
            raw,
            self.lifecycle,
        )

        return {
            "current_offsets": offsets,
            "printer_idle": self.port.is_idle(),
            "spoolmanager_offsets_enabled":
                self.port.external_offsets_enabled(),
        }

    def initialize(self):
        with self.lock:
            if self.initialized:
                return self.result(
                    "BLOCK", "ALREADY_INITIALIZED"
                )

            try:
                values = self.observations()
            except Exception:
                self.initialized = True
                return self.result(
                    "REVIEW", "STARTUP_OBSERVATION_FAILED"
                )

            restored = self.journal.restore(
                self.path,
                self.lifecycle,
                native_offsets=values["current_offsets"],
                printer_idle=values["printer_idle"],
                spoolmanager_offsets_enabled=values[
                    "spoolmanager_offsets_enabled"
                ],
            )

            self.state = restored.state
            self.initialized = True

            if restored.status != "READY_OFFLINE":
                return restored

            if not self.persist(restored):
                return self.result(
                    "REVIEW", "JOURNAL_PERSISTENCE_FAILED"
                )

            return restored

    def available(self):
        return (
            self.initialized
            and not self.persistence_fault
        )

    def prepare(self, job, plan):
        with self.lock:
            if not self.available():
                return self.result(
                    "BLOCK", "CONTROLLER_UNAVAILABLE"
                )

            try:
                values = self.observations()

                pending = self.lifecycle.prepare(
                    self.state,
                    job,
                    plan,
                    **values,
                )

                if pending.action != "APPLY":
                    return pending

                # Persist intent before touching offsets.
                if not self.persist(pending):
                    return self.result(
                        "REVIEW",
                        "JOURNAL_PERSISTENCE_FAILED",
                    )

                # Check the baseline again after persistence.
                values = self.observations()

                if (
                    values["printer_idle"] is not True
                    or values[
                        "spoolmanager_offsets_enabled"
                    ] is not False
                    or not self.lifecycle.offsets_match(
                        values["current_offsets"], 0
                    )
                ):
                    return self.recovery(
                        "BASELINE_CHANGED_BEFORE_APPLY"
                    )

                self.port.write_offsets(
                    dict(pending.offsets)
                )

                confirmed = (
                    self.lifecycle.confirm_application(
                        self.state,
                        job,
                        **self.observations(),
                    )
                )

                if not self.persist(confirmed):
                    return self.result(
                        "REVIEW",
                        "JOURNAL_PERSISTENCE_FAILED",
                    )

                return confirmed

            except Exception:
                return self.recovery(
                    "OFFSET_APPLICATION_EXCEPTION"
                )

    def check_start(self, job, fresh_plan):
        """Check a newly obtained preflight result.

        The caller must independently verify actual file
        and spool identity. No physical start is performed.
        """

        with self.lock:
            if not self.available():
                return self.result(
                    "BLOCK", "CONTROLLER_UNAVAILABLE"
                )

            if self.deferred_terminal_job is not None:
                return self.result(
                    "BLOCK", "TERMINAL_CLEANUP_PENDING"
                )

            if self.state.phase != "ARMED":
                return self.result(
                    "BLOCK", "JOB_NOT_ARMED"
                )

            if self.state.job != job:
                return self.result(
                    "BLOCK", "JOB_IDENTITY_CHANGED"
                )

            if (
                getattr(fresh_plan, "status", None)
                != "READY_OFFLINE"
                or getattr(
                    fresh_plan, "print_authorized", None
                ) is not False
                or getattr(fresh_plan, "sha256", None)
                != job.sha256
                or type(
                    getattr(fresh_plan, "spool_id", None)
                ) is not int
                or fresh_plan.spool_id != job.spool_id
                or not self.lifecycle.number(
                    getattr(fresh_plan, "tool_offset", None)
                )
                or fresh_plan.tool_offset
                != self.state.tool_offset
                or not self.lifecycle.number(
                    getattr(fresh_plan, "bed_offset", None)
                )
                or fresh_plan.bed_offset != 0
            ):
                return self.recovery(
                    "FRESH_PREFLIGHT_CHANGED"
                )

            try:
                transition = self.lifecycle.check_start(
                    self.state,
                    job,
                    **self.observations(),
                )

                if transition.state != self.state:
                    if not self.persist(transition):
                        return self.result(
                            "REVIEW",
                            "JOURNAL_PERSISTENCE_FAILED",
                        )

                return transition

            except Exception:
                return self.recovery(
                    "START_CHECK_EXCEPTION"
                )

    def reset_transition(self, transition):
        if not self.persist(transition):
            return self.result(
                "REVIEW", "JOURNAL_PERSISTENCE_FAILED"
            )

        if transition.action != "RESET":
            return transition

        try:
            values = self.observations()

            if (
                values["printer_idle"] is not True
                or values[
                    "spoolmanager_offsets_enabled"
                ] is not False
                or not self.lifecycle.offsets_match(
                    values["current_offsets"],
                    self.state.tool_offset,
                )
            ):
                return self.recovery(
                    "RESET_CONDITIONS_CHANGED"
                )

            self.port.write_offsets(
                dict(transition.offsets)
            )

            values = self.observations()

            if values[
                "spoolmanager_offsets_enabled"
            ] is not False:
                return self.recovery(
                    "EXTERNAL_OFFSETS_ENABLED_DURING_RESET"
                )

            confirmed = self.lifecycle.confirm_reset(
                self.state,
                current_offsets=values["current_offsets"],
                printer_idle=values["printer_idle"],
            )

            if not self.persist(confirmed):
                return self.result(
                    "REVIEW",
                    "JOURNAL_PERSISTENCE_FAILED",
                )

            return confirmed

        except Exception:
            return self.recovery(
                "OFFSET_RESET_EXCEPTION"
            )

    def event(self, name, job=None):
        with self.lock:
            if not self.available():
                return self.result(
                    "BLOCK", "CONTROLLER_UNAVAILABLE"
                )

            # Recovery is never automatically cleared by
            # a delayed or duplicate terminal event.
            if self.state.phase == "RECOVERY":
                return self.result(
                    "REVIEW", "EXPLICIT_RECOVERY_REQUIRED"
                )

            try:
                values = self.observations()

                if name in (
                    self.lifecycle.TERMINAL_EVENTS
                    | {"STARTED", "PAUSED", "RESUMED"}
                ):
                    if self.state.job != job:
                        return self.result(
                            "BLOCK", "EVENT_JOB_MISMATCH"
                        )

                    if values[
                        "spoolmanager_offsets_enabled"
                    ] is not False:
                        return self.recovery(
                            "EXTERNAL_OFFSET_CONFLICT"
                        )

                if name in {"STARTED", "PAUSED", "RESUMED"}:
                    if not self.lifecycle.offsets_match(
                        values["current_offsets"],
                        self.state.tool_offset,
                    ):
                        return self.recovery(
                            "ACTIVE_OFFSET_CONFLICT"
                        )

                if (
                    name in self.lifecycle.TERMINAL_EVENTS
                    and self.state.job == job
                    and job is not None
                    and values["printer_idle"] is not True
                ):
                    if not self.lifecycle.offsets_match(
                        values["current_offsets"],
                        self.state.tool_offset,
                    ):
                        return self.recovery(
                            "TERMINAL_OFFSET_CONFLICT"
                        )

                    self.deferred_terminal_job = job

                    return self.result(
                        "PENDING",
                        "WAITING_FOR_PRINTER_IDLE",
                    )

                transition = self.lifecycle.event(
                    self.state,
                    name,
                    job,
                    current_offsets=values["current_offsets"],
                    printer_idle=values["printer_idle"],
                )

                if (
                    transition.state == self.state
                    and transition.action == "NONE"
                ):
                    return transition

                result = self.reset_transition(transition)

                if result.state.phase == "IDLE":
                    self.deferred_terminal_job = None

                return result

            except Exception:
                return self.recovery(
                    "LIFECYCLE_EVENT_EXCEPTION"
                )

    def check_tower_baseline(self):
        with self.lock:
            if not self.available():
                return self.result(
                    "BLOCK", "CONTROLLER_UNAVAILABLE"
                )

            try:
                return self.lifecycle.check_tower_baseline(
                    self.state,
                    **self.observations(),
                )
            except Exception:
                return self.recovery(
                    "TOWER_BASELINE_UNAVAILABLE"
                )


    def process_deferred_terminal(self):
        """Called by the runtime when idle state is observed."""
        with self.lock:
            if not self.available():
                return self.result(
                    "BLOCK", "CONTROLLER_UNAVAILABLE"
                )

            job = self.deferred_terminal_job

            if job is None:
                return self.result(
                    "NOOP", "NO_DEFERRED_TERMINAL"
                )

            if (
                self.state.phase == "RECOVERY"
                or self.state.job != job
            ):
                return self.result(
                    "REVIEW", "DEFERRED_OWNERSHIP_UNCERTAIN"
                )

            try:
                values = self.observations()

                if values[
                    "spoolmanager_offsets_enabled"
                ] is not False:
                    return self.recovery(
                        "EXTERNAL_OFFSET_CONFLICT"
                    )

                if values["printer_idle"] is not True:
                    return self.result(
                        "PENDING",
                        "WAITING_FOR_PRINTER_IDLE",
                    )

                transition = self.lifecycle.request_reset(
                    self.state,
                    current_offsets=values["current_offsets"],
                    printer_idle=True,
                )

                result = self.reset_transition(transition)

                if result.state.phase == "IDLE":
                    self.deferred_terminal_job = None

                return result

            except Exception:
                return self.recovery(
                    "DEFERRED_RESET_EXCEPTION"
                )

    def check_resume(self, job):
        """Validate before resume, not after a resume event."""
        with self.lock:
            if not self.available():
                return self.result(
                    "BLOCK", "CONTROLLER_UNAVAILABLE"
                )

            if (
                self.state.phase != "PAUSED"
                or self.state.job != job
                or self.deferred_terminal_job is not None
            ):
                return self.result(
                    "BLOCK", "RESUME_JOB_NOT_VALID"
                )

            try:
                values = self.observations()

                if (
                    values["printer_idle"] is not False
                    or values[
                        "spoolmanager_offsets_enabled"
                    ] is not False
                    or not self.lifecycle.offsets_match(
                        values["current_offsets"],
                        self.state.tool_offset,
                    )
                ):
                    return self.recovery(
                        "RESUME_CONDITIONS_CHANGED"
                    )

                return self.result(
                    "READY_OFFLINE",
                    "RESUME_OFFSETS_VERIFIED",
                )

            except Exception:
                return self.recovery(
                    "RESUME_CHECK_EXCEPTION"
                )

    def owned_offset_baseline(self, job):
        """Return a virtual baseline for trusted revalidation.

        Never changes the native offsets. Only the exact
        currently owned tool0 correction may be excluded.
        """
        with self.lock:
            if (
                not self.available()
                or self.state.phase != "ARMED"
                or self.state.job != job
                or self.deferred_terminal_job is not None
            ):
                raise RuntimeError(
                    "OWNED_BASELINE_NOT_AVAILABLE"
                )

            values = self.observations()

            if (
                values["printer_idle"] is not True
                or values[
                    "spoolmanager_offsets_enabled"
                ] is not False
                or not self.lifecycle.offsets_match(
                    values["current_offsets"],
                    self.state.tool_offset,
                )
            ):
                raise RuntimeError(
                    "OWNED_BASELINE_CONFLICT"
                )

            result = dict(values["current_offsets"])
            result["tool0"] = 0.0
            return result
