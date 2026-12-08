
"""Material-based heat tower planning, offline only."""

import re
import math
import json
import hashlib
import pathlib
import importlib.util

VERSION = "0.1.0-offline"

ROOT = pathlib.Path.home() / ".config/octoprint-materialverwaltung"

DEPENDENCIES = {

    "tower_builder.py":
        "cccebb614a6dd83e79d4bfcab9abfd7b"
        "15098952bed718ea458ad1db4315ef84",

    "tower_validator.py":
        "d2f2ad300ae2ec0461b60a0f0b94f8d033"
        "858b43ed4c21dcb6725dab9e265e9d"
}

NOTE_PREFIX = (
    "Registriert ueber Materialverwaltung"
    "\nHerstellerangaben (bestaetigt):\n"
)

# Ausschliesslich der bisher offline getestete
# PLA-Kalibrierungsbereich.

NOZZLE_MIN = 190
NOZZLE_MAX = 230

BED_MIN = 50
BED_MAX = 60

def require(condition, message):

    if not condition:
        raise ValueError(message)

def load_dependency(name):

    require(
        name in DEPENDENCIES,
        "Unbekanntes Modul."
    )

    path = ROOT / name

    require(
        path.is_file() and not path.is_symlink(),
        "Modul nicht verfuegbar."
    )

    digest = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()

    require(
        digest == DEPENDENCIES[name],
        "Modulpruefsumme ungueltig: " + name
    )

    spec = importlib.util.spec_from_file_location(
        "mv_" + path.stem, path
    )

    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)

    return module

def numeric(value, field):

    require(
        type(value) in (str, int, float),
        "Angabe fehlt oder ist ungueltig: " + field
    )

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            "Ungueltige Angabe: " + field
        )

    require(
        math.isfinite(number),
        "Ungueltige Angabe: " + field
    )

    return number

def manufacturer_data(row):

    note = row.get("noteText")

    require(
        isinstance(note, str)
        and len(note) <= 32768
        and note.startswith(NOTE_PREFIX),
        "Bestaetigte Herstellerangaben fehlen."
    )

    try:

        data = json.loads(
            note[len(NOTE_PREFIX):]
        )

    except (TypeError, ValueError):

        raise ValueError(
            "Herstellerangaben nicht lesbar."
        )

    require(
        isinstance(data, dict),
        "Herstellerangaben ungueltig."
    )

    return data

def temperature_range(
    data, low_key, high_key,
    supported_min, supported_max
):

    low = numeric(data.get(low_key), low_key)
    high = numeric(data.get(high_key), high_key)

    require(
        low <= high,
        "Widerspruechlicher Temperaturbereich."
    )

    effective_low = max(
        supported_min, math.ceil(low)
    )

    effective_high = min(
        supported_max, math.floor(high)
    )

    require(
        effective_low <= effective_high,
        "Kein unterstuetzter Temperaturbereich."
    )

    return {
        "manufacturer_min": low,
        "manufacturer_max": high,
        "effective_min": effective_low,
        "effective_max": effective_high,
        "limited_by_profile": (
            low < supported_min
            or high > supported_max
        )
    }

def make_stages(low, high, count):

    require(
        count in (5, 9),
        "Ungueltige Tower-Variante."
    )

    require(
        high - low >= count - 1,
        "Temperaturbereich fuer diese "
        "Tower-Variante zu klein."
    )

    # Gleichmaessig ueber den erlaubten Bereich
    # verteilen. Rundung auf ganze Grad Celsius.

    denominator = count - 1

    temperatures = [

        (
            2 * (
                high * denominator
                - index * (high - low)
            )
            + denominator
        ) // (2 * denominator)

        for index in range(count)
    ]

    require(
        temperatures[0] == high
        and temperatures[-1] == low,
        "Temperaturbereich nicht vollstaendig."
    )

    require(
        all(
            a > b for a, b in zip(
                temperatures, temperatures[1:]
            )
        ),
        "Doppelte Temperaturstufen."
    )

    return temperatures

