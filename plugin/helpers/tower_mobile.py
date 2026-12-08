
"""Persistent offline preparation of roll-specific calibration towers."""

import os
import json
import math
import html
import hashlib
import pathlib
import tempfile
import importlib.util

VERSION = "0.1.0-offline"

ROOT = pathlib.Path.home() / ".config/octoprint-materialverwaltung"

STORE = (
    pathlib.Path.home()
    / ".octoprint/data/materialverwaltung/tower-preparations"
)

PLANNER_HASH = (
    "94bd035be57eed7458c64c291f37ba85d3"
    "feb28e86594ec8d349fa33fc455ae9"
)

def require(condition, message):

    if not condition:
        raise ValueError(message)

def digest(text):

    return hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()

def planner():

    path = ROOT / "tower_planner.py"

    require(
        path.is_file()
        and not path.is_symlink()
        and hashlib.sha256(path.read_bytes()).hexdigest()
        == PLANNER_HASH,
        "Tower-Planer nicht verfuegbar."
    )

    spec = importlib.util.spec_from_file_location(
        "mv_mobile_planner", path
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module

def fingerprint(row):

    fields = (
        "databaseId", "code", "material",
        "density", "diameter", "noteText",
        "isActive", "isTemplate"
    )

    return digest(
        json.dumps(
            {key: row.get(key) for key in fields},
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False
        )
    )

def path_for(code, storage):

    import re

    require(
        isinstance(code, str)
        and re.fullmatch(r"F[0-9]{4}", code)
        and code != "F0000",
        "Ungueltige Rollennummer."
    )

    directory = pathlib.Path(storage)

    require(
        not directory.is_symlink(),
        "Ungueltiger Vorbereitungsspeicher."
    )

    path = directory / (code + ".json")

    require(
        not path.is_symlink(),
        "Ungueltige Vorbereitungsdatei."
    )

    return path

def verify_record(record, row):

    require(
        record.get("offline_only") is True
        and record.get("print_approved") is False,
        "Vorbereitung besitzt ungueltige Freigabe."
    )

    require(
        record.get("row_fingerprint") == fingerprint(row),
        "Produktdaten wurden geaendert. Neu vorbereiten."
    )

    plan = record.get("plan")

    require(
        isinstance(plan, dict)
        and plan.get("print_approved") is False
        and plan.get("offline_only") is True
        and plan.get("hardware_approval_required") is True,
        "Ungueltiger Tower-Plan."
    )

    require(
        plan.get("roll_code") == row.get("code")
        and plan.get("database_id") == row.get("databaseId"),
        "Vorbereitung gehoert zu einer anderen Rolle."
    )

    require(
        plan.get("validation", {}).get(
            "offline_validation_passed"
        ) is True,
        "Offline-Pruefung fehlt."
    )

    preview = plan.get("preview")

    require(
        isinstance(preview, str)
        and 0 < len(preview) <= 20_000_000
        and preview.startswith(
            "; OFFLINE ONLY - NO EXECUTABLE COMMANDS\n"
        )
        and all(
            line.startswith(";")
            for line in preview.splitlines()
        ),
        "Ungueltige Offline-Vorschau."
    )

    require(
        digest(preview) == plan.get("preview_sha256"),
        "Tower-Vorschau beschaedigt."
    )

    current = planner().make_plan(
        row, plan["variant"]
    )

    for field in (
        "temperatures",
        "bed_temperature",
        "density_g_cm3",
        "roll_code",
        "database_id",
        "material"
    ):

        require(
            current[field] == plan[field],
            "Vorbereitung nicht mehr aktuell."
        )

    current_remaining = float(
        row["remainingWeight"]
    )

    minimum = float(
        plan["minimum_remaining_weight_g"]
    )

    require(
        math.isfinite(minimum)
        and minimum > 0
        and current_remaining >= minimum,
        "Restbestand reicht nicht mehr aus."
    )

    return plan

def prepare(row, variant, current=None, storage=STORE):

    p = planner()

    identity = fingerprint(row)

    # Erzeugung und unabhaengige Offline-Validierung.
    # Keine Drucker- oder Upload-Schnittstelle.

    plan = p.prepare_tower(row, variant)

    fresh = current() if current else row

    require(
        isinstance(fresh, dict)
        and fingerprint(fresh) == identity,
        "Rolle wurde waehrend der Vorbereitung geaendert."
    )

    record = {
        "version": VERSION,
        "row_fingerprint": identity,
        "offline_only": True,
        "print_approved": False,
        "plan": plan
    }

    verify_record(record, fresh)

    path = path_for(row["code"], storage)

    path.parent.mkdir(
        mode=0o700,
        parents=True,
        exist_ok=True
    )

    payload = json.dumps(
        record,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":")
    ).encode("utf-8")

    require(
        len(payload) <= 24_000_000,
        "Vorbereitungsdatei zu gross."
    )

    fd, filename = tempfile.mkstemp(
        prefix=".tower-",
        dir=path.parent
    )

    temporary = pathlib.Path(filename)

    try:

        with os.fdopen(fd, "wb") as file:

            file.write(payload)
            file.flush()
            os.fsync(file.fileno())

        temporary.chmod(0o600)

        # Pro Rolle immer nur eine aktuelle Vorbereitung.
        os.replace(temporary, path)

    finally:

        temporary.unlink(missing_ok=True)

    return summary(fresh, storage)

