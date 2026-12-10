import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "plugin" / "helpers"


def load(name):
    key = "controller_test_" + name
    spec = importlib.util.spec_from_file_location(
        key, HELPERS / (name + ".py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


lc = load("offset_lifecycle")
journal = load("offset_journal")
controller = load("offset_controller")

JOB = lc.JobIdentity("job-1", "a" * 64, 42)
OTHER = lc.JobIdentity("job-2", "b" * 64, 43)


def plan(job=JOB, **changes):
    values = {
        "status": "READY_OFFLINE",
        "sha256": job.sha256,
        "spool_id": job.spool_id,
        "tool_offset": -10,
        "bed_offset": 0,
        "print_authorized": False,
    }
    values.update(changes)
    return SimpleNamespace(**values)


class Port:
    simulation_only = True

    def __init__(self):
        self.offsets = {}
        self.idle = True
        self.enabled = False
        self.writes = []
        self.before_write = None
        self.read_failure = False
        self.write_failure = False
        self.ignore_write = False

    def read_offsets(self):
        if self.read_failure:
            raise OSError("read failed")
        return dict(self.offsets)

    def is_idle(self):
        return self.idle

    def external_offsets_enabled(self):
        return self.enabled

    def write_offsets(self, values):
        if self.before_write:
            self.before_write(values)

        self.writes.append(dict(values))

        if self.write_failure:
            raise OSError("write failed")

        if not self.ignore_write:
            self.offsets.update(values)


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "offset.json"
    port = Port()
    ctl = controller.Controller(
        lc, journal, path, port
    )
    assert ctl.initialize().status == "READY_OFFLINE"
    return ctl, port, path


def arm(ctl):
    result = ctl.prepare(JOB, plan())
    assert result.state.phase == "ARMED"
    assert result.print_authorized is False


def start(ctl, port):
    arm(ctl)
    result = ctl.check_start(JOB, plan())
    assert result.state.phase == "START_PENDING"
    port.idle = False
    result = ctl.event("STARTED", JOB)
    assert result.state.phase == "ACTIVE"


def test_reject_real_port(tmp_path):
    port = Port()
    port.simulation_only = False
    with pytest.raises(ValueError):
        controller.Controller(
            lc, journal, tmp_path / "x", port
        )


def test_initialize_once(setup):
    ctl, port, path = setup
    assert ctl.initialize().status == "BLOCK"
    assert journal.load(path, lc) == lc.State()
    assert port.writes == []


def test_before_initialize(tmp_path):
    port = Port()
    ctl = controller.Controller(
        lc, journal, tmp_path / "x", port
    )
    assert ctl.prepare(JOB, plan()).status == "BLOCK"
    assert port.writes == []


def test_persist_before_apply(setup):
    ctl, port, path = setup

    def verify(values):
        state = journal.load(path, lc)
        assert state.phase == "APPLY_PENDING"
        assert state.job == JOB
        assert values == {"tool0": -10.0}

    port.before_write = verify
    arm(ctl)

    assert journal.load(path, lc).phase == "ARMED"
    assert port.offsets == {"tool0": -10.0}


def test_complete_lifecycle(setup):
    ctl, port, path = setup
    start(ctl, port)

    assert ctl.event("PAUSED", JOB).state.phase == "PAUSED"
    assert ctl.event("RESUMED", JOB).state.phase == "ACTIVE"

    port.idle = True
    result = ctl.event("DONE", JOB)

    assert result.state == lc.State()
    assert journal.load(path, lc) == lc.State()
    assert port.writes == [
        {"tool0": -10.0},
        {"tool0": 0.0},
    ]
    assert result.print_authorized is False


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
def test_terminal_reset(setup, name):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True

    def verify(values):
        assert journal.load(path, lc).phase == "RESET_PENDING"
        assert values == {"tool0": 0.0}

    port.before_write = verify

    result = ctl.event(name, JOB)
    assert result.state.phase == "IDLE"
    assert port.offsets["tool0"] == 0


def test_duplicate_terminal_event(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True
    ctl.event("DONE", JOB)
    ctl.event("DONE", JOB)
    assert len(port.writes) == 2


def test_terminal_before_idle(setup):
    ctl, port, path = setup
    start(ctl, port)

    result = ctl.event("DONE", JOB)
    assert result.status == "PENDING"
    assert result.state.phase == "ACTIVE"
    assert len(port.writes) == 1

    assert ctl.process_deferred_terminal().status == "PENDING"

    port.idle = True
    result = ctl.process_deferred_terminal()
    assert result.state.phase == "IDLE"
    assert len(port.writes) == 2
    assert port.offsets["tool0"] == 0
    assert journal.load(path, lc) == lc.State()


def test_foreign_offset(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True
    port.offsets["tool0"] = 20

    result = ctl.event("DONE", JOB)
    assert result.state.phase == "RECOVERY"
    assert port.offsets["tool0"] == 20
    assert len(port.writes) == 1


def test_external_offset_enabled(setup):
    ctl, port, path = setup
    port.enabled = True

    result = ctl.prepare(JOB, plan())
    assert result.status == "REVIEW"
    assert port.writes == []


def test_external_offset_enabled_during_print(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True
    port.enabled = True

    result = ctl.event("DONE", JOB)
    assert result.state.phase == "RECOVERY"
    assert len(port.writes) == 1


def test_apply_readback_failure(setup):
    ctl, port, path = setup
    port.ignore_write = True

    result = ctl.prepare(JOB, plan())
    assert result.state.phase == "RECOVERY"
    assert journal.load(path, lc).phase == "RECOVERY"


def test_apply_exception(setup):
    ctl, port, path = setup
    port.write_failure = True

    result = ctl.prepare(JOB, plan())
    assert result.state.phase == "RECOVERY"
    assert result.print_authorized is False


def test_reset_readback_failure(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True
    port.ignore_write = True

    result = ctl.event("DONE", JOB)
    assert result.state.phase == "RECOVERY"
    assert port.offsets["tool0"] == -10


def test_reset_exception(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True
    port.write_failure = True

    result = ctl.event("DONE", JOB)
    assert result.state.phase == "RECOVERY"


def test_wrong_job(setup):
    ctl, port, path = setup
    arm(ctl)

    result = ctl.check_start(OTHER, plan(OTHER))
    assert result.status == "BLOCK"
    assert ctl.state.phase == "ARMED"


@pytest.mark.parametrize("changes", [
    {"sha256": "b" * 64},
    {"spool_id": 43},
    {"spool_id": True},
    {"status": "BLOCK"},
    {"status": "REVIEW"},
    {"tool_offset": -5},
    {"bed_offset": 5},
    {"bed_offset": False},
    {"print_authorized": True},
])
def test_changed_preflight(setup, changes):
    ctl, port, path = setup
    arm(ctl)

    result = ctl.check_start(JOB, plan(**changes))

    assert result.state.phase == "RECOVERY"
    assert result.print_authorized is False
    assert len(port.writes) == 1


def test_offset_changed_before_start(setup):
    ctl, port, path = setup
    arm(ctl)
    port.offsets["tool0"] = 5

    result = ctl.check_start(JOB, plan())
    assert result.state.phase == "RECOVERY"


def test_wrong_terminal_job(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True

    result = ctl.event("DONE", OTHER)
    assert result.status == "BLOCK"
    assert ctl.state.phase == "ACTIVE"
    assert len(port.writes) == 1


def test_restart_requires_recovery(setup):
    ctl, port, path = setup
    arm(ctl)

    new = controller.Controller(
        lc, journal, path, port
    )

    result = new.initialize()
    assert result.state.phase == "RECOVERY"
    assert len(port.writes) == 1

    assert new.prepare(JOB, plan()).status == "BLOCK"


def test_corrupt_journal_preserved(setup):
    ctl, port, path = setup
    path.write_bytes(b"corrupt")

    new = controller.Controller(
        lc, journal, path, port
    )

    assert new.initialize().state.phase == "RECOVERY"
    assert path.read_bytes() == b"corrupt"
    assert port.writes == []


def test_persistence_failure_before_apply(
    setup, monkeypatch
):
    ctl, port, path = setup

    def fail(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(journal, "save", fail)

    result = ctl.prepare(JOB, plan())
    assert result.state.phase == "RECOVERY"
    assert ctl.persistence_fault is True
    assert port.writes == []
    assert ctl.prepare(JOB, plan()).status == "BLOCK"


def test_persistence_failure_after_apply(
    setup, monkeypatch
):
    ctl, port, path = setup
    original = journal.save

    def fail_after_apply(path, state, lifecycle):
        if state.phase == "ARMED":
            raise OSError("disk unavailable")
        return original(path, state, lifecycle)

    monkeypatch.setattr(
        journal, "save", fail_after_apply
    )

    result = ctl.prepare(JOB, plan())

    assert result.state.phase == "RECOVERY"
    assert ctl.persistence_fault is True
    assert journal.load(path, lc).phase == "APPLY_PENDING"
    assert port.offsets["tool0"] == -10
    assert result.print_authorized is False


def test_persistence_failure_before_reset(
    setup, monkeypatch
):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True

    def fail(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(journal, "save", fail)

    result = ctl.event("DONE", JOB)
    assert result.state.phase == "RECOVERY"
    assert len(port.writes) == 1
    assert port.offsets["tool0"] == -10


def test_concurrent_prepare(setup):
    ctl, port, path = setup

    def submit(job):
        return ctl.prepare(job, plan(job))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, [JOB, OTHER]))

    assert sorted(
        result.status for result in results
    ) == ["BLOCK", "READY_OFFLINE"]

    assert len(port.writes) == 1
    assert journal.load(path, lc).phase == "ARMED"


def test_baseline_changed_after_journal(
    setup, monkeypatch
):
    ctl, port, path = setup
    original = journal.save

    def changed(path, state, lifecycle):
        original(path, state, lifecycle)

        if state.phase == "APPLY_PENDING":
            port.offsets["tool0"] = 15

    monkeypatch.setattr(journal, "save", changed)

    result = ctl.prepare(JOB, plan())
    assert result.state.phase == "RECOVERY"
    assert port.writes == []
    assert port.offsets["tool0"] == 15


def test_tower_baseline(setup):
    ctl, port, path = setup

    result = ctl.check_tower_baseline()
    assert result.status == "READY_OFFLINE"
    assert result.print_authorized is False

    arm(ctl)

    result = ctl.check_tower_baseline()
    assert result.status == "BLOCK"
    assert len(port.writes) == 1


def test_read_failure(setup):
    ctl, port, path = setup
    port.read_failure = True

    result = ctl.prepare(JOB, plan())
    assert result.state.phase == "RECOVERY"
    assert port.writes == []


def test_disconnect(setup):
    ctl, port, path = setup
    start(ctl, port)

    result = ctl.event("DISCONNECTED", JOB)
    assert result.state.phase == "RECOVERY"
    assert len(port.writes) == 1


def test_resume_conflict(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("PAUSED", JOB)

    port.offsets["tool0"] = 0

    result = ctl.event("RESUMED", JOB)
    assert result.state.phase == "RECOVERY"
    assert len(port.writes) == 1


def test_zero_offset_job(setup):
    ctl, port, path = setup
    value = plan(tool_offset=0)

    assert ctl.prepare(
        JOB, value
    ).state.phase == "ARMED"

    assert ctl.check_start(
        JOB, value
    ).state.phase == "START_PENDING"

    port.idle = False
    ctl.event("STARTED", JOB)
    port.idle = True

    result = ctl.event("DONE", JOB)
    assert result.state.phase == "IDLE"
    assert port.writes == [{"tool0": 0.0}]


def test_no_bed_write(setup):
    ctl, port, path = setup
    start(ctl, port)
    port.idle = True
    ctl.event("DONE", JOB)

    assert all(
        set(write) == {"tool0"}
        for write in port.writes
    )


@pytest.mark.parametrize("event", [
    "DONE", "FAILED", "CANCELLED"
])
def test_deferred_terminal_events(setup, event):
    ctl, port, path = setup
    start(ctl, port)

    assert ctl.event(event, JOB).status == "PENDING"
    assert ctl.prepare(OTHER, plan(OTHER)).status == "BLOCK"
    assert ctl.check_tower_baseline().status == "BLOCK"

    port.idle = True
    assert ctl.process_deferred_terminal().state.phase == "IDLE"
    assert ctl.process_deferred_terminal().status == "NOOP"
    assert len(port.writes) == 2


def test_deferred_foreign_offset(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("DONE", JOB)

    port.offsets["tool0"] = 12
    port.idle = True

    result = ctl.process_deferred_terminal()
    assert result.state.phase == "RECOVERY"
    assert port.offsets["tool0"] == 12
    assert len(port.writes) == 1


def test_deferred_restart(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("DONE", JOB)

    port.idle = True

    new = controller.Controller(
        lc, journal, path, port
    )

    assert new.initialize().state.phase == "RECOVERY"
    assert len(port.writes) == 1


def test_resume_before_native_resume(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("PAUSED", JOB)

    result = ctl.check_resume(JOB)
    assert result.status == "READY_OFFLINE"
    assert result.state.phase == "PAUSED"
    assert result.print_authorized is False


def test_resume_foreign_job(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("PAUSED", JOB)

    assert ctl.check_resume(OTHER).status == "BLOCK"


def test_resume_external_conflict(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("PAUSED", JOB)
    port.enabled = True

    assert ctl.check_resume(JOB).state.phase == "RECOVERY"


def test_resume_changed_offset(setup):
    ctl, port, path = setup
    start(ctl, port)
    ctl.event("PAUSED", JOB)
    port.offsets["tool0"] = 0

    assert ctl.check_resume(JOB).state.phase == "RECOVERY"


def test_owned_baseline(setup):
    ctl, port, path = setup
    arm(ctl)

    baseline = ctl.owned_offset_baseline(JOB)

    assert baseline["tool0"] == 0
    assert baseline["bed"] == 0
    assert port.offsets["tool0"] == -10
    assert len(port.writes) == 1


def test_owned_baseline_wrong_job(setup):
    ctl, port, path = setup
    arm(ctl)

    with pytest.raises(RuntimeError):
        ctl.owned_offset_baseline(OTHER)


@pytest.mark.parametrize("offsets", [
    {"tool0": 15},
    {"tool0": -10, "bed": 5},
    {"tool0": -10, "tool1": 5},
])
def test_owned_baseline_conflict(setup, offsets):
    ctl, port, path = setup
    arm(ctl)
    port.offsets = offsets

    with pytest.raises(RuntimeError):
        ctl.owned_offset_baseline(JOB)


def test_owned_baseline_external_conflict(setup):
    ctl, port, path = setup
    arm(ctl)
    port.enabled = True

    with pytest.raises(RuntimeError):
        ctl.owned_offset_baseline(JOB)


def test_owned_baseline_before_arm(setup):
    ctl, port, path = setup

    with pytest.raises(RuntimeError):
        ctl.owned_offset_baseline(JOB)

class FakeNativePrinter:
    simulation_only = True

    def __init__(self):
        self.selected = None
        self.selection_calls = []
        self.start_calls = []
        self.resume_calls = []
        self.ready = True
        self.operational = True
        self.printing = False
        self.paused = False
        self.ignore_selection = False
        self.fail_start = False

    def is_ready(self):
        return self.ready

    def is_operational(self):
        return self.operational

    def is_printing(self):
        return self.printing

    def is_paused(self):
        return self.paused

    def set_job(
        self,
        job,
        print_after_select=False,
        **kwargs,
    ):
        self.selection_calls.append(
            (job, print_after_select)
        )

        if not self.ignore_selection:
            self.selected = job

        if print_after_select:
            raise AssertionError(
                "Implicit native start is forbidden"
            )

    def start_print(self, **kwargs):
        self.start_calls.append(kwargs)

        if self.fail_start:
            raise OSError("Simulated start failure")

    def resume_print(self, **kwargs):
        self.resume_calls.append(kwargs)


@pytest.fixture
def native_entry(setup):
    ctl, port, path = setup
    reads = []
    changes = {}

    def read_plan(native, job, baseline):
        reads.append((job, dict(baseline)))

        if changes.get("swap_on_read") == len(reads):
            native.selected = OTHER

        if changes.get("conflict_on_read") == len(reads):
            port.offsets["tool0"] = 9

        if changes.get("block_on_read") == len(reads):
            return plan(job, status="BLOCK")

        if changes.get("different_plan") == len(reads):
            return plan(job, tool_offset=-20)

        return plan(job)

    cls = controller.make_simulated_native_printer(
        FakeNativePrinter,
        ctl,
        lambda job: job,
        lambda native: native.selected,
        read_plan,
    )

    return cls(), ctl, port, reads, changes


def test_native_entry_rejects_real_base(setup):
    ctl, port, path = setup

    class RealBase:
        simulation_only = False

    with pytest.raises(
        ValueError,
        match="SIMULATED_NATIVE_PRINTER_REQUIRED",
    ):
        controller.make_simulated_native_printer(
            RealBase,
            ctl,
            lambda job: job,
            lambda native: None,
            lambda *args: None,
        )


def test_native_selection_only(native_entry):
    native, ctl, port, reads, changes = native_entry

    result = native.set_job(JOB)

    assert result.status == "NOOP"
    assert native.selection_calls == [(JOB, False)]
    assert native.start_calls == []
    assert port.writes == []
    assert reads == []


@pytest.mark.parametrize("immediate", [False, True])
def test_native_start_paths(native_entry, immediate):
    native, ctl, port, reads, changes = native_entry

    if immediate:
        result = native.set_job(
            JOB,
            print_after_select=True,
            user="test",
        )
    else:
        native.set_job(JOB)
        result = native.start_print(user="test")

    assert result.status == "PENDING"
    assert ctl.state.phase == "START_PENDING"
    assert result.print_authorized is False
    assert native.selection_calls == [(JOB, False)]
    assert len(native.start_calls) == 1
    assert len(reads) == 2
    assert reads[1][1]["tool0"] == 0
    assert port.offsets["tool0"] == -10


def test_native_selection_mismatch(native_entry):
    native, ctl, port, reads, changes = native_entry

    native.selected = OTHER
    native.ignore_selection = True

    result = native.set_job(
        JOB, print_after_select=True
    )

    assert result.status == "BLOCK"
    assert result.reason == "SELECTED_JOB_MISMATCH"
    assert native.start_calls == []
    assert port.writes == []


def test_native_missing_selection(native_entry):
    native, ctl, port, reads, changes = native_entry

    result = native.start_print()

    assert result.status == "BLOCK"
    assert native.start_calls == []
    assert port.writes == []


def test_native_blocked_initial_plan(native_entry):
    native, ctl, port, reads, changes = native_entry

    changes["block_on_read"] = 1

    native.set_job(JOB)
    result = native.start_print()

    assert result.status == "BLOCK"
    assert native.start_calls == []
    assert port.writes == []


def test_native_changed_identity_before_apply(native_entry):
    native, ctl, port, reads, changes = native_entry

    changes["swap_on_read"] = 1

    native.set_job(JOB)
    result = native.start_print()

    assert result.status == "BLOCK"
    assert native.start_calls == []
    assert port.writes == []


def test_native_changed_identity_after_apply(native_entry):
    native, ctl, port, reads, changes = native_entry

    changes["swap_on_read"] = 2

    native.set_job(JOB)
    result = native.start_print()

    assert result.status == "REVIEW"
    assert ctl.state.phase == "RECOVERY"
    assert native.start_calls == []


def test_native_changed_fresh_plan(native_entry):
    native, ctl, port, reads, changes = native_entry

    changes["different_plan"] = 2

    native.set_job(JOB)
    result = native.start_print()

    assert result.status == "REVIEW"
    assert ctl.state.phase == "RECOVERY"
    assert native.start_calls == []


def test_native_offset_conflict(native_entry):
    native, ctl, port, reads, changes = native_entry

    changes["conflict_on_read"] = 2

    native.set_job(JOB)
    result = native.start_print()

    assert result.status == "REVIEW"
    assert ctl.state.phase == "RECOVERY"
    assert native.start_calls == []


def test_native_duplicate_start(native_entry):
    native, ctl, port, reads, changes = native_entry

    native.set_job(JOB)

    assert native.start_print().status == "PENDING"
    assert native.start_print().status == "BLOCK"
    assert len(native.start_calls) == 1


def test_native_start_exception(native_entry):
    native, ctl, port, reads, changes = native_entry

    native.fail_start = True
    native.set_job(JOB)

    result = native.start_print()

    assert result.status == "REVIEW"
    assert ctl.state.phase == "RECOVERY"

    # Ambiguous start: never retry or blindly reset.
    assert len(native.start_calls) == 1
    assert port.offsets["tool0"] == -10

    assert native.start_print().status == "BLOCK"
    assert len(native.start_calls) == 1


def test_native_positioned_start_rejected(native_entry):
    native, ctl, port, reads, changes = native_entry

    native.set_job(JOB)
    result = native.start_print(pos=100)

    assert result.status == "BLOCK"
    assert native.start_calls == []
    assert port.writes == []


@pytest.mark.parametrize("conflict", [False, True])
def test_native_resume(native_entry, conflict):
    native, ctl, port, reads, changes = native_entry

    native.set_job(JOB)
    assert native.start_print().status == "PENDING"

    port.idle = False

    assert ctl.event(
        "STARTED", JOB
    ).state.phase == "ACTIVE"

    assert ctl.event(
        "PAUSED", JOB
    ).state.phase == "PAUSED"

    native.ready = False
    native.paused = True

    if conflict:
        port.offsets["tool0"] = -5

    result = native.resume_print()

    if conflict:
        assert result.status == "REVIEW"
        assert native.resume_calls == []
        assert ctl.state.phase == "RECOVERY"
    else:
        assert result.status == "PENDING"
        assert len(native.resume_calls) == 1
        assert port.offsets["tool0"] == -10


def test_native_tower_baseline_unchanged(native_entry):
    native, ctl, port, reads, changes = native_entry

    baseline = ctl.check_tower_baseline()

    assert baseline.status == "READY_OFFLINE"
    assert port.writes == []

    native.set_job(JOB)

    assert native.start_print().status == "PENDING"
    assert ctl.check_tower_baseline().status == "BLOCK"

class NativeTestConnection:

    def __init__(self):
        self.current_printer_capabilities = SimpleNamespace(
            temperature_offsets=True
        )
        self.offsets = {}
        self.writes = []
        self.ready = True
        self.printing = False
        self.paused = False
        self.operational = True
        self.ignore_write = False

    @property
    def temperature_offsets(self):
        return dict(self.offsets)

    def is_ready(self):
        return self.ready

    def is_operational(self):
        return self.operational

    def is_printing(self):
        return self.printing

    def is_paused(self):
        return self.paused

    def set_temperature_offset(self, offsets, tags=None):
        self.writes.append(dict(offsets))

        if not self.ignore_write:
            self.offsets.update(offsets)


class NativeTestPrinter:

    def __init__(self):
        self._connection = NativeTestConnection()
        self.published = None

    def _set_offsets(self, offsets):
        self.published = dict(offsets)


@pytest.fixture
def native_port_case(tmp_path):
    printer = NativeTestPrinter()
    external = {"enabled": False}

    port = controller.NativeOffsetPort(
        printer, lambda: external["enabled"]
    )

    return SimpleNamespace(
        printer=printer,
        connection=printer._connection,
        port=port,
        external=external,
        path=tmp_path / "native.json",
    )


def test_native_port_full_lifecycle(native_port_case):
    c = native_port_case

    ctl = controller.Controller(
        lc, journal, c.path, c.port,
        native_mode=True,
    )

    assert ctl.initialize().status == "READY_OFFLINE"
    assert ctl.prepare(JOB, plan()).state.phase == "ARMED"
    assert c.connection.offsets == {"tool0": -10}
    assert c.printer.published == {"tool0": -10}

    assert ctl.check_start(
        JOB, plan()
    ).state.phase == "START_PENDING"

    c.connection.ready = False
    c.connection.printing = True

    assert ctl.event("STARTED", JOB).state.phase == "ACTIVE"

    c.connection.printing = False
    c.connection.paused = True

    assert ctl.event("PAUSED", JOB).state.phase == "PAUSED"
    assert ctl.check_resume(JOB).status == "READY_OFFLINE"

    c.connection.paused = False
    c.connection.printing = True

    assert ctl.event("RESUMED", JOB).state.phase == "ACTIVE"

    assert ctl.event("DONE", JOB).status == "PENDING"
    assert c.connection.offsets["tool0"] == -10

    c.connection.printing = False
    c.connection.ready = True

    assert ctl.process_deferred_terminal().state.phase == "IDLE"

    assert c.connection.offsets == {"tool0": 0}
    assert c.printer.published == {"tool0": 0}
    assert c.connection.writes == [
        {"tool0": -10},
        {"tool0": 0},
    ]

    assert journal.load(c.path, lc) == lc.State()


def test_native_port_explicit_mode_required(native_port_case):
    c = native_port_case

    with pytest.raises(
        ValueError, match="SIMULATION_PORT_REQUIRED"
    ):
        controller.Controller(lc, journal, c.path, c.port)


def test_native_port_wrong_type_rejected(tmp_path):
    with pytest.raises(
        ValueError, match="NATIVE_OFFSET_PORT_REQUIRED"
    ):
        controller.Controller(
            lc, journal, tmp_path / "test.json",
            Port(), native_mode=True,
        )


@pytest.mark.parametrize(
    "values",
    [
        {"bed": 10},
        {"tool0": -10, "bed": 0},
        {"tool0": float("nan")},
        {"tool0": True},
    ],
)
def test_native_port_only_tool0(native_port_case, values):
    c = native_port_case

    with pytest.raises(ValueError, match="NATIVE_TOOL0_ONLY"):
        c.port.write_offsets(values)

    assert c.connection.writes == []


def test_native_port_connection_change(native_port_case):
    c = native_port_case

    c.printer._connection = NativeTestConnection()

    with pytest.raises(
        RuntimeError, match="NATIVE_CONNECTION_CHANGED"
    ):
        c.port.write_offsets({"tool0": -10})

    assert c.connection.writes == []
    assert c.printer._connection.writes == []

    c.printer._connection = c.connection

    with pytest.raises(
        RuntimeError, match="NATIVE_PORT_INVALIDATED"
    ):
        c.port.read_offsets()


@pytest.mark.parametrize("enabled", [True, None])
def test_native_port_external_writer(native_port_case, enabled):
    c = native_port_case
    c.external["enabled"] = enabled

    with pytest.raises(RuntimeError):
        c.port.write_offsets({"tool0": -10})

    assert c.connection.writes == []


def test_native_port_busy_rejected(native_port_case):
    c = native_port_case
    c.connection.printing = True

    with pytest.raises(
        RuntimeError, match="NATIVE_OFFSET_WRITE_REQUIRES_IDLE"
    ):
        c.port.write_offsets({"tool0": -10})

    assert c.connection.writes == []


def test_native_port_unsupported(native_port_case):
    c = native_port_case

    c.connection.current_printer_capabilities.temperature_offsets = False

    with pytest.raises(
        RuntimeError, match="NATIVE_OFFSETS_UNSUPPORTED"
    ):
        c.port.read_offsets()

    assert c.connection.writes == []


def test_native_port_write_readback_required(native_port_case):
    c = native_port_case
    c.connection.ignore_write = True

    with pytest.raises(
        RuntimeError, match="NATIVE_OFFSET_WRITE_UNVERIFIED"
    ):
        c.port.write_offsets({"tool0": -10})

    assert c.printer.published is None
    assert c.connection.offsets == {}
