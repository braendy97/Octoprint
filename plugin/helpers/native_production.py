"""Repeatable verified native print sessions."""

from threading import RLock


def make_production_printer(
    base_type,
    source_factory,
    controller_factory,
    session_type,
    reader_type,
):
    """Create a fresh verified session per print."""

    if not callable(source_factory):
        raise ValueError("SOURCE_FACTORY_REQUIRED")

    if not callable(controller_factory):
        raise ValueError("CONTROLLER_FACTORY_REQUIRED")

    class ProductionPrinter(base_type):

        mv_production_mode = True

        def __init__(self, *args, **kwargs):
            self._mv_gate = RLock()
            self._mv_session = None
            self._mv_fault = None

            super().__init__(*args, **kwargs)

        def _mv_block(self, reason):
            self._logger.warning("MV_PRODUCTION_BLOCK=%s", reason)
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
                    raise RuntimeError("PRODUCTION_EVENT_READER_MISMATCH")

                result = session.event(name, session.job)

                self._logger.info(
                    "MV_PRODUCTION_EVENT=%s;STATUS=%s;PHASE=%s",
                    name, result.status, result.state.phase,
                )

                if result.state.phase == "RECOVERY":
                    self._mv_fault = result.reason

            except Exception:
                self._mv_fault = "PRODUCTION_EVENT_UNCERTAIN"

                with session.controller.lock:
                    session.controller.recovery(self._mv_fault)

                self._logger.exception("MV_PRODUCTION_EVENT_FAILED")

        def _mv_cleanup(self):
            session = self._mv_session

            if session is None:
                return

            try:
                if session.controller.deferred_terminal_job is None:
                    return

                result = session.poll_idle()

                if result.state.phase == "IDLE":
                    self._logger.info(
                        "MV_PRODUCTION_COMPLETE;OFFSET_RESET=YES"
                    )

                elif result.state.phase == "RECOVERY":
                    self._mv_fault = result.reason

            except Exception:
                self._mv_fault = "PRODUCTION_CLEANUP_UNCERTAIN"
                self._logger.exception("MV_PRODUCTION_CLEANUP_FAILED")


        def _mv_guard_new_session(self):
            self._mv_cleanup()

            if self._mv_fault:
                return self._mv_block(
                    "PRODUCTION_RECOVERY_REQUIRED"
                )

            session = self._mv_session

            if session is None:
                return

            if (
                not session.released
                or session.controller.state.phase != "IDLE"
                or session.controller.deferred_terminal_job
                is not None
            ):
                return self._mv_block(
                    "PRODUCTION_SESSION_BUSY"
                )

            self._mv_session = None

        def set_job(
            self, job, print_after_select=False,
            pos=None, tags=None, user=None, *args, **kwargs
        ):
            with self._mv_gate:

                self._mv_guard_new_session()

                if pos is not None or args or kwargs:
                    return self._mv_block("PRODUCTION_POSITION_UNSUPPORTED")

                if job is not None and (
                    getattr(job, "storage", None) != "local"
                    or not isinstance(getattr(job, "path", None), str)
                    or not job.path.lower().endswith(".gcode")
                ):
                    return self._mv_block(
                        "PRODUCTION_LOCAL_GCODE_REQUIRED"
                    )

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
                        return self._mv_block("PRODUCTION_JOB_MISSING")

                    return self.start_print(tags=tags, user=user)

        def start_print(
            self, pos=None, user=None, tags=None,
            params=None, *args, **kwargs
        ):
            with self._mv_gate:

                self._mv_guard_new_session()

                if pos is not None or params or args or kwargs:
                    return self._mv_block("PRODUCTION_START_UNSUPPORTED")

                if not (
                    self.is_ready() is True
                    and self.is_operational() is True
                    and self.is_printing() is False
                    and self.is_paused() is False
                ):
                    return self._mv_block("PRODUCTION_PRINTER_NOT_READY")

                selected = getattr(self, "_selected_job", None)

                source = source_factory(self)

                # Resolve file and selected spool dynamically.
                # Dispatch performs subsequent identity checks.
                source.identity_of(selected)

                ctl = controller_factory(self, source)

                if (
                    ctl.initialize().status != "READY_OFFLINE"
                    or ctl.state.phase != "IDLE"
                ):
                    self._mv_fault = "PRODUCTION_CONTROLLER_NOT_READY"
                    return self._mv_block(self._mv_fault)

                session = session_type(
                    self, ctl, source, reader_type
                )

                self._mv_session = session

                native_start = super().start_print

                result = session.start(
                    lambda: native_start(
                        pos=None, user=user, tags=tags,
                        params=params,
                    )
                )

                self._logger.info(
                    "MV_PRODUCTION_START=%s;REASON=%s;PHASE=%s",
                    result.status, result.reason,
                    result.state.phase,
                )

                if result.status != "PENDING":
                    if (
                        not session.released
                        or session.controller.state.phase != "IDLE"
                    ):
                        self._mv_fault = result.reason
                    return self._mv_block(result.reason)

                return result

        def resume_print(
            self, user=None, tags=None,
            params=None, *args, **kwargs
        ):
            with self._mv_gate:

                if (
                    self._mv_session is None
                    or self._mv_session.released
                    or self._mv_fault
                    or params or args or kwargs
                ):
                    return self._mv_block("PRODUCTION_RESUME_UNAVAILABLE")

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

                if self._mv_fault or (
                    session is not None and (
                        not session.released
                        or session.controller.state.phase != "IDLE"
                    )
                ):
                    return self._mv_block("PRODUCTION_OFFSET_OWNED")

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
                self._mv_fault = "PRODUCTION_CONNECTION_LOST"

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

    return ProductionPrinter