def summary(row, storage=STORE):

    path = path_for(row["code"], storage)

    if not path.exists():
        return None

    require(
        path.is_file()
        and path.stat().st_size <= 24_000_000,
        "Vorbereitungsspeicher ungueltig."
    )

    record = json.loads(path.read_text())

    plan = verify_record(record, row)

    # Keine G-Code-Daten an die mobile Oberflaeche.
    return {
        key: value
        for key, value in plan.items()
        if key != "preview"
    }

def render(row, storage=STORE):

    esc = lambda value: html.escape(str(value))

    parts = [
        '<hr><section class="notice">',
        '<h2>Heat-Tower / Kalibrierung</h2>'
    ]

    try:

        plan = summary(row, storage)

        if plan:

            minutes, seconds = divmod(
                int(plan["base_print_seconds"]), 60
            )

            variant = (
                "Schnell" if plan["variant"] == "quick"
                else "Vollstaendig"
            )

            parts.extend([
                '<p><strong>Vorbereitet: '
                + esc(variant) + '</strong></p>',

                '<p>Duesentemperaturen: '
                + esc(", ".join(
                    str(t) for t in plan["temperatures"]
                ))
                + ' &deg;C</p>',

                '<p>Heizbett: '
                + esc(plan["bed_temperature"])
                + ' &deg;C</p>',

                '<p>Geschaetzter Verbrauch: '
                + esc(plan["estimated_consumption_g"])
                + ' g</p>',

                '<p>Erforderlicher Restbestand inkl. Reserve: '
                + esc(plan["minimum_remaining_weight_g"])
                + ' g</p>',

                '<p>Basisdruckzeit: '
                + esc(f"{minutes}:{seconds:02d}")
                + ' Min. zuzuglich Aufheiz- und Wartezeiten.</p>',

                '<p>Offline-Pruefung bestanden.</p>'
            ])

            for warning in plan.get("warnings", []):
                parts.append(
                    '<p>' + esc(warning) + '</p>'
                )

        else:

            parts.append(
                '<p>Noch kein Heat-Tower vorbereitet.</p>'
            )

    except Exception:

        parts.append(
            '<p>Vorbereitung nicht aktuell oder nicht lesbar. '
            'Bitte erneut vorbereiten.</p>'
        )

    parts.extend([
        '<p><button type="button" '
        'data-mv-tower="tower_prepare_quick">'
        'Schnellen Heat-Tower vorbereiten</button></p>',

        '<p><button type="button" '
        'data-mv-tower="tower_prepare_full">'
        'Vollstaendigen Heat-Tower vorbereiten</button></p>',

        '<p><strong>Druckstart noch gesperrt.</strong> '
        'Die Vorbereitung heizt den Drucker nicht auf.</p>',

        '</section>'
    ])

    return "".join(parts)
