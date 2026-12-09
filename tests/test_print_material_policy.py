import importlib.util
import pathlib
import sys

import pytest


path = (
    pathlib.Path(__file__).resolve().parents[1]
    / "plugin"
    / "helpers"
    / "print_material_policy.py"
)

spec = importlib.util.spec_from_file_location(
    "print_material_policy", path
)

policy = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = policy
spec.loader.exec_module(policy)


def evaluate(**overrides):
    args = {
        "sliced_material": "PLA",
        "spool_material": "PLA",
        "spool_selected": True,
        "sliced_diameter": 1.75,
        "spool_diameter": 1.75,
        "required_g": 30,
        "remaining_g": 200,
        "reserve_g": 0,
        "spool_empty": False,
    }
    args.update(overrides)
    return policy.evaluate_material(**args)


def temperature(**overrides):
    args = {
        "material_decision": evaluate(),
        "sliced_tool": 200,
        "sliced_bed": 60,
        "calibrated_tool": 210,
        "calibrated_bed": 55,
        "calibration_confirmed": True,
        "tool_targets": [205, 200, 0],
        "bed_targets": [65, 60, 0],
        "tool_limits": (190, 230),
        "bed_limits": (45, 70),
    }
    args.update(overrides)
    return policy.plan_temperature_offsets(**args)


@pytest.mark.parametrize(
    "sliced,spool,status",
    [
        ("PLA", "PLA", "ALLOW"),
        ("pla", " PLA ", "ALLOW"),
        ("PETG", "PET-G", "ALLOW"),
        ("PLA+", "PLA PLUS", "ALLOW"),
        ("PLA SILK", "SILK PLA", "ALLOW"),
        ("PLA", "PETG", "BLOCK"),
        ("PETG", "PLA", "BLOCK"),
        ("PLA", "PLA+", "BLOCK"),
        ("PLA", "PLA SILK", "BLOCK"),
        ("PLA", "PLA MATTE", "BLOCK"),
        ("PLA", "ABS", "BLOCK"),
        ("TPU", "PLA", "BLOCK"),
        (None, "PLA", "REVIEW"),
        ("UNKNOWN", "PLA", "REVIEW"),
        ("PLA", None, "REVIEW"),
        ("PLA", "PLA-CF", "REVIEW"),
    ],
)
def test_material(sliced, spool, status):
    assert evaluate(
        sliced_material=sliced,
        spool_material=spool,
    ).status == status


