import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "native_pilot_test_module",
    ROOT / "plugin/helpers/native_pilot.py",
)

pilot = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pilot
spec.loader.exec_module(pilot)

SHA = "a" * 64
APPROVAL = pilot.PilotApproval("test.gcode", SHA, 123)

JOB = SimpleNamespace(storage="local", path="test.gcode")
IDENTITY = SimpleNamespace(sha256=SHA, spool_id=123)


@pytest.mark.parametrize(
    "path,sha,spool",
    [
        ("../test.gcode", SHA, 123),
        ("/test.gcode", SHA, 123),
        ("test.stl", SHA, 123),
        ("test.gcode", "wrong", 123),
        ("test.gcode", SHA, True),
        ("test.gcode", SHA, 0),
    ],
)
def test_invalid_approval(path, sha, spool):
    with pytest.raises(ValueError):
        pilot.PilotApproval(path, sha, spool)


def test_approval_exact_identity():
    assert APPROVAL.matches(JOB, IDENTITY)

    assert not APPROVAL.matches(
        SimpleNamespace(storage="printer", path="test.gcode"),
        IDENTITY,
    )

    assert not APPROVAL.matches(
        SimpleNamespace(storage="local", path="other.gcode"),
        IDENTITY,
    )

    assert not APPROVAL.matches(
        JOB, SimpleNamespace(sha256="b" * 64, spool_id=123)
    )

    assert not APPROVAL.matches(
        JOB, SimpleNamespace(sha256=SHA, spool_id=456)
    )


class Source:
    material_core = SimpleNamespace(MAX_BYTES=1024)

    def __init__(self):
        self.identity = IDENTITY

    def identity_of(self, job):
        return self.identity

    def verify_runtime(self, job, expected, token):
        return token == "valid"


class Base:
    def __init__(self):
        self._logger = logging.getLogger("pilot-test")
        self._selected_job = None
        self.starts = 0
        self.resumes = 0
        self.offsets = []
        self.native_events = []

    def is_ready(self):
        return True

    def is_operational(self):
        return True

    def is_printing(self):
        return False

    def is_paused(self):
        return False

    def set_job(self, job, print_after_select=False, **kwargs):
        assert print_after_select is False
        self._selected_job = job

    def start_print(self, **kwargs):
        self.starts += 1
        self.on_printer_job_started()

    def resume_print(self, **kwargs):
        self.resumes += 1
        self.on_printer_job_resumed()

    def set_temperature_offset(self, offsets=None, **kwargs):
        self.offsets.append(offsets)

    def on_printer_job_started(self, **kwargs):
        self.native_events.append("STARTED")

    def on_printer_job_paused(self, **kwargs):
        self.native_events.append("PAUSED")

    def on_printer_job_resumed(self, **kwargs):
        self.native_events.append("RESUMED")

    def on_printer_job_done(self, **kwargs):
        self.native_events.append("DONE")

    def on_printer_job_cancelled(self, **kwargs):
        self.native_events.append("CANCELLED")

    def on_printer_state_changed(self, state, **kwargs):
        self.native_events.append(state)


class ControllerDouble:
    def __init__(self):
        from threading import RLock

        self.lock = RLock()
        self.state = SimpleNamespace(phase="IDLE")
        self.deferred_terminal_job = None
        self.initialized = 0

    def initialize(self):
        self.initialized += 1
        return SimpleNamespace(status="READY_OFFLINE")

    def recovery(self, reason):
        self.state.phase = "RECOVERY"


class SessionDouble:
    def __init__(self, printer, controller, source, reader_type):
        self.printer = printer
        self.controller = controller
        self.source = source
        self.reader = object()
        self.comm = SimpleNamespace(_currentFile=self.reader)
        self.job = IDENTITY
        self.released = False
        self.dispatched = False
        self.events = []

    def _bound_connection(self):
        pass

    def start(self, dispatch):
        self.dispatched = True
        dispatch()

        return SimpleNamespace(
            status="PENDING",
            reason="DISPATCHED",
            state=self.controller.state,
        )

    def resume(self, dispatch):
        dispatch()
        return SimpleNamespace(status="PENDING")

    def event(self, name, job):
        self.events.append(name)

        phases = {
            "STARTED": "ACTIVE",
            "PAUSED": "PAUSED",
            "RESUMED": "ACTIVE",
            "DONE": "IDLE",
            "CANCELLED": "IDLE",
        }

        self.controller.state.phase = phases[name]

        if name in ("DONE", "CANCELLED"):
            self.released = True

        return SimpleNamespace(
            status="COMPLETE",
            reason=name,
            state=self.controller.state,
        )


