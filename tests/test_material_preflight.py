import importlib.util
import pathlib
import sys
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name):
    path = ROOT / "plugin" / "helpers" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = load("material_core")
adapter = load("spoolmanager_adapter")
policy = load("print_material_policy")
unified = load("material_preflight")


def gcode(material="PLA", diameter="1.75", extra=""):
    return f"""\
;FLAVOR:Marlin
;Filament used: 2.0m
;Generated with Cura_SteamEngine 5.14.0
;MV_PROFILE_VERSION=1
;MV_MATERIAL_TYPE={material}
;MV_FILAMENT_DIAMETER={diameter}
;MV_NOZZLE_TEMP=215
;MV_BED_TEMP=65
;MV_FIRST_LAYER_NOZZLE_TEMP=220
;MV_FIRST_LAYER_BED_TEMP=65
M140 S65
M104 S220
M190 S65
M109 S220
G28
G1 X10 Y10
M104 S215
G1 X20 Y20 E10
{extra}
M104 S0
M140 S0
""".encode("utf-8")


def selection(**changes):
    values = {
        "databaseId": 17,
        "displayName": "Test PLA",
        "material": "PLA",
        "isActive": True,
        "isTemplate": False,
        "diameter": 1.75,
        "density": 1.24,
        "totalWeight": 1000,
        "usedWeight": 200,
        "remainingWeight": 800,
        "temperature": 205,
        "bedTemperature": 60,
    }

    values.update(changes)

    model = SimpleNamespace(**values)

    plugin = SimpleNamespace(
        loadSelectedSpools=lambda: [model]
    )

    return adapter.selected_spool(plugin)


def run(raw=None, selected=None, **changes):
    args = {
        "calibration": {
            "confirmed": True,
            "spool_id": 17,
            "material": "PLA",
            "nozzle_temperature": 205,
            "bed_temperature": 60,
        },
        "spoolmanager_offsets_enabled": False,
        "current_offsets": {"tool0": 0, "bed": 0},
        "tool_limits": (190, 230),
        "bed_limits": (50, 70),
    }

    args.update(changes)

    return unified.preflight(
        gcode() if raw is None else raw,
        selection() if selected is None else selected,
        core,
        adapter,
        policy,
        **args,
    )


def test_valid_preflight():
    result = run()

    assert result.status == "READY_OFFLINE", result
    assert result.tool_offset == -10
    assert result.bed_offset == -5
    assert result.spool_id == 17
    assert result.material == "PLA"
    assert result.required_g > 0
    assert result.print_authorized is False


def test_material_mismatch():
    assert run(
        selected=selection(material="PETG")
    ).status == "BLOCK"


def test_pla_plus_not_plain_pla():
    assert run(
        selected=selection(material="PLA+")
    ).status == "BLOCK"


def test_diameter_mismatch():
    assert run(
        selected=selection(diameter=2.85)
    ).status == "BLOCK"


def test_empty_spool():
    assert run(
        selected=selection(remainingWeight=0)
    ).status == "BLOCK"


def test_inactive_spool():
    assert run(
        selected=selection(isActive=False)
    ).status == "BLOCK"


def test_insufficient_quantity():
    result = run(
        selected=selection(
            remainingWeight=1,
            usedWeight=999,
        )
    )

    assert result.status == "BLOCK"
    assert result.reason == "INSUFFICIENT_FILAMENT"


def test_optional_density():
    assert run(
        selected=selection(density=None)
    ).status == "REVIEW"


def test_unconfirmed_calibration():
    assert run(calibration=None).status == "REVIEW"


def test_wrong_calibration_spool():
    assert run(
        calibration={
            "confirmed": True,
            "spool_id": 18,
            "material": "PLA",
            "nozzle_temperature": 205,
            "bed_temperature": 60,
        }
    ).status == "REVIEW"


def test_wrong_calibration_material():
    assert run(
        calibration={
            "confirmed": True,
            "spool_id": 17,
            "material": "PETG",
            "nozzle_temperature": 205,
            "bed_temperature": 60,
        }
    ).status == "REVIEW"


def test_offset_conflict():
    assert run(
        current_offsets={"tool0": 5, "bed": 0}
    ).status == "REVIEW"


def test_spoolmanager_offset_enabled():
    assert run(
        spoolmanager_offsets_enabled=True
    ).status == "REVIEW"


def test_missing_temperature_limits():
    assert run(tool_limits=None).status == "REVIEW"


def test_nonstandard_schedule():
    assert run(
        raw=gcode(extra="M104 S225")
    ).status == "REVIEW"


def test_duplicate_marker():
    assert run(
        raw=gcode(extra=";MV_NOZZLE_TEMP=215")
    ).status == "REVIEW"


def test_missing_marker():
    raw = gcode().replace(
        b";MV_PROFILE_VERSION=1\n", b""
    )

    assert run(raw=raw).status == "REVIEW"


def test_unresolved_marker():
    raw = gcode().replace(
        b";MV_NOZZLE_TEMP=215",
        b";MV_NOZZLE_TEMP={material_print_temperature}",
    )

    assert run(raw=raw).status == "REVIEW"


def test_reference_mismatch():
    raw = gcode().replace(
        b";MV_NOZZLE_TEMP=215",
        b";MV_NOZZLE_TEMP=210",
    )

    assert run(raw=raw).status == "REVIEW"


def test_special_job():
    raw = gcode(extra=";Heat Tower")

    assert run(raw=raw).status == "REVIEW"


def test_no_physical_authorization():
    for result in (
        run(),
        run(calibration=None),
        run(selected=selection(material="PETG")),
    ):
        assert result.print_authorized is False


def test_input_unchanged():
    raw = gcode()
    original = bytes(raw)

    run(raw=raw)

    assert raw == original


@pytest.mark.parametrize("raw", [b"", "not bytes", None])
def test_invalid_input(raw):
    result = unified.preflight(
        raw, selection(), core, adapter, policy
    )

    assert result.status == "REVIEW"


def test_marker_values():
    markers, temperatures, issues = unified.read_markers(
        gcode()
    )

    assert not issues
    assert markers["MV_MATERIAL_TYPE"] == "PLA"
    assert temperatures["MV_NOZZLE_TEMP"] == 215
    assert temperatures["MV_FIRST_LAYER_NOZZLE_TEMP"] == 220
