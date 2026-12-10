"""Serialized offset controller with explicit native port mode.

Simulation remains the default. Native mode requires the
dedicated connection-bound adapter. This module does not
register OctoPrint hooks or authorize physical printing.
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
        *,
        native_mode=False,
    ):
        if native_mode is True:
            if type(port) is not NativeOffsetPort:
                raise ValueError("NATIVE_OFFSET_PORT_REQUIRED")

        elif native_mode is False:
            if getattr(port, "simulation_only", None) is not True:
                raise ValueError("SIMULATION_PORT_REQUIRED")

        else:
            raise ValueError("INVALID_CONTROLLER_MODE")

        self.native_mode = native_mode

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

def make_simulated_native_printer(
    base_type,
    controller,
    identity_of,
    read_selected,
    read_plan,
    runtime_capture=None,
    runtime_verify=None,
):
    """Simulation of OctoPrint 2.0.3 native printer entry points.

    No real printer, connection or production hook is supported.
    """

    if getattr(base_type, "simulation_only", None) is not True:
        raise ValueError("SIMULATED_NATIVE_PRINTER_REQUIRED")

    if getattr(
        controller.port, "simulation_only", None
    ) is not True:
        raise ValueError("SIMULATION_PORT_REQUIRED")

    if (runtime_capture is None) != (runtime_verify is None):
        raise ValueError("RUNTIME_CALLBACK_PAIR_REQUIRED")

    if runtime_capture is not None and not (
        callable(runtime_capture) and callable(runtime_verify)
    ):
        raise ValueError("INVALID_RUNTIME_CALLBACKS")

    class SimulatedNativePrinter(base_type):
        simulation_only = True
        _mv_runtime_binding = None

        def _mv_resume_identity(self):
            if runtime_verify is None:
                return self._mv_identity()

            binding = self._mv_runtime_binding

            if (
                binding is None
                or binding[0] != controller.state.job
            ):
                raise ValueError("RUNTIME_BINDING_UNAVAILABLE")

            original_job, token = binding

            if runtime_verify(
                read_selected(self), original_job, token
            ) is not True:
                raise ValueError("RUNTIME_IDENTITY_CHANGED")

            return original_job

        def _mv_block(self, reason):
            return controller.result("BLOCK", reason)

        def _mv_identity(self):
            job = identity_of(read_selected(self))

            if not controller.lifecycle.valid_job(job):
                raise ValueError("INVALID_SELECTED_JOB")

            return job

        def _mv_ready(self):
            return (
                self.is_ready() is True
                and self.is_operational() is True
                and self.is_printing() is False
                and self.is_paused() is False
            )

        def _mv_offsets_verified(self, idle):
            observed = controller.observations()

            return (
                observed["printer_idle"] is idle
                and observed[
                    "spoolmanager_offsets_enabled"
                ] is False
                and controller.lifecycle.offsets_match(
                    observed["current_offsets"],
                    controller.state.tool_offset,
                )
            )

        def set_job(
            self,
            job,
            print_after_select=False,
            pos=None,
            tags=None,
            user=None,
            *args,
            **kwargs,
        ):
            with controller.lock:

                if not controller.available():
                    return self._mv_block(
                        "CONTROLLER_UNAVAILABLE"
                    )

                if controller.state.phase != "IDLE":
                    return self._mv_block(
                        "JOB_SELECTION_NOT_IDLE"
                    )

                if not self._mv_ready():
                    return self._mv_block(
                        "NATIVE_PRINTER_NOT_READY"
                    )

                if pos is not None or args or kwargs:
                    return self._mv_block(
                        "SELECTION_ARGUMENTS_UNVERIFIED"
                    )

                expected = None

                if print_after_select:
                    try:
                        expected = identity_of(job)

                        if not controller.lifecycle.valid_job(
                            expected
                        ):
                            return self._mv_block(
                                "INVALID_REQUESTED_JOB"
                            )

                    except Exception:
                        return self._mv_block(
                            "REQUESTED_IDENTITY_UNAVAILABLE"
                        )

                try:
                    # Explicitly suppress native implicit start.
                    super().set_job(
                        job,
                        print_after_select=False,
                        pos=None,
                        tags=tags,
                        user=user,
                    )

                except Exception:
                    return self._mv_block(
                        "NATIVE_SELECTION_EXCEPTION"
                    )

                if not print_after_select:
                    return controller.result(
                        "NOOP", "SELECTION_ONLY"
                    )

                try:
                    actual = self._mv_identity()

                except Exception:
                    return self._mv_block(
                        "SELECTED_IDENTITY_UNAVAILABLE"
                    )

                if actual != expected:
                    return self._mv_block(
                        "SELECTED_JOB_MISMATCH"
                    )

                # Both native start paths use the same guard.
                return self.start_print(
                    tags=tags,
                    user=user,
                )

        def start_print(
            self,
            pos=None,
            user=None,
            tags=None,
            params=None,
            *args,
            **kwargs,
        ):
            with controller.lock:

                if not controller.available():
                    return self._mv_block(
                        "CONTROLLER_UNAVAILABLE"
                    )

                if pos is not None or params or args or kwargs:
                    return self._mv_block(
                        "START_ARGUMENTS_UNVERIFIED"
                    )

                if controller.state.phase not in {
                    "IDLE", "ARMED"
                }:
                    return self._mv_block(
                        "NATIVE_START_STATE_INVALID"
                    )

                if not self._mv_ready():
                    return self._mv_block(
                        "NATIVE_PRINTER_NOT_IDLE"
                    )

                try:
                    job = self._mv_identity()

                except Exception:
                    if controller.state.phase == "ARMED":
                        return controller.recovery(
                            "ARMED_IDENTITY_UNAVAILABLE"
                        )

                    return self._mv_block(
                        "SELECTED_IDENTITY_UNAVAILABLE"
                    )

                try:
                    if controller.state.phase == "IDLE":

                        self._mv_runtime_binding = None

                        initial_plan = read_plan(
                            self,
                            job,
                            controller.observations()[
                                "current_offsets"
                            ],
                        )

                        if self._mv_identity() != job:
                            return self._mv_block(
                                "IDENTITY_CHANGED_BEFORE_APPLY"
                            )

                        armed = controller.prepare(
                            job, initial_plan
                        )

                        if (
                            armed.status != "READY_OFFLINE"
                            or armed.state.phase != "ARMED"
                        ):
                            return armed

                    if controller.state.job != job:
                        return controller.recovery(
                            "ARMED_NATIVE_JOB_MISMATCH"
                        )

                    baseline = controller.owned_offset_baseline(
                        job
                    )

                    fresh_plan = read_plan(
                        self, job, baseline
                    )

                    if self._mv_identity() != job:
                        return controller.recovery(
                            "IDENTITY_CHANGED_BEFORE_START"
                        )

                    checked = controller.check_start(
                        job, fresh_plan
                    )

                    if (
                        checked.status != "READY_OFFLINE"
                        or checked.state.phase != "START_PENDING"
                    ):
                        return checked

                    if self._mv_identity() != job:
                        return controller.recovery(
                            "IDENTITY_CHANGED_AFTER_START_CHECK"
                        )

                    if not self._mv_ready():
                        return controller.recovery(
                            "NATIVE_STATE_CHANGED_BEFORE_START"
                        )

                    if not self._mv_offsets_verified(True):
                        return controller.recovery(
                            "OFFSETS_CHANGED_BEFORE_DISPATCH"
                        )

                    if runtime_capture is not None:

                        token = runtime_capture(
                            read_selected(self), job
                        )

                        if not token:
                            return controller.recovery(
                                "RUNTIME_TOKEN_UNAVAILABLE"
                            )

                        if (
                            self._mv_identity() != job
                            or runtime_verify(
                                read_selected(self), job, token
                            ) is not True
                        ):
                            return controller.recovery(
                                "RUNTIME_BINDING_CHANGED"
                            )

                        if (
                            not self._mv_ready()
                            or not self._mv_offsets_verified(True)
                        ):
                            return controller.recovery(
                                "STATE_CHANGED_DURING_RUNTIME_BINDING"
                            )

                        self._mv_runtime_binding = (job, token)

                    # Dispatch to simulated native base only.
                    super().start_print(
                        pos=None,
                        user=user,
                        tags=tags,
                        params=params,
                    )

                    # Native return is not proof of print start.
                    return controller.result(
                        "PENDING",
                        "SIMULATED_START_DISPATCHED",
                    )

                except Exception:
                    return controller.recovery(
                        "NATIVE_START_EXCEPTION"
                    )

        def resume_print(
            self,
            user=None,
            tags=None,
            params=None,
            *args,
            **kwargs,
        ):
            with controller.lock:

                if not controller.available():
                    return self._mv_block(
                        "CONTROLLER_UNAVAILABLE"
                    )

                if params or args or kwargs:
                    return self._mv_block(
                        "RESUME_ARGUMENTS_UNVERIFIED"
                    )

                if (
                    self.is_operational() is not True
                    or self.is_paused() is not True
                ):
                    return self._mv_block(
                        "NATIVE_PRINTER_NOT_PAUSED"
                    )

                try:
                    job = self._mv_resume_identity()

                    checked = controller.check_resume(job)

                    if checked.status != "READY_OFFLINE":
                        return checked

                    if self._mv_resume_identity() != job:
                        return controller.recovery(
                            "IDENTITY_CHANGED_BEFORE_RESUME"
                        )

                    if (
                        self.is_operational() is not True
                        or self.is_paused() is not True
                        or not self._mv_offsets_verified(False)
                    ):
                        return controller.recovery(
                            "RESUME_STATE_CHANGED_BEFORE_DISPATCH"
                        )

                    super().resume_print(
                        user=user,
                        tags=tags,
                        params=params,
                    )

                    return controller.result(
                        "PENDING",
                        "SIMULATED_RESUME_DISPATCHED",
                    )

                except Exception:
                    return controller.recovery(
                        "NATIVE_RESUME_EXCEPTION"
                    )

    return SimulatedNativePrinter

class NativeOffsetPort:
    """Connection-bound OctoPrint offset adapter.

    Explicit opt-in only. This class is not registered
    with the live OctoPrint runtime by this module.
    """

    simulation_only = False

    def __init__(self, printer, external_offsets_reader):

        if not callable(external_offsets_reader):
            raise ValueError("INVALID_EXTERNAL_OFFSET_READER")

        self.printer = printer
        self.external_reader = external_offsets_reader
        self.connection = getattr(printer, "_connection", None)
        self.invalidated = False

        self._connection()

    def _connection(self):

        if self.invalidated:
            raise RuntimeError("NATIVE_PORT_INVALIDATED")

        if (
            self.connection is None
            or getattr(self.printer, "_connection", None)
            is not self.connection
        ):
            self.invalidated = True
            raise RuntimeError("NATIVE_CONNECTION_CHANGED")

        capabilities = getattr(
            self.connection,
            "current_printer_capabilities",
            None,
        )

        if getattr(
            capabilities, "temperature_offsets", None
        ) is not True:
            raise RuntimeError("NATIVE_OFFSETS_UNSUPPORTED")

        return self.connection

    def external_offsets_enabled(self):

        self._connection()

        enabled = self.external_reader()

        self._connection()

        if type(enabled) is not bool:
            raise RuntimeError("EXTERNAL_OFFSET_STATE_UNKNOWN")

        return enabled

    def read_offsets(self):

        from collections.abc import Mapping

        connection = self._connection()

        raw = connection.temperature_offsets

        self._connection()

        if not isinstance(raw, Mapping):
            raise RuntimeError("NATIVE_OFFSETS_UNAVAILABLE")

        return dict(raw)

    def is_idle(self):

        connection = self._connection()

        operational = connection.is_operational()
        ready = connection.is_ready()
        printing = connection.is_printing()
        paused = connection.is_paused()

        self._connection()

        if any(
            type(value) is not bool
            for value in (operational, ready, printing, paused)
        ):
            raise RuntimeError("NATIVE_PRINTER_STATE_UNKNOWN")

        if not operational:
            raise RuntimeError("NATIVE_PRINTER_NOT_OPERATIONAL")

        return ready and not printing and not paused

    def write_offsets(self, values):

        import math

        if (
            not isinstance(values, dict)
            or set(values) != {"tool0"}
            or type(values["tool0"]) not in (int, float)
            or not math.isfinite(values["tool0"])
        ):
            raise ValueError("NATIVE_TOOL0_ONLY")

        if self.external_offsets_enabled() is not False:
            raise RuntimeError("NATIVE_EXTERNAL_OFFSET_CONFLICT")

        if self.is_idle() is not True:
            raise RuntimeError("NATIVE_OFFSET_WRITE_REQUIRES_IDLE")

        connection = self._connection()

        # Bind the actual mutation to this connection rather
        # than looking up a potentially replaced connection.
        connection.set_temperature_offset(
            offsets=dict(values),
            tags={"plugin:materialverwaltung"},
        )

        self._connection()

        observed = self.read_offsets()

        if observed.get("tool0", 0) != values["tool0"]:
            raise RuntimeError("NATIVE_OFFSET_WRITE_UNVERIFIED")

        # Keep OctoPrint's published offset state synchronized.
        self.printer._set_offsets(dict(observed))

        self._connection()