@pytest.fixture
def case():
    source = Source()
    controllers = []

    def factory(printer, supplied_source):
        ctl = ControllerDouble()
        controllers.append(ctl)
        return ctl

    cls = pilot.make_pilot_printer(
        Base,
        APPROVAL,
        lambda printer: source,
        factory,
        SessionDouble,
        object,
    )

    return SimpleNamespace(
        printer=cls(),
        source=source,
        controllers=controllers,
    )


@pytest.mark.parametrize("immediate", [False, True])
def test_pilot_single_dispatch(case, immediate):
    p = case.printer

    if immediate:
        p.set_job(JOB, print_after_select=True)
    else:
        p.set_job(JOB)
        p.start_print()

    assert p.starts == 1
    assert len(case.controllers) == 1
    assert p._mv_session.events == ["STARTED"]

    with pytest.raises(
        RuntimeError, match="PILOT_SESSION_ALREADY_USED"
    ):
        p.start_print()

    assert p.starts == 1


def test_pilot_other_file_blocked(case):
    with pytest.raises(
        RuntimeError, match="PILOT_FILE_NOT_APPROVED"
    ):
        case.printer.set_job(
            SimpleNamespace(storage="local", path="other.gcode")
        )

    assert case.printer.starts == 0


def test_pilot_wrong_spool_no_controller(case):
    case.printer.set_job(JOB)

    case.source.identity = SimpleNamespace(
        sha256=SHA, spool_id=456
    )

    with pytest.raises(
        ValueError, match="PILOT_JOB_NOT_APPROVED"
    ):
        case.printer.start_print()

    assert case.controllers == []
    assert case.printer.starts == 0


def test_pilot_offset_writer_blocked(case):
    p = case.printer
    p.set_job(JOB)
    p.start_print()

    with pytest.raises(
        RuntimeError, match="PILOT_OFFSET_OWNED"
    ):
        p.set_temperature_offset({"tool0": 20})

    assert p.offsets == []


@pytest.mark.parametrize("terminal", ["DONE", "CANCELLED"])
def test_pilot_callback_mapping(case, terminal):
    p = case.printer

    p.set_job(JOB)
    p.start_print()
    p.on_printer_job_paused()
    p.resume_print()

    if terminal == "DONE":
        p.on_printer_job_done()
    else:
        p.on_printer_job_cancelled()

    assert p._mv_session.events == [
        "STARTED", "PAUSED", "RESUMED", terminal
    ]

    assert p.native_events == p._mv_session.events

    with pytest.raises(
        RuntimeError, match="PILOT_SESSION_ALREADY_USED"
    ):
        p.start_print()


def test_pilot_unrelated_reader_event(case):
    p = case.printer

    p.set_job(JOB)
    p.start_print()

    p._mv_session.comm._currentFile = object()

    p.on_printer_job_done()

    assert p._mv_fault == "PILOT_EVENT_UNCERTAIN"
    assert case.controllers[0].state.phase == "RECOVERY"


def test_pilot_disconnect_requires_recovery(case):
    p = case.printer

    p.set_job(JOB)
    p.start_print()

    p.on_printer_state_changed(
        SimpleNamespace(name="CLOSED")
    )

    assert p._mv_fault == "PILOT_CONNECTION_LOST"
    assert case.controllers[0].state.phase == "RECOVERY"


def test_pilot_runtime_consumption_allowed(case):
    source = pilot.ApprovedSource(case.source, APPROVAL)

    # Runtime verification is delegated to the established
    # stable runtime fingerprint instead of full inventory.
    assert source.verify_runtime(JOB, IDENTITY, "valid")

    assert not source.verify_runtime(JOB, IDENTITY, "wrong")