def make_plan(row, variant):

    require(
        isinstance(row, dict),
        "Rolle nicht gefunden."
    )

    require(
        variant in ("quick", "full"),
        "Bitte eine Tower-Variante waehlen."
    )

    code = row.get("code")

    require(
        isinstance(code, str)
        and re.fullmatch(r"F[0-9]{4}", code)
        and code != "F0000",
        "Ungueltige Rollennummer."
    )

    database_id = row.get("databaseId")

    require(
        type(database_id) is int
        and database_id > 0,
        "Rolle noch nicht registriert."
    )

    require(
        row.get("isActive") in (True, 1)
        and row.get("isTemplate") in (False, 0),
        "Rolle ist gesperrt."
    )

    remaining = numeric(
        row.get("remainingWeight"),
        "Restgewicht"
    )

    require(
        remaining > 0,
        "Rolle ist leer."
    )

    density = numeric(
        row.get("density"),
        "Filamentdichte"
    )

    require(
        0.1 <= density <= 10,
        "Filamentdichte ungueltig."
    )

    diameter = numeric(
        row.get("diameter"),
        "Filamentdurchmesser"
    )

    require(
        abs(diameter - 1.75) <= 0.001,
        "Nur 1,75 mm Filament unterstuetzt."
    )

    material = str(
        row.get("material") or ""
    ).strip().upper()

    require(
        material == "PLA",
        "Dieses Material ist noch nicht "
        "fuer die Tower-Planung freigegeben."
    )

    data = manufacturer_data(row)

    nozzle = temperature_range(
        data,
        "nozzle_min_c", "nozzle_max_c",
        NOZZLE_MIN, NOZZLE_MAX
    )

    bed = temperature_range(
        data,
        "bed_min_c", "bed_max_c",
        BED_MIN, BED_MAX
    )

    temperatures = make_stages(
        nozzle["effective_min"],
        nozzle["effective_max"],
        5 if variant == "quick" else 9
    )

    # Mittlere ganzzahlige Temperatur innerhalb
    # des ueberlappenden Bettbereichs.

    bed_temperature = (
        bed["effective_min"]
        + bed["effective_max"]
        + 1
    ) // 2

    warnings = []

    if nozzle["limited_by_profile"]:

        warnings.append(
            "Duesentemperaturbereich durch "
            "das Testprofil begrenzt."
        )

    if bed["limited_by_profile"]:

        warnings.append(
            "Betttemperaturbereich durch "
            "das Testprofil begrenzt."
        )

    return {
        "version": VERSION,
        "roll_code": code,
        "database_id": database_id,
        "material": material,
        "variant": variant,
        "temperatures": temperatures,
        "bed_temperature": bed_temperature,
        "nozzle_range": nozzle,
        "bed_range": bed,
        "density_g_cm3": density,
        "remaining_weight_g": remaining,
        "warnings": warnings,
        "manufacturer_data_confirmation_required": True,
        "offline_only": True,
        "print_approved": False
    }

def consumption(filament_mm, density, remaining):

    filament_mm = numeric(
        filament_mm, "Filamentlaenge"
    )

    density = numeric(density, "Dichte")
    remaining = numeric(remaining, "Restgewicht")

    require(
        0 < filament_mm <= 10000,
        "Filamentlaenge ungueltig."
    )

    require(
        0.1 <= density <= 10,
        "Dichte ungueltig."
    )

    area = math.pi * 0.875 ** 2

    weight = filament_mm * area / 1000 * density

    # Reserve nur fuer die Verfuegbarkeitspruefung.
    # Keine zusaetzliche Verbrauchsbuchung.

    reserve = max(1.0, weight * 0.10)

    required = weight + reserve

    require(
        remaining >= required,
        "Nicht genuegend Filament fuer den Heat-Tower."
    )

    return {
        "estimated_consumption_g": round(weight, 3),
        "reserve_g": round(reserve, 3),
        "minimum_remaining_weight_g": round(required, 3)
    }

def prepare_tower(row, variant):

    plan = make_plan(row, variant)

    builder = load_dependency("tower_builder.py")

    validator = load_dependency("tower_validator.py")

    result = builder.build_tower(
        plan["temperatures"],
        plan["bed_temperature"]
    )

    checked = validator.validate(result)

    require(
        checked["offline_validation_passed"] is True
        and checked["print_approved"] is False,
        "Offline-Validierung fehlgeschlagen."
    )

    require(
        result["temperatures"] == plan["temperatures"]
        and result["bed_temperature"] == plan["bed_temperature"],
        "Temperaturplan stimmt nicht ueberein."
    )

    model_length = result["model_filament_mm"]
    prime_length = result["prime_filament_mm"]

    require(
        prime_length == 8,
        "Reinigungslinie unerwartet."
    )

    usage = consumption(
        model_length + prime_length,
        plan["density_g_cm3"],
        plan["remaining_weight_g"]
    )

    plan.update(usage)

    plan.update({
        "model_filament_mm": model_length,
        "prime_filament_mm": prime_length,
        "base_print_seconds": result["base_print_seconds"],
        "additional_time_seconds": None,
        "layer_count": result["layer_count"],
        "geometry_sha256": result["geometry_sha256"],
        "preview_sha256": result["preview_sha256"],
        "validation": checked,
        "preview": result["preview"],
        "hardware_approval_required": True,
        "print_approved": False
    })

    return plan