@pytest.mark.parametrize(
    "changes,reason",
    [
        (
            {"spool_selected": False},
            "NO_SELECTED_SPOOL",
        ),
        (
            {"spool_selected": None},
            "NO_SELECTED_SPOOL",
        ),
        (
            {"spool_empty": True},
            "SPOOL_EMPTY",
        ),
        (
            {"spool_empty": None},
            "INVALID_SPOOL_STATE",
        ),
        (
            {"spool_diameter": 2.85},
            "DIAMETER_MISMATCH",
        ),
        (
            {"spool_diameter": None},
            "DIAMETER_UNKNOWN",
        ),
        (
            {"sliced_diameter": None},
            "DIAMETER_UNKNOWN",
        ),
        (
            {"remaining_g": 20},
            "INSUFFICIENT_FILAMENT",
        ),
        (
            {"remaining_g": 31, "reserve_g": 2},
            "INSUFFICIENT_FILAMENT",
        ),
        (
            {"remaining_g": None},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
        (
            {"required_g": None},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
        (
            {"required_g": 0},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
        (
            {"required_g": -1},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
        (
            {"required_g": float("nan")},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
        (
            {"remaining_g": float("inf")},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
        (
            {"remaining_g": True},
            "FILAMENT_AMOUNT_UNKNOWN",
        ),
    ],
)
def test_preconditions(changes, reason):
    assert evaluate(**changes).reason == reason


def test_exact_amount():
    assert evaluate(remaining_g=30).status == "ALLOW"


def test_explicit_metadata():
    result = policy.parse_material_markers([
        ";Generated with Cura_SteamEngine",
        ";MV_MATERIAL_TYPE=PLA",
        ";MV_FILAMENT_DIAMETER=1.75",
        "M104 S210",
    ])

    assert result["status"] == "KNOWN"
    assert result["material"] == "PLA"
    assert result["diameter"] == 1.75


def test_no_temperature_guessing():
    result = policy.parse_material_markers([
        "M104 S200",
        "M140 S60",
    ])

    assert result["status"] == "UNKNOWN"
    assert result["material"] is None


def test_conflicting_materials():
    result = policy.parse_material_markers([
        ";MV_MATERIAL_TYPE=PLA",
        ";MV_MATERIAL_TYPE=PETG",
    ])

    assert result["status"] == "REVIEW"


def test_conflicting_diameters():
    result = policy.parse_material_markers([
        ";MV_MATERIAL_TYPE=PLA",
        ";MV_FILAMENT_DIAMETER=1.75",
        ";MV_FILAMENT_DIAMETER=2.85",
    ])

    assert result["status"] == "REVIEW"


@pytest.mark.parametrize(
    "value", ["nan", "inf", "-1", "0", "abc"]
)
def test_invalid_diameter_marker(value):
    result = policy.parse_material_markers([
        ";MV_MATERIAL_TYPE=PLA",
        ";MV_FILAMENT_DIAMETER=" + value,
    ])

    assert result["status"] == "REVIEW"


def test_temperature_offsets():
    result = temperature()

    assert result.status == "ALLOW"
    assert result.tool_offset == 10
    assert result.bed_offset == -5


def test_first_layer_difference_preserved():
    result = temperature()

    assert policy.project_target(
        205, result.tool_offset
    ) == 215

    assert policy.project_target(
        200, result.tool_offset
    ) == 210

    assert policy.project_target(
        65, result.bed_offset
    ) == 60

    assert policy.project_target(
        60, result.bed_offset
    ) == 55


@pytest.mark.parametrize(
    "offset", [-30, -5, 0, 5, 30]
)
def test_shutdown_stays_zero(offset):
    assert policy.project_target(0, offset) == 0


@pytest.mark.parametrize(
    "changes,reason",
    [
        (
            {"calibration_confirmed": False},
            "CALIBRATION_NOT_CONFIRMED",
        ),
        (
            {"calibrated_tool": None},
            "TEMPERATURE_UNKNOWN",
        ),
        (
            {"calibrated_tool": 0},
            "INVALID_TEMPERATURE",
        ),
        (
            {"calibrated_tool": 250},
            "TOOL_LIMIT_EXCEEDED",
        ),
        (
            {"tool_targets": [200, 225, 0]},
            "TOOL_LIMIT_EXCEEDED",
        ),
        (
            {"calibrated_bed": 90},
            "BED_LIMIT_EXCEEDED",
        ),
        (
            {"calibrated_bed": 0},
            "BED_HEATING_MODE_CHANGED",
        ),
        (
            {"tool_limits": None},
            "TOOL_LIMITS_UNKNOWN",
        ),
        (
            {"tool_targets": []},
            "TOOL_TARGETS_UNKNOWN",
        ),
        (
            {"tool_targets": [205, 0]},
            "TOOL_REFERENCE_NOT_FOUND",
        ),
        (
            {"tool_targets": [200, float("nan")]},
            "TOOL_TARGETS_INVALID",
        ),
        (
            {"tool_targets": [200, -1]},
            "TOOL_TARGET_INVALID",
        ),
        (
            {
                "material_decision": evaluate(
                    spool_material="PETG"
                )
            },
            "MATERIAL_MISMATCH",
        ),
    ],
)
def test_temperature_safety(changes, reason):
    result = temperature(**changes)

    assert result.status != "ALLOW"
    assert result.reason == reason
    assert result.tool_offset is None
    assert result.bed_offset is None


def test_unheated_bed():
    result = temperature(
        sliced_bed=0,
        calibrated_bed=0,
        bed_targets=[0],
    )

    assert result.status == "ALLOW"
    assert result.bed_offset == 0


def test_zero_offsets():
    result = temperature(
        calibrated_tool=200,
        calibrated_bed=60,
    )

    assert result.status == "ALLOW"
    assert result.tool_offset == 0
    assert result.bed_offset == 0


@pytest.mark.parametrize(
    "target,offset",
    [
        (-1, 0),
        (200, float("inf")),
        (200, -200),
        (200, -201),
        (float("nan"), 0),
    ],
)
def test_invalid_projection(target, offset):
    with pytest.raises(ValueError):
        policy.project_target(target, offset)