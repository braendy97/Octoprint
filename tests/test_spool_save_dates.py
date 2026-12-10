import ast
import copy
import json
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "plugin/materialverwaltung.py"

tree = ast.parse(SOURCE.read_text(encoding="utf-8"))

wanted = {
    "_mv_spool_save_date",
    "_mv_save_tower_result",
    "_mv_archive",
}

methods = [
    node for node in ast.walk(tree)
    if isinstance(node, ast.FunctionDef)
    and node.name in wanted
]

assert len(methods) == 3

module = ast.parse("class Harness: pass")
module.body[0].body = methods
ast.fix_missing_locations(module)

namespace = {}
exec(compile(module, str(SOURCE), "exec"), namespace)

Harness = namespace["Harness"]


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, None),
        ("", None),
        ("2026-12-09", "2026-12-09"),
        ("2026-12-09 21:59:30.341937", "2026-12-09"),
        ("2026-12-09T21:59:30+01:00", "2026-12-09"),
        (date(2026, 12, 9), "2026-12-09"),
        (datetime(2026, 12, 9, 21, 59), "2026-12-09"),
    ],
)
def test_spool_save_date(value, expected):
    assert Harness()._mv_spool_save_date(value) == expected

    if expected is not None:
        datetime.strptime(expected, "%Y-%m-%d")


@pytest.mark.parametrize(
    "value",
    [123, True, "not-a-date", "2026-02-30"],
)
def test_invalid_spool_date(value):
    with pytest.raises(ValueError):
        Harness()._mv_spool_save_date(value)


class FakePlugin(Harness):
    def __init__(self):
        self.payload = None

    def _mv_idle(self):
        pass

    def _mv_registry(self):
        return {
            "F0001": {
                "state": "registered",
                "databaseId": 1,
            }
        }

    def _mv_selected(self):
        return None

    def _mv_find(self, code):
        assert code == "F0001"
        return self.payload

    def _mv_api(self, route, method, payload):
        assert route == "/plugin/SpoolManager/saveSpool"
        assert method == "PUT"

        for field in ("firstUse", "lastUse", "purchasedOn"):
            value = payload[field + "KO"]

            if value is not None:
                datetime.strptime(value, "%Y-%m-%d")

        self.payload = copy.deepcopy(payload)


@pytest.mark.parametrize("action", ["calibrate", "archive"])
def test_real_save_handlers(action):
    row = {
        "databaseId": 1,
        "code": "F0001",
        "isActive": True,
        "isTemplate": False,
        "firstUse": "2026-12-09 21:59:30.341937",
        "lastUse": "2026-12-09T22:30:01",
        "purchasedOn": None,
        "temperature": None,
        "totalWeight": 1000,
        "usedWeight": 257.8,
        "remainingWeight": 742.2,
        "labels": json.dumps([
            "Unkalibriert",
            "Heat-Tower geplant: Schnell",
        ]),
        "noteDeltaFormat": None,
    }

    original = copy.deepcopy(row)
    plugin = FakePlugin()

    if action == "calibrate":
        plugin._mv_save_tower_result(
            row,
            {"temperature": 210, "confirmed": True},
        )

        assert plugin.payload["temperature"] == 210
        assert "Kalibriert" in plugin.payload["labels"]
        assert "Unkalibriert" not in plugin.payload["labels"]
        assert "Heat-Tower Ergebnis: 210 C" in plugin.payload["labels"]

    else:
        plugin._mv_archive(row)

        assert plugin.payload["isActive"] is False
        assert "Leer" in plugin.payload["labels"]

    assert plugin.payload["firstUseKO"] == "2026-12-09"
    assert plugin.payload["lastUseKO"] == "2026-12-09"
    assert plugin.payload["purchasedOnKO"] is None

    for field in ("totalWeight", "usedWeight", "remainingWeight"):
        assert plugin.payload[field] == original[field]

    assert row == original
