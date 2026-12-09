import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "plugin/helpers/calibration_contract.py"

SPEC = importlib.util.spec_from_file_location(
    "calibration_contract_test_module", PATH
)

module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = module
SPEC.loader.exec_module(module)


def spool(**changes):
    result = {
        "databaseId": 123,
        "isActive": True,
        "isTemplate": False,
        "temperature": 205,
        "bedTemperature": 60,
        "remainingWeight": 800,
        "labels": [
            "Kalibriert",
            "Heat-Tower Ergebnis: 205 C",
            "Kalibriert am: 2026-12-09T20:00:00+00:00",
        ],
    }

    result.update(changes)
    return result


def test_confirmed_calibration():
    result = module.read_calibration(spool())

    assert result.confirmed
    assert result.status == "CONFIRMED"
    assert result.nozzle_temperature == 205
    assert result.bed_calibrated is False
    assert result.calibrated_at == "2026-12-09T20:00:00+00:00"


def test_json_labels():
    row = spool()
    row["labels"] = json.dumps(row["labels"])

    assert module.read_calibration(row).confirmed


def test_object_model():
    row = SimpleNamespace(**spool())

    assert module.read_calibration(row).confirmed


def test_no_mutation():
    row = spool()
    before = json.dumps(row, sort_keys=True)

    module.read_calibration(row)

    assert json.dumps(row, sort_keys=True) == before


def test_manufacturer_temperature_not_calibrated():
    result = module.read_calibration(
        spool(labels=["Unkalibriert", "Temperatur hinterlegt"])
    )

    assert result.status == "UNCALIBRATED"
    assert not result.confirmed
    assert result.nozzle_temperature is None


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"isActive": False}, "INACTIVE_SPOOL"),
        ({"isActive": 0}, "INACTIVE_SPOOL"),
        ({"isTemplate": True}, "TEMPLATE_SPOOL"),
        ({"isTemplate": 1}, "TEMPLATE_SPOOL"),
        ({"remainingWeight": 0}, "EMPTY_SPOOL"),
        ({"remainingWeight": -1}, "EMPTY_SPOOL"),
        ({"remainingWeight": "0"}, "EMPTY_SPOOL"),
        ({"labels": ["Leer"]}, "EMPTY_SPOOL"),
    ],
)
def test_blocked_spools(changes, reason):
    result = module.read_calibration(spool(**changes))

    assert result.status == "BLOCK"
    assert result.reason == reason
    assert not result.confirmed


@pytest.mark.parametrize(
    "changes",
    [
        {"isActive": None},
        {"isActive": "true"},
        {"isTemplate": None},
        {"isTemplate": "false"},
        {"labels": "not json"},
        {"labels": {}},
        {"labels": [123]},
        {"remainingWeight": float("nan")},
        {"remainingWeight": float("inf")},
        {"remainingWeight": True},
        {"remainingWeight": "invalid"},
        {"temperature": 206},
        {"temperature": None},
        {"temperature": True},
        {"temperature": float("nan")},
        {"temperature": 205.5},
        {"temperature": 251},
        {"temperature": 149},
    ],
)
def test_invalid_records_require_review(changes):
    result = module.read_calibration(spool(**changes))

    assert result.status == "REVIEW"
    assert not result.confirmed
    assert result.nozzle_temperature is None


@pytest.mark.parametrize(
    "extra",
    [
        "Unkalibriert",
        "Kalibrierung spaeter",
        "Heat-Tower geplant: Schnell",
        "Heat-Tower geplant: Vollstaendig",
        "Kalibriert",
        "Heat-Tower Ergebnis: 210 C",
        "Kalibriert am: 2026-12-09T21:00:00+00:00",
    ],
)
def test_conflicting_labels(extra):
    row = spool()
    row["labels"].append(extra)

    assert module.read_calibration(row).status == "REVIEW"


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_record_part(index):
    row = spool()
    row["labels"].pop(index)

    assert module.read_calibration(row).status == "REVIEW"


@pytest.mark.parametrize(
    "value",
    [
        "Kalibriert am: invalid",
        "Kalibriert am: 2026-12-09",
        "Kalibriert am: 2026-12-09T20:00:00",
    ],
)
def test_invalid_date(value):
    row = spool()
    row["labels"][2] = value

    assert module.read_calibration(row).status == "REVIEW"


@pytest.mark.parametrize(
    "value",
    [
        "Heat-Tower Ergebnis: 205.5 C",
        "Heat-Tower Ergebnis: 205",
        "Heat-Tower Ergebnis: 999 C",
        "Heat-Tower Ergebnis: -205 C",
    ],
)
def test_invalid_result(value):
    row = spool()
    row["labels"][1] = value

    assert module.read_calibration(row).status == "REVIEW"


@pytest.mark.parametrize("temperature", [150, 195, 205, 230, 250])
def test_storage_temperature_boundaries(temperature):
    row = spool(temperature=temperature)
    row["labels"][1] = f"Heat-Tower Ergebnis: {temperature} C"

    result = module.read_calibration(row)

    assert result.confirmed
    assert result.nozzle_temperature == temperature


def test_optional_density():
    row = spool(density=None)

    assert module.read_calibration(row).confirmed


def test_optional_remaining_weight():
    row = spool(remainingWeight=None)

    assert module.read_calibration(row).confirmed


def test_note_and_unrelated_labels():
    row = spool()
    row["labels"].extend([
        "Heat-Tower Bemerkung: gute Oberflaeche",
        "PLA",
        "Olive",
    ])

    assert module.read_calibration(row).confirmed


def test_no_spool():
    result = module.read_calibration(None)

    assert result.status == "BLOCK"
    assert result.reason == "NO_SPOOL"
