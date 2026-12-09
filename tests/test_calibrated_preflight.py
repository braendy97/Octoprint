import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "plugin/helpers"


def load(name):
    key = "cura01m_" + name
    spec = importlib.util.spec_from_file_location(
        key, HELPERS / (name + ".py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


core = load("material_core")
adapter = load("spoolmanager_adapter")
policy = load("print_material_policy")
calibration = load("calibration_contract")
preflight = load("material_preflight")
integration = load("calibrated_preflight")


def gcode(material="PLA", nozzle=215, bed=65):
    return (
        ";Generated with Cura_SteamEngine 5.14.0\n"
        ";Filament used: 1.0m\n"
        ";MV_PROFILE_VERSION=1\n"
        f";MV_MATERIAL_TYPE={material}\n"
        ";MV_FILAMENT_DIAMETER=1.75\n"
        f";MV_NOZZLE_TEMP={nozzle}\n"
        f";MV_BED_TEMP={bed}\n"
        f";MV_FIRST_LAYER_NOZZLE_TEMP={nozzle + 5}\n"
        f";MV_FIRST_LAYER_BED_TEMP={bed}\n"
        f"M104 S{nozzle + 5}\n"
        f"M109 S{nozzle + 5}\n"
        f"M140 S{bed}\n"
        f"M190 S{bed}\n"
        f"M104 S{nozzle}\n"
        "G1 X10 Y10 E1\n"
        "M104 S0\n"
        "M140 S0\n"
    ).encode()


def row(**changes):
    result = {
        "databaseId": 123,
        "code": "TEST-123",
        "displayName": "Test PLA",
        "vendor": "Test",
        "material": "PLA",
        "isActive": True,
        "isTemplate": False,
        "diameter": 1.75,
        "density": 1.24,
        "totalWeight": 1000,
        "usedWeight": 200,
        "remainingWeight": 800,
        "temperature": 205,
        "bedTemperature": 55,
        "offsetTemperature": 0,
        "offsetBedTemperature": 0,
        "offsetEnclosureTemperature": 0,
        "labels": [
            "Kalibriert",
            "Heat-Tower Ergebnis: 205 C",
            "Kalibriert am: 2026-12-09T20:00:00+00:00",
        ],
    }
    result.update(changes)
    return result


def execute(raw=None, model=None, **changes):
    if raw is None:
        raw = gcode()

    if model is None:
        model = row()

    options = {
        "raw": raw,
        "selection": adapter.Selection(
            "AVAILABLE",
            "TEST",
            adapter.snapshot(model),
        ),
        "spool_model": model,
        "registry": {
            "TEST-123": {
                "state": "registered",
                "databaseId": 123,
            }
        },
        "material_core": core,
        "adapter": adapter,
        "policy": policy,
        "calibration_contract": calibration,
        "material_preflight": preflight,
        "strict_inspection": {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "status": "INSPECTED",
            "issues": [],
            "print_authorized": False,
        },
        "spoolmanager_offsets_enabled": False,
        "current_offsets": {"tool0": 0, "bed": 0},
        "tool_limits": (190, 230),
        "bed_limits": (40, 80),
    }

    options.update(changes)
    return integration.prepare(**options)


def test_confirmed_calibration():
    result = execute()

    assert result.status == "READY_OFFLINE", result
    assert result.tool_offset == -10
    assert result.bed_offset == 0
    assert result.print_authorized is False


def test_bed_temperature_not_taken_from_spool():
    result = execute(model=row(bedTemperature=90))

    assert result.status == "READY_OFFLINE", result
    assert result.bed_offset == 0


def test_wrong_material():
    result = execute(raw=gcode("PETG", 245, 80))

    assert result.status == "BLOCK"
    assert result.print_authorized is False


def test_empty_label():
    result = execute(model=row(labels=["Leer"]))

    assert result.status == "BLOCK"


def test_missing_calibration():
    result = execute(model=row(labels=["Unkalibriert"]))

    assert result.status == "REVIEW"
    assert result.tool_offset is None


def test_calibration_temperature_changed():
    result = execute(model=row(temperature=210))

    assert result.status == "REVIEW"


def test_optional_density():
    result = execute(model=row(density=None))

    assert result.status == "REVIEW"
    assert result.print_authorized is False


def test_registry_missing():
    result = execute(registry={})

    assert result.reason == "ROLL_REGISTRY_ENTRY_MISSING"


def test_registry_mismatch():
    result = execute(
        registry={
            "TEST-123": {
                "state": "registered",
                "databaseId": 456,
            }
        }
    )

    assert result.reason == "ROLL_REGISTRY_IDENTITY_MISMATCH"


def test_snapshot_changed():
    result = execute(
        selection=adapter.Selection(
            "AVAILABLE",
            "TEST",
            adapter.snapshot(row(temperature=210)),
        )
    )

    assert result.reason == "SPOOL_SNAPSHOT_CHANGED"


def test_strict_inspection_missing():
    result = execute(strict_inspection=None)

    assert result.reason == "STRICT_INSPECTION_REQUIRED"


def test_strict_inspection_wrong_file():
    result = execute(strict_inspection={"sha256": "wrong"})

    assert result.reason == "STRICT_INSPECTION_DIGEST_MISMATCH"


def test_existing_offset():
    result = execute(
        current_offsets={"tool0": 10, "bed": 0}
    )

    assert result.status == "REVIEW"


def test_spoolmanager_offset_enabled():
    result = execute(spoolmanager_offsets_enabled=True)

    assert result.status == "REVIEW"


@pytest.mark.parametrize(
    "command",
    [
        b"M104S215",
        b"M104 S215 S220",
        b"N100 M104 S215",
        b"m104 s215",
        b"M104 S215*42",
    ],
)
def test_unverified_native_syntax(command):
    raw = gcode().replace(b"M104 S215", command)

    result = execute(raw=raw)

    assert result.reason == "NATIVE_OFFSET_SYNTAX_UNVERIFIED"
    assert result.print_authorized is False


def test_nonstandard_temperature_schedule():
    raw = gcode().replace(
        b"G1 X10",
        b"M104 S225\nG1 X10"
    )

    result = execute(raw=raw)

    assert result.status == "REVIEW"


def test_input_unchanged():
    model = row()
    original = repr(model)
    raw = gcode()
    original_hash = hashlib.sha256(raw).hexdigest()

    execute(raw=raw, model=model)

    assert repr(model) == original
    assert hashlib.sha256(raw).hexdigest() == original_hash


@pytest.mark.parametrize(
    "raw",
    [b"", None, "not bytes"],
)
def test_invalid_input(raw):
    result = integration.prepare(
        raw,
        None,
        None,
        {},
        core,
        adapter,
        policy,
        calibration,
        preflight,
    )

    assert result.status == "REVIEW"
    assert result.print_authorized is False


def test_inactive_spool():
    result = execute(model=row(isActive=False))

    assert result.status == "BLOCK"


def test_template_spool():
    result = execute(model=row(isTemplate=True))

    assert result.status == "BLOCK"


def test_insufficient_filament():
    result = execute(
        model=row(
            totalWeight=1000,
            usedWeight=999,
            remainingWeight=1,
        )
    )

    assert result.status == "BLOCK"


def test_missing_roll_code():
    result = execute(model=row(code=None))

    assert result.reason == "ROLL_CODE_MISSING"
