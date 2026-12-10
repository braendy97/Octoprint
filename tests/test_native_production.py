
import ast
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_native_pilot import (
    Base, Source, ControllerDouble,
    SessionDouble, JOB,
)

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "native_production_test",
    ROOT / "plugin/helpers/native_production.py",
)

production = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = production
spec.loader.exec_module(production)


@pytest.fixture
def case():
    source = Source()
    controllers = []

    def factory(printer, supplied_source):
        ctl = ControllerDouble()
        controllers.append(ctl)
        return ctl

    cls = production.make_production_printer(
        Base,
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


@pytest.mark.parametrize("terminal", ["DONE", "CANCELLED"])
def test_repeat_after_clean_terminal(case, terminal):
    p = case.printer
    p.set_job(JOB)
    p.start_print()

    first = p._mv_session

    if terminal == "DONE":
        p.on_printer_job_done()
    else:
        p.on_printer_job_cancelled()

    assert first.released

    second = SimpleNamespace(
        storage="local",
        path="another.gcode",
    )

    p.set_job(second, print_after_select=True)

    assert p.starts == 2
    assert len(case.controllers) == 2
    assert p._mv_session is not first


def test_three_consecutive_jobs(case):
    p = case.printer

    for number in range(3):
        p.set_job(
            SimpleNamespace(
                storage="local",
                path=f"test{number}.gcode",
            ),
            print_after_select=True,
        )
        p.on_printer_job_done()

    assert p.starts == 3
    assert len(case.controllers) == 3


def test_active_session_blocks_new_print(case):
    p = case.printer
    p.set_job(JOB)
    p.start_print()

    with pytest.raises(
        RuntimeError,
        match="PRODUCTION_SESSION_BUSY",
    ):
        p.start_print()

    assert p.starts == 1


def test_incomplete_cleanup_blocks_new_job(case):
    p = case.printer
    p.set_job(JOB)
    p.start_print()
    p._mv_session.released = True

    with pytest.raises(
        RuntimeError,
        match="PRODUCTION_SESSION_BUSY",
    ):
        p.set_job(JOB)

    assert p.starts == 1


def test_disconnect_still_blocks(case):
    p = case.printer
    p.set_job(JOB)
    p.start_print()

    p.on_printer_state_changed(
        SimpleNamespace(name="CLOSED")
    )

    with pytest.raises(
        RuntimeError,
        match="PRODUCTION_RECOVERY_REQUIRED",
    ):
        p.set_job(JOB)

    assert p.starts == 1


def test_external_offset_still_blocked(case):
    p = case.printer
    p.set_job(JOB)
    p.start_print()

    with pytest.raises(
        RuntimeError,
        match="PRODUCTION_OFFSET_OWNED",
    ):
        p.set_temperature_offset({"tool0": 20})

    assert p.offsets == []


def test_nonlocal_print_blocked(case):
    with pytest.raises(
        RuntimeError,
        match="PRODUCTION_LOCAL_GCODE_REQUIRED",
    ):
        case.printer.set_job(
            SimpleNamespace(
                storage="printer",
                path="test.gcode",
            )
        )

    assert case.printer.starts == 0


def test_identity_failure_no_dispatch(case):
    p = case.printer
    p.set_job(JOB)

    def rejected(job):
        raise ValueError("SPOOL_NOT_AVAILABLE")

    case.source.identity_of = rejected

    with pytest.raises(
        ValueError,
        match="SPOOL_NOT_AVAILABLE",
    ):
        p.start_print()

    assert p.starts == 0
    assert case.controllers == []


def test_factory_source_arguments():
    tree = ast.parse(
        (ROOT / "plugin/mv_native_production.py")
        .read_text(encoding="utf-8")
    )

    source = ast.parse(
        (ROOT / "plugin/helpers/verified_file_preflight.py")
        .read_text(encoding="utf-8")
    )

    cls = next(
        n for n in source.body
        if isinstance(n, ast.ClassDef)
        and n.name == "ReadOnlyJobSource"
    )

    init = next(
        n for n in cls.body
        if isinstance(n, ast.FunctionDef)
        and n.name == "__init__"
    )

    required = {
        a.arg for a, default in zip(
            init.args.kwonlyargs,
            init.args.kw_defaults,
        )
        if default is None
    }

    calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "ReadOnlyJobSource"
    ]

    assert len(calls) == 1

    supplied = [k.arg for k in calls[0].keywords]

    assert len(supplied) == len(set(supplied))
    assert required <= set(supplied)


def test_production_no_fixed_pilot_approval():
    source = (
        ROOT / "plugin/mv_native_production.py"
    ).read_text(encoding="utf-8")

    assert "APPROVED_PATH" not in source
    assert "APPROVED_SPOOL_ID" not in source
    assert "APPROVED_SHA256" not in source
    assert "F0001" not in source
    assert "attempt_path" not in source

    compile(source, "production_factory.py", "exec")
