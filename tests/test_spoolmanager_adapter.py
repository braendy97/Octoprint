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


adapter = load("spoolmanager_adapter")
core = load("material_core")


def row(**changes):
    values = {
        "databaseId": 17,
        "displayName": "Test PLA",
        "vendor": "Test manufacturer",
        "material": "PLA",
        "isActive": True,
        "isTemplate": False,
        "diameter": 1.75,
        "density": 1.24,
        "totalWeight": 1000.0,
        "usedWeight": 200.0,
        "remainingWeight": 800.0,
        "totalLength": 330000,
        "usedLength": 66000,
        "temperature": 205,
        "bedTemperature": 60,
        "offsetTemperature": 0,
        "offsetBedTemperature": 0,
        "offsetEnclosureTemperature": None,
    }
    values.update(changes)
    return SimpleNamespace(**values)


class FakePlugin:
    def __init__(self, models):
        self.models = models
        self.calls = 0

    def loadSelectedSpools(self):
        self.calls += 1
        return self.models


def test_selected_spool():
    plugin = FakePlugin([row()])
    result = adapter.selected_spool(plugin)
    assert result.status == "AVAILABLE"
    assert result.spool.database_id == 17
    assert result.spool.material == "PLA"
    assert result.spool.remaining_weight_g == 800
    assert plugin.calls == 1


@pytest.mark.parametrize(
    "changes, status, reason",
    [
        ({"isActive": False}, "BLOCK", "SPOOL_INACTIVE"),
        ({"isTemplate": True}, "BLOCK", "SPOOL_IS_TEMPLATE"),
        ({"remainingWeight": 0}, "BLOCK", "SPOOL_EMPTY"),
        ({"usedWeight": 1000}, "BLOCK", "SPOOL_EMPTY"),
        ({"isActive": None}, "REVIEW", "SPOOL_STATUS_UNKNOWN"),
        ({"isTemplate": None}, "REVIEW", "SPOOL_STATUS_UNKNOWN"),
        ({"databaseId": True}, "REVIEW", "SPOOL_STATUS_UNKNOWN"),
        ({"material": ""}, "REVIEW", "SPOOL_MATERIAL_INCOMPLETE"),
        ({"diameter": None}, "REVIEW", "SPOOL_MATERIAL_INCOMPLETE"),
        ({"diameter": 0}, "REVIEW", "SPOOL_MATERIAL_INCOMPLETE"),
    ],
)
def test_spool_status(changes, status, reason):
    result = adapter.selected_spool(FakePlugin([row(**changes)]))
    assert result.status == status
    assert result.reason == reason


@pytest.mark.parametrize("models", [[], [None]])
def test_no_selection(models):
    assert adapter.selected_spool(FakePlugin(models)).status == "BLOCK"


def test_second_tool():
    result = adapter.selected_spool(
        FakePlugin([row(), row(databaseId=18)])
    )
    assert result.reason == "MULTIPLE_TOOLS_SELECTED"


def test_empty_second_tool():
    assert adapter.selected_spool(
        FakePlugin([row(), None])
    ).status == "AVAILABLE"


def test_unsupported_tool():
    assert adapter.selected_spool(
        FakePlugin([row()]), 1
    ).status == "BLOCK"


def test_unavailable_plugin():
    assert adapter.selected_spool(None).status == "REVIEW"


def test_missing_api():
    assert adapter.selected_spool(object()).status == "REVIEW"


def test_invalid_response():
    assert adapter.selected_spool(
        FakePlugin({"unexpected": "response"})
    ).status == "REVIEW"


def test_api_exception():
    class Broken:
        def loadSelectedSpools(self):
            raise RuntimeError("Database unavailable")

    assert adapter.selected_spool(Broken()).status == "REVIEW"


def test_optional_density():
    result = adapter.selected_spool(FakePlugin([row(density=None)]))
    assert result.status == "AVAILABLE"
    assert result.spool.density_g_cm3 is None
    assert "DENSITY_UNKNOWN" in result.spool.issues


def test_temperature_not_calibration():
    spool = adapter.snapshot(row())
    assert spool.nozzle_temperature == 205
    assert spool.bed_temperature == 60
    assert spool.calibration_confirmed is False


def test_zero_bed_temperature():
    assert adapter.snapshot(row(bedTemperature=0)).bed_temperature == 0


def test_weight_conflict():
    spool = adapter.snapshot(row(remainingWeight=900))
    assert spool.remaining_weight_g == 800
    assert "REMAINING_WEIGHT_CONFLICT" in spool.issues
    assert adapter.evaluate_quantity(spool, 1000, core).status == "REVIEW"


def test_weight_calculated():
    assert adapter.snapshot(
        row(remainingWeight=None)
    ).remaining_weight_g == 800


def test_unknown_weight():
    spool = adapter.snapshot(
        row(remainingWeight=None, totalWeight=None, usedWeight=None)
    )
    assert spool.remaining_weight_g is None


def test_used_weight_exceeds_total():
    spool = adapter.snapshot(row(usedWeight=1100))
    assert spool.empty
    assert "WEIGHT_INCONSISTENT" in spool.issues


def test_weight_sufficient():
    result = adapter.evaluate_quantity(adapter.snapshot(row()), 1000, core)
    assert result.status == "SUFFICIENT"
    assert result.required_g == pytest.approx(2.9825, rel=0.001)


def test_weight_insufficient():
    spool = adapter.snapshot(row(usedWeight=999, remainingWeight=1))
    assert adapter.evaluate_quantity(spool, 1000, core).status == "INSUFFICIENT"


def test_reserve_length():
    spool = adapter.snapshot(row())
    normal = adapter.evaluate_quantity(spool, 1000, core)
    reserved = adapter.evaluate_quantity(
        spool, 1000, core, reserve_length_mm=100
    )
    assert reserved.required_mm == 1100
    assert reserved.required_g == pytest.approx(normal.required_g * 1.1)


def test_density_unknown_length_unverified():
    spool = adapter.snapshot(row(density=None))
    result = adapter.evaluate_quantity(spool, 1000, core)
    assert result.status == "REVIEW"
    assert result.reason == "QUANTITY_NOT_VERIFIABLE"


def test_verified_length_inventory():
    spool = adapter.snapshot(row(density=None))
    result = adapter.evaluate_quantity(
        spool, 1000, core, length_inventory_verified=True
    )
    assert result.status == "SUFFICIENT"
    assert result.remaining_mm == 264000


def test_verified_length_insufficient():
    spool = adapter.snapshot(row(density=None))
    result = adapter.evaluate_quantity(
        spool, 300000, core, length_inventory_verified=True
    )
    assert result.status == "INSUFFICIENT"


@pytest.mark.parametrize(
    "value",
    [None, True, 0, -1, float("nan"), float("inf")],
)
def test_invalid_required_length(value):
    result = adapter.evaluate_quantity(
        adapter.snapshot(row()), value, core
    )
    assert result.status == "REVIEW"


@pytest.mark.parametrize(
    "changes",
    [
        {"remainingWeight": -1},
        {"usedWeight": "invalid"},
        {"totalWeight": float("inf")},
        {"remainingWeight": True},
    ],
)
def test_invalid_inventory(changes):
    spool = adapter.snapshot(row(**changes))
    assert adapter.evaluate_quantity(spool, 1000, core).status == "REVIEW"


@pytest.mark.parametrize(
    "changes",
    [
        {"remainingWeight": 0},
        {"isActive": False},
        {"isTemplate": True},
    ],
)
def test_unavailable_spool_quantity_blocked(changes):
    spool = adapter.snapshot(row(**changes))
    assert adapter.evaluate_quantity(spool, 1000, core).status == "BLOCK"


def test_unknown_status_quantity_review():
    spool = adapter.snapshot(row(isActive=None))
    assert adapter.evaluate_quantity(spool, 1000, core).status == "REVIEW"


def test_offset_clear():
    status, reason = adapter.inspect_offset_conflict(
        adapter.snapshot(row()),
        spoolmanager_offsets_enabled=False,
        current_offsets={"tool0": 0, "bed": 0},
    )
    assert status == "CLEAR"


@pytest.mark.parametrize("enabled", [True, None, 0])
def test_offset_ownership_unknown(enabled):
    status, reason = adapter.inspect_offset_conflict(
        adapter.snapshot(row()),
        spoolmanager_offsets_enabled=enabled,
        current_offsets={"tool0": 0, "bed": 0},
    )
    assert status == "REVIEW"


@pytest.mark.parametrize(
    "offsets",
    [
        None,
        {},
        {"tool0": 0},
        {"tool0": 10, "bed": 0},
        {"tool0": 0, "bed": -5},
        {"tool0": float("nan"), "bed": 0},
        {"tool0": True, "bed": 0},
        {"tool0": 0, "bed": 0, "chamber": 5},
    ],
)
def test_offset_conflicts(offsets):
    status, reason = adapter.inspect_offset_conflict(
        adapter.snapshot(row()),
        spoolmanager_offsets_enabled=False,
        current_offsets=offsets,
    )
    assert status == "REVIEW"


def test_invalid_spool_offset():
    spool = adapter.snapshot(row(offsetTemperature="invalid"))
    status, reason = adapter.inspect_offset_conflict(
        spool,
        spoolmanager_offsets_enabled=False,
        current_offsets={"tool0": 0, "bed": 0},
    )
    assert status == "REVIEW"


def test_mapping_input():
    assert adapter.snapshot(vars(row())).database_id == 17


def test_snapshot_does_not_mutate_model():
    model = row()
    before = dict(vars(model))
    adapter.snapshot(model)
    assert vars(model) == before


def test_selection_does_not_mutate_model():
    model = row()
    before = dict(vars(model))
    adapter.selected_spool(FakePlugin([model]))
    assert vars(model) == before
