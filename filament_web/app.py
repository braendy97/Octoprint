"""Local filament registration application.

Explicit data directory, no OctoPrint or printer connection.
Production access restrictions belong to the HA ingress deployment.
"""

from __future__ import annotations

import hashlib
import json
import importlib.util
import secrets
import sqlite3
import threading
import time

from pathlib import Path
from urllib.parse import urlencode
from filament_core.contracts import RollNumber
from filament_core.database import (
    transaction, registration_transaction,
)
from decimal import Decimal
from datetime import date

from flask import (
    Flask, abort, jsonify, redirect,
    render_template_string, request, session,
)

from filament_core.database import (
    initialize_database, open_database,
)
from filament_core.products import Property
from filament_core.roll_service import RollService

from .presentation import page, qr_svg
from .photo import mv_photo_clean, mv_photo_gemini
from .product_validation import (
    clean_product, normalized,
    TEXT_FIELDS, NUMBER_FIELDS,
)


FIELD_LABELS = {
    "manufacturer": "Hersteller",
    "product_name": "Produktname",
    "material": "Material",
    "material_variant": "Materialvariante",
    "color": "Farbe",
    "color_code": "Hersteller-Farbcode",
    "sku": "Artikelnummer",
    "ean": "EAN / GTIN",
    "manufacturer_url": "Herstellerseite",
    "datasheet_url": "Datenblatt",
    "diameter_mm": "Filamentdurchmesser (mm)",
    "net_weight_g": "Nenngewicht (g)",
    "density_g_cm3": "Dichte (g/cm3)",
    "nozzle_min_c": "Duese minimum (C)",
    "nozzle_max_c": "Duese maximum (C)",
    "bed_min_c": "Druckbett minimum (C)",
    "bed_max_c": "Druckbett maximum (C)",
    "drying_temp_c": "Trocknungstemperatur (C)",
    "drying_hours": "Trocknungsdauer (h)",
    "empty_spool_weight_g": "Tara (g)",
    "max_print_speed_mm_s": "Max. Druckgeschwindigkeit",
    "cooling_fan_percent": "Luefterleistung (%)",
}


def optional(form, name):
    value = form.get(name, "").strip()
    return value or None


def number(form, name):
    value = optional(form, name)
    return value.replace(",", ".") if value else None


def product_data(form):
    result = {}

    for name in TEXT_FIELDS:
        value = optional(form, name)
        if value is not None:
            result[name] = value

    for name in NUMBER_FIELDS:
        value = number(form, name)
        if value is not None:
            result[name] = float(value)

    return clean_product(result)




MATERIAL_BASE_FIELDS = {
    "manufacturer": "manufacturer_name",
    "manufacturer_url": "manufacturer_website",
    "product_name": "name",
    "material": "material_family",
    "color": "color_name",
    "sku": "article_number",
    "rgb_hex": "rgb_hex",
}

MATERIAL_PROPERTY_FIELDS = (
    (TEXT_FIELDS | set(NUMBER_FIELDS))
    - set(MATERIAL_BASE_FIELDS)
)

MATERIAL_CORRECTION_LOCATOR = "fm09:material-correction:v1"


def material_view(service, product_id):
    """Build the current material view without writing data."""
    catalogue = service.catalogue
    product = catalogue.get_product(product_id)

    values = {
        key: product[column]
        for key, column in MATERIAL_BASE_FIELDS.items()
        if product.get(column) is not None
    }

    sources = catalogue.list_sources(product_id)
    properties = catalogue.list_properties(product_id)

    corrections = [
        item for item in sources
        if item["source_kind"] == "manual"
        and item["locator"] == MATERIAL_CORRECTION_LOCATOR
    ]

    correction_ids = {
        item["id"] for item in corrections
    }

    conflicts = set()

    def unpack(row):
        return (
            row["number_value"]
            if row["number_value"] is not None
            else row["text_value"]
        )

    for key in MATERIAL_PROPERTY_FIELDS:
        original = [
            unpack(row)
            for row in properties
            if row["property_key"] == key
            and row["source_id"] not in correction_ids
        ]

        if original:
            if all(value == original[0] for value in original):
                values[key] = original[0]
            else:
                conflicts.add(key)

    # Explicit manual corrections take precedence in this
    # material view, without destroying historical evidence.
    for item in corrections:
        payload = json.loads(item["evidence"])

        cleared = payload.get("cleared", [])

        if not isinstance(cleared, list):
            raise ValueError("Invalid material correction")

        for key in cleared:
            if key not in MATERIAL_PROPERTY_FIELDS:
                raise ValueError("Invalid cleared property")

            values.pop(key, None)
            conflicts.discard(key)

        for row in properties:
            if row["source_id"] != item["id"]:
                continue

            key = row["property_key"]

            if key not in MATERIAL_PROPERTY_FIELDS:
                raise ValueError("Invalid corrected property")

            values[key] = unpack(row)
            conflicts.discard(key)

    revision_payload = json.dumps(
        {
            "product": product,
            "sources": sources,
            "properties": properties,
        },
        sort_keys=True,
        ensure_ascii=True,
    )

    revision = hashlib.sha256(
        revision_payload.encode("utf-8")
    ).hexdigest()

    return {
        "product": product,
        "values": values,
        "conflicts": sorted(conflicts),
        "sources": sources,
        "properties": properties,
        "revision": revision,
    }


def update_material(service, form, product_id):
    """Save explicit corrections without touching physical rolls."""
    import re
    from urllib.parse import urlsplit

    current = material_view(service, product_id)

    if not secrets.compare_digest(
        form.get("revision", ""),
        current["revision"],
    ):
        raise ValueError("Material changed since opening")

    catalogue = service.catalogue
    product = current["product"]
    before = current["values"]
    values = dict(before)

    allowed = TEXT_FIELDS | set(NUMBER_FIELDS) | {"rgb_hex"}

    for key in allowed:
        if key not in form:
            continue

        raw = optional(form, key)

        if raw is None:
            values.pop(key, None)
            continue

        if "\x00" in raw:
            raise ValueError("Invalid material text")

        if key == "rgb_hex":
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", raw):
                raise ValueError("Invalid RGB")

            values[key] = raw.upper()
            continue

        value = raw

        if key in NUMBER_FIELDS:
            value = float(raw.replace(",", "."))

        cleaned = clean_product({key: value})

        if key.endswith("_url"):
            url = cleaned[key]

            if any(c.isspace() for c in url):
                raise ValueError("Invalid URL")

            _ = urlsplit(url).port

        values[key] = cleaned[key]

    if not all(
        values.get(key)
        for key in ("manufacturer", "product_name", "material")
    ):
        raise ValueError("Required material information missing")

    # Also validate relationships across changed and
    # unchanged numeric fields.
    clean_product({
        key: value
        for key, value in values.items()
        if key != "rgb_hex"
    })

    maker_id = product["manufacturer_id"]

    manufacturer_changed = any(
        before.get(key) != values.get(key)
        for key in ("manufacturer", "manufacturer_url")
    )

    if manufacturer_changed:
        if form.get("confirm_manufacturer") != "yes":
            raise ValueError("Shared manufacturer change requires confirmation")

        if any(
            item["id"] != maker_id
            and normalized(item["name"])
            == normalized(values["manufacturer"])
            for item in catalogue.list_manufacturers()
        ):
            raise ValueError("Manufacturer already exists")

    # Do not silently merge two material identities.
    for other in catalogue.list_products(
        manufacturer_id=maker_id
    ):
        if other["id"] == product_id:
            continue

        if (
            normalized(other["name"])
            == normalized(values["product_name"])
            and normalized(other["material_family"])
            == normalized(values["material"])
            and (other["article_number"] or "")
            == (values.get("sku") or "")
            and (other["color_name"] or "")
            == (values.get("color") or "")
        ):
            raise ValueError("Material identity already exists")

    if manufacturer_changed:
        catalogue.update_manufacturer(
            maker_id,
            name=values["manufacturer"],
            website=values.get("manufacturer_url"),
        )

    metadata_keys = (
        "product_name", "material", "sku", "color", "rgb_hex"
    )

    if any(
        before.get(key) != values.get(key)
        for key in metadata_keys
    ):
        catalogue.update_product(
            product_id,
            name=values["product_name"],
            material_family=values["material"],
            article_number=values.get("sku"),
            color_name=values.get("color"),
            rgb_hex=values.get("rgb_hex"),
        )

    changed = [
        key for key in sorted(MATERIAL_PROPERTY_FIELDS)
        if before.get(key) != values.get(key)
    ]

    if changed:
        cleared = [
            key for key in changed
            if key not in values
        ]

        properties = [
            Property(key, values[key])
            for key in changed
            if key in values
        ]

        catalogue.add_source(
            product_id,
            "manual",
            locator=MATERIAL_CORRECTION_LOCATOR,
            evidence=json.dumps(
                {"cleared": cleared},
                sort_keys=True,
            ),
            properties=properties,
        )



def printer_view(service, printer_id):
    printer = service.get_printer(printer_id)
    nozzles = service.list_nozzles(printer_id)

    revision = hashlib.sha256(
        json.dumps(
            {"printer": printer, "nozzles": nozzles},
            sort_keys=True,
            ensure_ascii=True,
        ).encode("utf-8")
    ).hexdigest()

    return {
        "printer": printer,
        "nozzles": nozzles,
        "revision": revision,
    }


def verify_printer_revision(service, form, printer_id):
    view = printer_view(service, printer_id)

    if not secrets.compare_digest(
        form.get("revision", ""),
        view["revision"],
    ):
        raise ValueError("Printer changed since opening")

    return view


def normalize_print_number(value):
    """Accept F001, F0001 or 1 for an existing label."""
    import re

    if not isinstance(value, str):
        raise ValueError("Missing label number")

    value = value.strip().upper()

    if not re.fullmatch(r"F?[0-9]{1,19}", value):
        raise ValueError("Invalid label number")

    return RollNumber(int(value.removeprefix("F")))


def existing_print_range(registry, start, end):
    first = normalize_print_number(start).serial
    last = normalize_print_number(end).serial

    if last < first or last - first + 1 > 1000:
        raise ValueError("Invalid label range")

    records = []
    missing = []

    for serial in range(first, last + 1):
        code = str(RollNumber(serial))

        try:
            records.append(registry.get_label(code))
        except LookupError:
            missing.append(code)

    return records, missing


def grams(micrograms):
    if micrograms is None:
        return "Unbekannt"

    return format(
        Decimal(micrograms) / Decimal(1000000),
        "f",
    ) + " g"


def default_research(data_dir, product):
    # The original research module uses POSIX locking.
    # Load it only on an explicit research request.
    path = Path(__file__).with_name(
        "research_legacy.py"
    )

    spec = importlib.util.spec_from_file_location(
        "_filament_research_runtime",
        path,
    )

    module = importlib.util.module_from_spec(spec)
    module.FILAMENT_DATA_DIR = data_dir
    spec.loader.exec_module(module)

    return module.complete(product)



# Permanent QR addresses never contain an ingress/session token.
HA_ORIGIN = "http://192.168.2.61:8123"
HA_SLUG = "local_filamentverwaltung"

PANEL_PATHS = (
    "/app/" + HA_SLUG,
    "/hassio/ingress/" + HA_SLUG,
    "/" + HA_SLUG,
)

SLOT_NAMES = {
    "ACE1": "ACE 2 Pro - Schacht 1",
    "ACE2": "ACE 2 Pro - Schacht 2",
    "ACE3": "ACE 2 Pro - Schacht 3",
    "ACE4": "ACE 2 Pro - Schacht 4",
    "EXT": "Kobra S1 - externe Rolle",
}

PENDING_SECONDS = 600


def qr_address(kind, value, panel=None):
    if panel is None:
        panel = PANEL_PATHS[0]

    if panel not in PANEL_PATHS:
        raise ValueError("Invalid HA panel")

    if kind == "roll":
        value = str(RollNumber.parse(value))
        key = "fm_roll"
    elif kind == "slot":
        if value not in SLOT_NAMES:
            raise ValueError("Invalid slot")
        key = "fm_slot"
    else:
        raise ValueError("Invalid QR type")

    return HA_ORIGIN + panel + "?" + urlencode({key: value})



def kobra_printer_id(connection):
    # Existing ACE hardware configuration takes precedence
    # over editable display names and model descriptions.
    configured = [
        row["printer_id"]
        for row in connection.execute(
            """
            SELECT DISTINCT printer_id
            FROM feeder_units
            WHERE name = 'ACE 2 Pro'
            """
        )
    ]

    if len(configured) > 1:
        raise ValueError("Ambiguous ACE configuration")

    if configured:
        return configured[0]

    candidates = [
        row["id"]
        for row in connection.execute(
            """
            SELECT id FROM printers
            WHERE name = 'Kobra S1'
               OR (
                   manufacturer = 'Anycubic'
                   AND model = 'Kobra S1'
               )
            ORDER BY id
            """
        )
    ]

    if len(candidates) > 1:
        raise ValueError("Ambiguous Kobra printer")

    return candidates[0] if candidates else None


def setup_kobra_slots(connection):
    # Explicit, idempotent setup. No automatic hardware access.
    with transaction(connection):
        printer_id = kobra_printer_id(connection)

        if printer_id is None:
            printer_id = connection.execute(
                """
                INSERT INTO printers(name, manufacturer, model)
                VALUES ('Kobra S1', 'Anycubic', 'Kobra S1')
                """
            ).lastrowid

        for name, count in (("ACE 2 Pro", 4), ("External", 1)):
            connection.execute(
                """
                INSERT OR IGNORE INTO feeder_units(printer_id, name, model)
                VALUES (?, ?, ?)
                """,
                (printer_id, name, name),
            )
            feeder = connection.execute(
                """
                SELECT id FROM feeder_units
                WHERE printer_id = ? AND name = ?
                """,
                (printer_id, name),
            ).fetchone()
            for number in range(1, count + 1):
                connection.execute(
                    """
                    INSERT OR IGNORE INTO feeder_slots(feeder_id, slot_number)
                    VALUES (?, ?)
                    """,
                    (feeder["id"], number),
                )


def list_kobra_slots(connection):
    result = []
    rows = connection.execute(
        """
        SELECT fs.id, fs.slot_number, f.name AS feeder_name,
               f.printer_id, s.roll_serial, s.id AS spool_id
        FROM feeder_slots fs
        JOIN feeder_units f ON f.id = fs.feeder_id
        JOIN printers p ON p.id = f.printer_id
        LEFT JOIN slot_assignments a
          ON a.slot_id = fs.id AND a.released_at IS NULL
        LEFT JOIN spools s ON s.id = a.spool_id
        WHERE p.id = ?
          AND f.name IN ('ACE 2 Pro', 'External')
        ORDER BY f.name, fs.slot_number
        """,
        (kobra_printer_id(connection),),
    )
    for row in rows:
        number = row["slot_number"]

        if row["feeder_name"] == "ACE 2 Pro" and 1 <= number <= 4:
            code = "ACE" + str(number)
        elif row["feeder_name"] == "External" and number == 1:
            code = "EXT"
        else:
            continue

        item = dict(row)
        item["code"] = code
        item["title"] = SLOT_NAMES[code]
        item["roll_number"] = (
            str(RollNumber(row["roll_serial"]))
            if row["roll_serial"] is not None
            else None
        )
        result.append(item)

    return result


def change_slot(service, roll_number, code, confirmed):
    if confirmed is not True:
        raise ValueError("Explicit confirmation required")

    connection = service.connection

    with transaction(connection):
        roll = service.get_roll(roll_number)
        if roll["status"] != "active":
            raise ValueError("Archived roll is locked")

        current = connection.execute(
            """
            SELECT slot_id FROM slot_assignments
            WHERE spool_id = ? AND released_at IS NULL
            """,
            (roll["id"],),
        ).fetchone()

        if not code:
            connection.execute(
                """
                UPDATE slot_assignments
                SET released_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE spool_id = ? AND released_at IS NULL
                """,
                (roll["id"],),
            )
            return

        targets = [
            item for item in list_kobra_slots(connection)
            if item["code"] == code
        ]
        if len(targets) != 1:
            raise ValueError("Unknown or unconfigured slot")

        target = targets[0]["id"]

        if current is not None and current["slot_id"] == target:
            return

        # Release both the previous occupant and previous roll position.
        # History and active roll status are preserved.
        connection.execute(
            """
            UPDATE slot_assignments
            SET released_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE released_at IS NULL
              AND (slot_id = ? OR spool_id = ?)
            """,
            (target, roll["id"]),
        )

        connection.execute(
            """
            INSERT INTO slot_assignments(slot_id, spool_id)
            VALUES (?, ?)
            """,
            (target, roll["id"]),
        )


def get_pending_slot():
    code = session.get("fm_pending_slot")
    stamp = session.get("fm_pending_time", 0)

    if (
        code in SLOT_NAMES
        and isinstance(stamp, (int, float))
        and 0 <= time.time() - stamp <= PENDING_SECONDS
    ):
        return code

    session.pop("fm_pending_slot", None)
    session.pop("fm_pending_time", None)
    return None


def create_app(
    data_dir,
    *,
    photo_provider=None,
    research_provider=None,
):
    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    db_path = data_dir / "filament.sqlite3"
    initialize_database(db_path)

    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)

    app.config.update(
        MAX_CONTENT_LENGTH=8_000_000,
        SESSION_COOKIE_NAME="filament_web_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
    )

    photo_provider = photo_provider or (
        lambda images: mv_photo_gemini(
            images,
            config_path=data_dir / "gemini.json",
        )
    )

    research_provider = research_provider or (
        lambda product: default_research(
            data_dir, product
        )
    )

    external_lock = threading.Lock()
    cache_lock = threading.Lock()
    cache = {}

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def check_csrf(value):
        expected = session.get("csrf")

        if (
            not expected
            or not isinstance(value, str)
            or not secrets.compare_digest(
                value, expected
            )
        ):
            abort(403)

    def remember(kind, values):
        with cache_lock:
            now = time.monotonic()

            for key in list(cache):
                if now - cache[key][0] > 1800:
                    cache.pop(key, None)

            if len(cache) >= 128:
                oldest = min(
                    cache,
                    key=lambda key: cache[key][0],
                )
                cache.pop(oldest, None)

            cache[(csrf(), kind)] = (
                now, values
            )

    def recalled(kind):
        with cache_lock:
            value = cache.get((csrf(), kind))

            if value and time.monotonic() - value[0] < 1800:
                return value[1]

            return {}

    def resolve_product(service, form, *, reuse=False):
        data = product_data(form)

        maker_name = data.get("manufacturer")
        product_name = data.get("product_name")
        material = data.get("material")

        if not all((
            maker_name,
            product_name,
            material,
        )):
            raise ValueError(
                "Product identity required"
            )

        makers = [
            item
            for item in (
                service.catalogue
                .list_manufacturers()
            )
            if normalized(item["name"]) ==
               normalized(maker_name)
        ]

        if len(makers) > 1:
            raise ValueError(
                "Ambiguous manufacturer"
            )

        if makers:
            maker = makers[0]["id"]
        else:
            maker = (
                service.catalogue
                .create_manufacturer(
                    maker_name,
                    website=data.get(
                        "manufacturer_url"
                    ),
                )
            )

        duplicates = [
            item
            for item in (
                service.catalogue.list_products(
                    manufacturer_id=maker
                )
            )
            if normalized(item["name"]) ==
               normalized(product_name)
            and normalized(
                item["material_family"]
            ) == normalized(material)
            and (
                item.get("article_number")
                or ""
            ) == (data.get("sku") or "")
            and (
                item.get("color_name") or ""
            ) == (data.get("color") or "")
        ]

        if len(duplicates) > 1:
            raise ValueError("Ambiguous material identity")
        if duplicates:
            if reuse:
                return duplicates[0]["id"]
            return None

        product = (
            service.catalogue.create_product(
                maker,
                product_name,
                material,
                article_number=data.get("sku"),
                color_name=data.get("color"),
                rgb_hex=optional(
                    form, "rgb_hex"
                ),
            )
        )

        excluded = {
            "manufacturer",
            "product_name",
            "material",
            "sku",
            "color",
        }

        photo_values = recalled("photo")
        research_values = recalled("research")

        manual_properties = []
        label_properties = []

        for key, value in data.items():
            if key in excluded:
                continue

            prop = Property(key, value)
            evidence = research_values.get(key)

            if (
                isinstance(evidence, dict)
                and evidence.get("value") == value
                and evidence.get("source_url")
                and evidence.get("evidence")
            ):
                service.catalogue.add_source(
                    product,
                    "research",
                    locator=evidence["source_url"],
                    evidence=evidence["evidence"],
                    properties=[prop],
                )

            elif photo_values.get(key) == value:
                label_properties.append(prop)

            else:
                manual_properties.append(prop)

        if label_properties:
            service.catalogue.add_source(
                product,
                "label",
                evidence=(
                    "User-reviewed label "
                    "recognition"
                ),
                properties=label_properties,
            )

        if manual_properties:
            service.catalogue.add_source(
                product,
                "manual",
                properties=manual_properties,
            )
        return product


    def clear_recognition_cache():
        with cache_lock:
            cache.pop((csrf(), "photo"), None)
            cache.pop((csrf(), "research"), None)

    def register_unified(service, form, product):
        diameter = number(form, "diameter_mm")
        diameter_um = None

        if diameter is not None:
            amount = Decimal(diameter) * 1000
            if amount != amount.to_integral_value():
                raise ValueError("Invalid diameter")
            diameter_um = int(amount)

        return service.register(
            product,
            roll_number=optional(form, "roll_number"),
            batch_code=optional(form, "batch_code"),
            nominal_net_weight_g=(
                number(form, "net_weight_g")
                or number(form, "nominal")
            ),
            gross_weight_g=number(form, "gross"),
            tare_weight_g=number(form, "tare"),
            initial_remaining_g=number(form, "remaining"),
            remaining_is_estimate=(
                form.get("estimated") == "yes"
            ),
            diameter_um=diameter_um,
            notes=optional(form, "notes"),
        )

    def parameter_values(form):
        return {
            "nozzle_temperature_c": number(form, "nozzle_temp"),
            "bed_temperature_c": number(form, "bed_temp"),
            "cooling_fan_percent": number(form, "fan"),
            "max_print_speed_mm_s": number(form, "speed"),
            "flow_percent": number(form, "flow_percent"),
            "retraction_mm": number(form, "retraction_mm"),
            "pressure_advance": number(form, "pressure_advance"),
            "max_volumetric_flow_mm3_s":
                number(form, "max_volumetric_flow_mm3_s"),
        }

    def save_calibration(service, form, code):
        if form.get("confirmed") != "yes":
            raise ValueError("Explicit confirmation required")

        printer, nozzle = map(
            int, form.get("scope", "").split(":")
        )

        supplied = {
            key: value
            for key, value in parameter_values(form).items()
            if value is not None
        }

        if not supplied:
            raise ValueError("No parameters supplied")

        kind = form.get("calibration_kind", "manual")

        required = {
            "manual": None,
            "heat_tower": "nozzle_temperature_c",
            "flow": "flow_percent",
            "retraction": "retraction_mm",
            "pressure_advance": "pressure_advance",
            "volumetric": "max_volumetric_flow_mm3_s",
        }

        if kind not in required:
            raise ValueError("Invalid calibration type")

        if required[kind] and required[kind] not in supplied:
            raise ValueError("Missing calibration result")

        performed = optional(form, "calibration_date")

        if performed:
            performed = date.fromisoformat(performed).isoformat()

        previous = service.get_confirmed_parameters(
            code, printer, nozzle
        )

        # A new calibration changes only the supplied values.
        # Values in other printer/nozzle scopes stay untouched.
        combined = {}

        if previous:
            combined.update({
                key: item["value"]
                for key, item in previous["parameters"].items()
            })

        combined.update(supplied)

        result = service.confirm_parameters(
            code, printer, nozzle, combined,
            confirmed_by=request.environ.get(
                "filament.confirmed_by", "local-web-user"
            ),
            confirmed=True,
        )

        note = "User-confirmed print parameters"

        if kind != "manual":
            note += "; user-reported calibration: " + kind

        # User-entered measurements are not independently
        # verified. Keep their origin manual, with a record
        # of the reported test and optional actual date.
        service.connection.execute(
            "UPDATE calibrations SET notes=?, "
            "calibration_date=? WHERE id=?",
            (note, performed, result["id"]),
        )

        return printer, nozzle


    class RegistrationValidationError(ValueError):
        def __init__(self, fields):
            super().__init__("Registration validation failed")
            self.fields = fields

    def validate_registration(service, form):
        import re
        from urllib.parse import urlsplit
        from filament_core.contracts import grams_to_micrograms
        from filament_core.roll_service import validated_parameters

        errors = {}

        def add(field, message):
            errors.setdefault(field, message)

        def value(field):
            return optional(form, field)

        for field in ("manufacturer", "product_name", "material"):
            if not value(field):
                add(field, "Bitte dieses Feld ausfüllen.")

        for field in sorted(TEXT_FIELDS):
            raw = value(field)
            if raw is None:
                continue

            try:
                cleaned = clean_product({field: raw})

                if "\\x00" in raw:
                    raise ValueError("Invalid text")

                if field.endswith("_url"):
                    if any(c.isspace() for c in raw):
                        raise ValueError("Invalid URL")
                    _ = urlsplit(cleaned[field]).port

            except (ValueError, TypeError, ArithmeticError):
                if field == "ean":
                    message = (
                        "EAN/GTIN muss eine gültige "
                        "Strichcodenummer mit Prüfziffer sein. "
                        "Falls unbekannt, Feld leer lassen."
                    )
                elif field == "manufacturer_url":
                    message = (
                        "Bitte eine Internetadresse wie "
                        "www.hersteller.de eingeben oder leer lassen. "
                        "https:// ist nicht erforderlich."
                    )
                elif field.endswith("_url"):
                    message = (
                        "Bitte eine gültige http- oder "
                        "https-Adresse eingeben oder leer lassen."
                    )
                else:
                    message = "Ungültige oder zu lange Textangabe."

                add(field, message)

        numeric = {}

        for field, limits in NUMBER_FIELDS.items():
            raw = number(form, field)

            if raw is None:
                continue

            try:
                result = clean_product({field: float(raw)})
                numeric[field] = result[field]

            except (ValueError, TypeError, ArithmeticError):
                low, high = limits
                add(
                    field,
                    "Bitte eine Zahl zwischen "
                    + str(low) + " und " + str(high)
                    + " ohne Einheit eingeben oder leer lassen.",
                )

        for low, high in (
            ("nozzle_min_c", "nozzle_max_c"),
            ("bed_min_c", "bed_max_c"),
        ):
            if low in numeric and high in numeric:
                if numeric[low] > numeric[high]:
                    add(high, "Maximum darf nicht unter Minimum liegen.")

        diameter = number(form, "diameter_mm")

        if diameter is not None and "diameter_mm" not in errors:
            try:
                amount = Decimal(diameter) * 1000

                if amount != amount.to_integral_value():
                    raise ValueError("Invalid diameter")

            except (ValueError, ArithmeticError):
                add("diameter_mm", "Maximal drei Nachkommastellen.")

        rgb = value("rgb_hex")

        if rgb and not re.fullmatch(r"#[0-9a-fA-F]{6}", rgb):
            add("rgb_hex", "Farbcode im Format #RRGGBB eingeben.")

        weights = {}

        for field in (
            "net_weight_g", "nominal", "remaining", "gross", "tare"
        ):
            raw = number(form, field)

            if raw is None:
                continue

            try:
                amount = grams_to_micrograms(raw)

                if field in ("net_weight_g", "nominal") and amount == 0:
                    raise ValueError("Invalid nominal weight")

                weights[field] = amount

            except (ValueError, TypeError, ArithmeticError):
                add(
                    field,
                    "Bitte ein gültiges Gewicht in Gramm "
                    "ohne Einheit eingeben oder leer lassen.",
                )

        if "gross" in weights and "tare" in weights:
            if weights["gross"] < weights["tare"]:
                add(
                    "gross",
                    "Gesamtgewicht darf nicht kleiner als Tara sein.",
                )

        if form.get("estimated") == "yes" and not value("remaining"):
            add(
                "remaining",
                "Bitte geschätzten Restbestand angeben "
                "oder das Häkchen entfernen.",
            )

        roll_number = value("roll_number")

        if roll_number:
            try:
                label = service.labels.get_label(roll_number)

                if label["status"] != "free":
                    raise ValueError("Label unavailable")

            except (ValueError, LookupError):
                add(
                    "roll_number",
                    "Dieses Etikett ist nicht frei. "
                    "Bitte freies Etikett auswählen.",
                )

        parameter_fields = {
            "nozzle_temperature_c": "nozzle_temp",
            "bed_temperature_c": "bed_temp",
            "cooling_fan_percent": "fan",
            "max_print_speed_mm_s": "speed",
            "flow_percent": "flow_percent",
            "retraction_mm": "retraction_mm",
            "pressure_advance": "pressure_advance",
            "max_volumetric_flow_mm3_s":
                "max_volumetric_flow_mm3_s",
        }

        supplied = {
            key: val
            for key, val in parameter_values(form).items()
            if val is not None
        }

        for key, val in supplied.items():
            try:
                validated_parameters({key: val})
            except (ValueError, TypeError, ArithmeticError):
                add(
                    parameter_fields[key],
                    "Ungültiger Druckparameter. "
                    "Bitte Zahl ohne Einheit eingeben.",
                )

        kind = form.get("calibration_kind", "manual")

        required = {
            "manual": None,
            "heat_tower": "nozzle_temperature_c",
            "flow": "flow_percent",
            "retraction": "retraction_mm",
            "pressure_advance": "pressure_advance",
            "volumetric": "max_volumetric_flow_mm3_s",
        }

        if kind not in required:
            add("calibration_kind", "Ungültige Kalibrierungsart.")

        elif required[kind] and required[kind] not in supplied:
            add(
                parameter_fields[required[kind]],
                "Bitte Ergebnis des ausgewählten Tests eingeben.",
            )

        if supplied or kind != "manual":
            try:
                printer, nozzle = map(
                    int, form.get("scope", "").split(":")
                )

                service._validate_scope(printer, nozzle)

            except (ValueError, LookupError, TypeError):
                add("scope", "Bitte Drucker und Düse auswählen.")

            if form.get("confirmed") != "yes":
                add(
                    "confirmed",
                    "Bitte die individuellen Druckparameter bestätigen.",
                )

        performed = value("calibration_date")

        if performed:
            try:
                date.fromisoformat(performed)
            except ValueError:
                add("calibration_date", "Bitte gültiges Datum eingeben.")

        if errors:
            raise RegistrationValidationError(errors)

    def show(message=None, field_errors=None):
        with open_database(db_path) as connection:
            service = RollService(connection)

            products = service.catalogue.list_products()
            manufacturers = (
                service.catalogue.list_manufacturers()
            )

            makers = {
                item["id"]: item["name"]
                for item in manufacturers
            }

            printers = service.list_printers()
            nozzles = []

            for printer in printers:
                for nozzle in service.list_nozzles(
                    printer["id"]
                ):
                    nozzles.append({
                        **nozzle,
                        "printer_name": printer["name"],
                    })

            selected = request.args.get("roll")
            scan_code = request.args.get("scan")
            submitted = {}

            if (
                request.method == "POST"
                and request.form.get("action") == "register_unified"
            ):
                submitted = request.form.to_dict()
                scan_code = None

                # Preserve a still-free QR number on validation
                # failure without trying to open an unknown one.
                candidate_code = submitted.get("roll_number")

                if candidate_code in {
                    item["roll_number"]
                    for item in service.labels.list_free_labels()
                }:
                    scan_code = candidate_code

            elif request.args.get("product", type=int):
                old_product = next(
                    (
                        item for item in products
                        if item["id"] ==
                           request.args.get("product", type=int)
                    ),
                    None,
                )
                if old_product:
                    submitted = dict(
                        material_view(
                            service, old_product["id"]
                        )["values"]
                    )
            scanned_free = None
            roll = None
            slots = list_kobra_slots(connection)

            scanned_slot = request.args.get("slot")

            if scanned_slot is not None:
                if scanned_slot not in {
                    item["code"] for item in slots
                }:
                    raise ValueError("Unknown or unconfigured slot")

                session["fm_pending_slot"] = scanned_slot
                session["fm_pending_time"] = time.time()

            pending_slot = get_pending_slot()

            if scan_code:
                label = service.labels.get_label(scan_code)
                if label["status"] == "free":
                    scanned_free = label["roll_number"]
                    selected = None
                else:
                    selected = label["roll_number"]

            if selected:
                roll = service.get_roll(selected)

            current_slot = next(
                (
                    item["code"] for item in slots
                    if roll and item["spool_id"] == roll["id"]
                ),
                None,
            )

            profile = None
            profiles = []
            active_scope = None

            if roll:
                for nozzle in nozzles:
                    item = service.get_confirmed_parameters(
                        roll["roll_number"],
                        nozzle["printer_id"],
                        nozzle["id"],
                    )

                    if item:
                        profiles.append({
                            "scope": str(nozzle["printer_id"])
                                + ":" + str(nozzle["id"]),
                            "title": nozzle["printer_name"]
                                + " - " + nozzle["name"],
                            "profile": item,
                        })

                if nozzles:
                    active_scope = (
                        str(nozzles[0]["printer_id"])
                        + ":" + str(nozzles[0]["id"])
                    )
                    profile = next(
                        (
                            item["profile"]
                            for item in profiles
                            if item["scope"] == active_scope
                        ),
                        None,
                    )


            if (
                roll
                and request.args.get("printer_id")
                and request.args.get("nozzle_id")
            ):
                profile = (
                    service.get_confirmed_parameters(
                        roll["roll_number"],
                        int(request.args["printer_id"]),
                        int(request.args["nozzle_id"]),
                    )
                )

            if (
                roll
                and request.args.get("printer_id")
                and request.args.get("nozzle_id")
            ):
                active_scope = (
                    request.args["printer_id"]
                    + ":" + request.args["nozzle_id"]
                )

            page_key = request.args.get(
                "page", "catalog"
            )

            if page_key not in (
                "catalog", "new", "printers", "labels", "roll", "material", "printer"
            ):
                raise ValueError("Unknown page")

            command = (
                request.form.get("action")
                if request.method == "POST"
                else None
            )

            if command == "material_edit":
                page_key = "material"
            elif command in ("printer_edit", "nozzle_rename"):
                page_key = "printer"
            elif command == "nozzle" and request.form.get(
                "printer_id", type=int
            ) in {item["id"] for item in printers}:
                page_key = "printer"
            elif roll:
                page_key = "roll"
            elif (
                scanned_free
                or request.args.get("product", type=int)
                or command in ("register_unified", "register", "product")
            ):
                page_key = "new"
            elif scanned_slot:
                page_key = "catalog"
            elif command in ("printer", "nozzle", "setup_slots"):
                page_key = "printers"
            elif command == "reserve":
                page_key = "labels"
            elif page_key == "roll":
                page_key = "catalog"

            printer_detail = None
            printer_edit = False
            printer_values = {}
            printer_slots = []

            if page_key == "printer":
                detail_id = (
                    request.form.get("printer_id", type=int)
                    if command in (
                        "printer_edit", "nozzle_rename", "nozzle"
                    )
                    else request.args.get("id", type=int)
                )

                if not detail_id:
                    raise ValueError("Printer ID missing")

                printer_detail = printer_view(
                    service, detail_id
                )

                printer_values = dict(
                    printer_detail["printer"]
                )

                printer_edit = (
                    command in (
                        "printer_edit", "nozzle_rename", "nozzle"
                    )
                    or request.args.get("edit") == "1"
                )

                if (
                    command == "printer_edit"
                    and request.form.get("revision")
                    == printer_detail["revision"]
                ):
                    for key in ("name", "manufacturer", "model"):
                        if key in request.form:
                            printer_values[key] = request.form[key]

                printer_slots = [
                    item for item in slots
                    if item["printer_id"] == detail_id
                ]

            material_detail = None
            material_edit = False
            material_values = {}
            material_rolls = []

            if page_key == "material":
                material_id = (
                    request.form.get("material_id", type=int)
                    if command == "material_edit"
                    else request.args.get("id", type=int)
                )

                if not material_id:
                    raise ValueError("Material ID missing")

                material_detail = material_view(
                    service, material_id
                )

                material_values = dict(
                    material_detail["values"]
                )

                material_edit = (
                    command == "material_edit"
                    or request.args.get("edit") == "1"
                )

                if (
                    command == "material_edit"
                    and request.form.get("revision")
                    == material_detail["revision"]
                ):
                    for key in (
                        TEXT_FIELDS | set(NUMBER_FIELDS) | {"rgb_hex"}
                    ):
                        if key in request.form:
                            material_values[key] = request.form[key]

                material_rolls = [
                    item
                    for item in service.list_rolls(
                        include_archived=True
                    )
                    if item["product_id"] == material_id
                ]

            search_text = request.args.get("q", "").strip()[:200]
            catalog_products = products

            if page_key == "catalog" and search_text:
                query = normalized(search_text)

                catalog_products = [
                    item for item in products
                    if query in normalized(
                        " ".join(
                            str(item.get(key) or "")
                            for key in (
                                "manufacturer_name",
                                "name",
                                "material_family",
                                "color_name",
                                "article_number",
                            )
                        )
                    )
                ]

            return page(
                "Filamentverwaltung",
                render_template_string(
                    TEMPLATE,
                    page_key=page_key,
                    printer_detail=printer_detail,
                    printer_edit=printer_edit,
                    printer_values=printer_values,
                    printer_slots=printer_slots,
                    material_detail=material_detail,
                    material_edit=material_edit,
                    material_values=material_values,
                    material_rolls=material_rolls,
                    catalog_products=catalog_products,
                    search_text=search_text,
                    csrf=csrf(),
                    message=message,
                    products=products,
                    makers=makers,
                    rolls=service.list_rolls(),
                    archived=[
                        item
                        for item in service.list_rolls(
                            include_archived=True
                        )
                        if item["status"] == "archived"
                    ],
                    free=service.labels.list_free_labels(),
                    selected_product=request.args.get(
                        "product", type=int
                    ),
                    labels=FIELD_LABELS,
                    roll=roll,
                    printers=printers,
                    nozzles=nozzles,
                    profile=profile,
                    profiles=profiles,
                    active_scope=active_scope,
                    submitted=submitted,
                    field_errors=field_errors or {},
                    slots=slots,
                    current_slot=current_slot,
                    pending_slot=pending_slot,
                    pending_title=SLOT_NAMES.get(pending_slot),
                    scanned_free=scanned_free,
                    slot_names=SLOT_NAMES,
                    grams=grams,
                ),
            )

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/")
    def index():
        try:
            return show()
        except (ValueError, LookupError):
            return page(
                "Filamentverwaltung",
                "<p>Eintrag nicht gefunden.</p>"
                "<a href='./'>Zurueck</a>",
            ), 404

    @app.post("/photo")
    def photo():
        check_csrf(
            request.headers.get("X-Filament-CSRF")
        )

        data = request.get_json()

        if not isinstance(data, dict):
            return jsonify(error="Ungueltige Anfrage"), 400

        images = data.get("images")

        if not isinstance(images, list) or not 1 <= len(images) <= 4:
            return jsonify(
                error="Ein bis vier Fotos erforderlich"
            ), 400

        if not external_lock.acquire(blocking=False):
            return jsonify(error="Bitte erneut versuchen"), 409

        try:
            cleaned = [
                mv_photo_clean(value)
                for value in images
            ]

            result = photo_provider(cleaned)

            if not isinstance(result, dict):
                raise ValueError("Invalid photo result")

            remember("photo", result)

            return jsonify(result=result)

        except ValueError:
            return jsonify(
                error="Bilddaten oder Erkennung ungueltig"
            ), 400

        except Exception:
            # Never include upstream errors, keys or image contents.
            return jsonify(
                error="Etikettenerkennung nicht verfuegbar"
            ), 503

        finally:
            external_lock.release()

    @app.post("/research")
    def research():
        check_csrf(
            request.headers.get("X-Filament-CSRF")
        )

        raw = request.get_json(silent=True)

        if not isinstance(raw, dict):
            return jsonify(
                error="Ungültige Rechercheanfrage."
            ), 400

        product = {}
        field_errors = {}

        for field in sorted(TEXT_FIELDS | set(NUMBER_FIELDS)):
            value = raw.get(field)

            if value is None:
                continue

            if isinstance(value, str) and not value.strip():
                continue

            try:
                if field in NUMBER_FIELDS:
                    if isinstance(value, str):
                        value = float(
                            value.strip().replace(",", ".")
                        )

                item = clean_product({field: value})
                product.update(item)

            except (ValueError, TypeError, ArithmeticError):
                if field == "ean":
                    message = (
                        "EAN/GTIN ungültig. "
                        "Für die Recherche nicht verwendet."
                    )
                elif field.endswith("_url"):
                    message = (
                        "Ungültige Internetadresse. "
                        "Für die Recherche nicht verwendet."
                    )
                elif field in NUMBER_FIELDS:
                    message = (
                        "Ungültiger Zahlenwert. "
                        "Bitte korrigieren oder leer lassen."
                    )
                else:
                    message = "Ungültige Textangabe."

                field_errors[field] = message

        for low, high in (
            ("nozzle_min_c", "nozzle_max_c"),
            ("bed_min_c", "bed_max_c"),
        ):
            if low in product and high in product:
                if product[low] > product[high]:
                    for field in (low, high):
                        product.pop(field, None)
                        field_errors[field] = (
                            "Minimum und Maximum widersprechen sich."
                        )

        sufficient_identity = (
            product.get("ean")
            or (
                product.get("manufacturer")
                and (
                    product.get("product_name")
                    or product.get("sku")
                )
            )
        )

        if not sufficient_identity:
            if not product.get("manufacturer"):
                field_errors.setdefault(
                    "manufacturer",
                    "Hersteller angeben oder gültige EAN verwenden."
                )

            if not (
                product.get("product_name")
                or product.get("sku")
            ):
                field_errors.setdefault(
                    "product_name",
                    "Produktname oder Artikelnummer angeben."
                )

            return jsonify(
                error=(
                    "Produkt nicht eindeutig identifiziert. "
                    "Hersteller und Produktname oder "
                    "eine gültige EAN angeben."
                ),
                field_errors=field_errors,
                code="RESEARCH_IDENTITY",
            ), 400

        if not external_lock.acquire(blocking=False):
            return jsonify(
                error="Recherche läuft bereits. Bitte erneut versuchen.",
                field_errors=field_errors,
                code="RESEARCH_BUSY",
            ), 409

        try:
            result = research_provider(product)

            if not isinstance(result, dict):
                raise ValueError("INVALID_RESULT")

            remember("research", result)

            return jsonify(
                result=result,
                field_errors=field_errors,
            )

        except Exception as error:
            # Expose only predefined diagnostic codes.
            # Never include credentials, raw provider
            # responses or user input in error messages.
            safe_codes = {
                "MONTHLY_LIMIT_REACHED": (
                    "Monatliches Recherchekontingent ausgeschöpft.",
                    429,
                ),
                "PRODUCT_LIMIT_REACHED": (
                    "Recherchekontingent für dieses Produkt ausgeschöpft.",
                    429,
                ),
                "PRODUCT_IDENTITY_INSUFFICIENT": (
                    "Der Rechercheanbieter benötigt genauere Produktangaben.",
                    400,
                ),
                "TAVILY_KEY_INVALID": (
                    "Suchdienst-Konfiguration prüfen.",
                    503,
                ),
                "GEMINI_KEY_MISSING": (
                    "Gemini-Konfiguration prüfen.",
                    503,
                ),
                "GEMINI_MODEL_INVALID": (
                    "Das konfigurierte Gemini-Modell ist ungültig.",
                    503,
                ),
                "TAVILY_REQUEST_FAILED": (
                    "Der Suchdienst konnte nicht antworten.",
                    503,
                ),
                "GEMINI_REQUEST_FAILED": (
                    "Der KI-Dienst konnte nicht antworten.",
                    503,
                ),
                "GEMINI_UNAVAILABLE": (
                    "Der KI-Dienst ist momentan nicht verfügbar.",
                    503,
                ),
                "NO_SEARCH_SOURCES": (
                    "Keine geeigneten Herstellerquellen gefunden.",
                    503,
                ),
                "INVALID_RESULT": (
                    "Ungültige Antwort des Rechercheanbieters.",
                    502,
                ),
                "INVALID_RESULT_FIELDS": (
                    "Die Rechercheantwort enthält ungültige Felder.",
                    502,
                ),
                "GEMINI_EMPTY_RESPONSE": (
                    "Der KI-Dienst lieferte keine auswertbare Antwort.",
                    502,
                ),
                "GEMINI_INCOMPLETE_RESPONSE": (
                    "Die Rechercheantwort war unvollständig.",
                    502,
                ),
            }

            code = str(error)

            if code not in safe_codes:
                code = "RESEARCH_PROVIDER_ERROR"
                message = (
                    "Herstellerrecherche fehlgeschlagen. "
                    "Konfiguration oder Dienstverfügbarkeit prüfen."
                )
                status = 503
            else:
                message, status = safe_codes[code]

            return jsonify(
                error=message,
                code=code,
                field_errors=field_errors,
            ), status

        finally:
            external_lock.release()

    @app.get("/labels")
    def labels():
        with open_database(db_path) as connection:
            service = RollService(connection)

            code = request.args.get("code")
            panel = request.args.get("panel", PANEL_PATHS[0])
            slot_labels = request.args.get("slots") == "1"
            start = request.args.get("from")
            end = request.args.get("to")
            range_requested = start is not None or end is not None

            if range_requested and (code or slot_labels):
                abort(400)

            if panel not in PANEL_PATHS:
                abort(400)

            try:
                if slot_labels:
                    records = [
                        {
                            "roll_number": item["title"],
                            "qr_payload": qr_address(
                                "slot", item["code"], panel
                            ),
                        }
                        for item in list_kobra_slots(connection)
                    ]
                elif range_requested:
                    try:
                        records, missing = existing_print_range(
                            service.labels, start, end
                        )
                    except (ValueError, TypeError):
                        return page(
                            "QR-Etiketten",
                            "<p>Ungültiger Etikettenbereich. "
                            "Bitte einen aufsteigenden Bereich "
                            "mit maximal 1000 Nummern eingeben.</p>"
                            "<a href='./?page=labels'>Zurück</a>",
                        ), 400

                    if missing:
                        return page(
                            "QR-Etiketten",
                            "<h1>Etiketten fehlen</h1>"
                            "<p>Diese Nummern sind nicht reserviert:</p>"
                            "<p>" + ", ".join(missing) + "</p>"
                            "<p>Es wurden keine neuen Nummern angelegt. "
                            "Der Druck wurde nicht gestartet.</p>"
                            "<a href='./?page=labels'>Zurück</a>",
                        ), 404

                elif code:
                    records = [
                        service.labels.get_label(code)
                    ]
                else:
                    records = (
                        service.labels.list_free_labels()
                    )
            except (ValueError, LookupError):
                abort(404)

            if not slot_labels:
                records = [
                    {
                        **row,
                        "qr_payload": qr_address(
                            "roll", row["roll_number"], panel
                        ),
                    }
                    for row in records
                ]

            if request.args.get("export") == "urls":
                return app.response_class(
                    "\n".join(row["qr_payload"] for row in records),
                    mimetype="text/plain",
                )

            if request.args.get("export") == "1":
                if slot_labels:
                    abort(400)
                text = service.labels.export_numbers(
                    row["roll_number"]
                    for row in records
                )
                return app.response_class(
                    text,
                    mimetype="text/plain",
                    headers={
                        "Content-Disposition":
                            'attachment; filename="filament-qr.txt"'
                    },
                )

            return page(
                "QR-Etiketten",
                render_template_string(
                    LABEL_TEMPLATE,
                    records=records,
                    qr_svg=qr_svg,
                    panel_paths=PANEL_PATHS,
                    panel_path=panel,
                ),
            )

    @app.post("/")
    def action():
        check_csrf(request.form.get("csrf"))
        form = request.form
        command = form.get("action")
        result_url = {
            "reserve": "./?page=labels",
            "printer": "./?page=printers",
            "nozzle": "./?page=printers",
            "setup_slots": "./?page=printers",
        }.get(command, "./")

        try:
            with open_database(db_path) as connection:
                service = RollService(connection)

                if command == "reserve":
                    service.labels.reserve(
                        int(form["count"])
                    )

                elif command == "material_edit":
                    material_id = request.form.get(
                        "material_id", type=int
                    )

                    if not material_id:
                        abort(404)

                    try:
                        service.catalogue.get_product(material_id)
                    except LookupError:
                        abort(404)

                    with registration_transaction(connection):
                        update_material(
                            service, form, material_id
                        )

                    result_url = (
                        "./?page=material&id=" + str(material_id)
                    )

                elif command == "product":
                    with registration_transaction(connection):
                        product = resolve_product(service, form)

                        if product is None:
                            return show(
                                "Material bereits vorhanden. "
                                "Bitte vorhandenes Material "
                                "auswaehlen."
                            ), 409

                        scan = optional(form, "scan_code")
                        result_url = "./?product=" + str(product)

                        if scan:
                            label = service.labels.get_label(scan)
                            if label["status"] == "free":
                                result_url += "&scan=" + label["roll_number"]

                    clear_recognition_cache()

                elif command == "register_unified":
                    with registration_transaction(connection):
                        validate_registration(service, form)
                        product = resolve_product(
                            service, form, reuse=True
                        )

                        row = register_unified(
                            service, form, product
                        )

                        values = parameter_values(form)

                        if any(v is not None for v in values.values()):
                            save_calibration(
                                service, form,
                                row["roll_number"],
                            )

                        result_url = "./?roll=" + row["roll_number"]

                    clear_recognition_cache()

                elif command == "calibration_result":
                    with registration_transaction(connection):
                        code = form["roll_number"]

                        printer, nozzle = save_calibration(
                            service, form, code
                        )

                    result_url = (
                        "./?roll=" + code
                        + "&printer_id=" + str(printer)
                        + "&nozzle_id=" + str(nozzle)
                    )

                elif command == "register":
                    diameter = number(form, "diameter_mm")
                    diameter_um = None

                    if diameter is not None:
                        amount = Decimal(diameter) * 1000

                        if amount != amount.to_integral_value():
                            raise ValueError("Invalid diameter")

                        diameter_um = int(amount)

                    row = service.register(
                        int(form["product_id"]),
                        roll_number=optional(
                            form, "roll_number"
                        ),
                        batch_code=optional(
                            form, "batch_code"
                        ),
                        nominal_net_weight_g=number(
                            form, "nominal"
                        ),
                        gross_weight_g=number(
                            form, "gross"
                        ),
                        tare_weight_g=number(
                            form, "tare"
                        ),
                        initial_remaining_g=number(
                            form, "remaining"
                        ),
                        remaining_is_estimate=(
                            form.get("estimated") == "yes"
                        ),
                        diameter_um=diameter_um,
                        notes=optional(form, "notes"),
                    )

                    result_url = (
                        "./?roll=" + row["roll_number"]
                    )

                elif command == "correct":
                    code = form["roll_number"]

                    service.correct_remaining(
                        code,
                        number(form, "remaining"),
                        estimated=(
                            form.get("estimated") == "yes"
                        ),
                    )

                    result_url = "./?roll=" + code

                elif command == "weigh":
                    code = form["roll_number"]

                    service.record_weighing(
                        code,
                        number(form, "gross"),
                        tare_weight_g=number(
                            form, "tare"
                        ),
                    )

                    result_url = "./?roll=" + code

                elif command == "metadata":
                    code = form["roll_number"]
                    row = service.get_roll(code)

                    service.update_metadata(
                        code,
                        batch_code=optional(
                            form, "batch_code"
                        ),
                        nominal_net_weight_g=(
                            None
                            if row["nominal_net_weight_ug"] is None
                            else Decimal(
                                row["nominal_net_weight_ug"]
                            ) / Decimal(1000000)
                        ),
                        diameter_um=row["diameter_um"],
                        notes=optional(form, "notes"),
                    )

                    result_url = "./?roll=" + code

                elif command == "setup_slots":
                    if form.get("confirmed") != "yes":
                        raise ValueError("Confirmation required")
                    setup_kobra_slots(connection)

                elif command == "assign_slot":
                    code = form["roll_number"]
                    change_slot(
                        service,
                        code,
                        form.get("slot_code", ""),
                        form.get("confirmed") == "yes",
                    )
                    session.pop("fm_pending_slot", None)
                    session.pop("fm_pending_time", None)
                    result_url = "./?roll=" + code

                elif command == "cancel_slot":
                    session.pop("fm_pending_slot", None)
                    session.pop("fm_pending_time", None)

                elif command == "archive":
                    code = form["roll_number"]

                    service.archive(
                        code,
                        confirmed=(
                            form.get("confirmed") == "yes"
                        ),
                    )

                elif command == "printer":
                    name = optional(form, "name")

                    if not name or any(
                        other["name"].casefold() == name.casefold()
                        for other in service.list_printers()
                    ):
                        raise ValueError("Invalid or duplicate printer")

                    printer_id = service.create_printer(
                        name,
                        manufacturer=optional(
                            form, "manufacturer"
                        ),
                        model=optional(form, "model"),
                    )

                    result_url = (
                        "./?page=printer&id=" + str(printer_id)
                    )

                elif command in ("printer_edit", "nozzle_rename"):
                    printer_id = form.get(
                        "printer_id", type=int
                    )

                    if printer_id not in {
                        item["id"] for item in service.list_printers()
                    }:
                        abort(404)

                    with registration_transaction(connection):
                        verify_printer_revision(
                            service, form, printer_id
                        )

                        if command == "printer_edit":
                            service.update_printer(
                                printer_id,
                                form.get("name", ""),
                                manufacturer=optional(
                                    form, "manufacturer"
                                ),
                                model=optional(form, "model"),
                            )
                        else:
                            # Physical nozzle identity cannot be
                            # changed through the rename action.
                            if (
                                "diameter_um" in form
                                or "nozzle_material" in form
                            ):
                                raise ValueError(
                                    "Create a new nozzle configuration"
                                )

                            nozzle_id = form.get(
                                "nozzle_id", type=int
                            )

                            service.rename_nozzle(
                                printer_id,
                                nozzle_id,
                                form.get("name", ""),
                            )

                    result_url = (
                        "./?page=printer&id=" + str(printer_id)
                    )

                elif command == "nozzle":
                    printer_id = form.get(
                        "printer_id", type=int
                    )

                    if printer_id not in {
                        item["id"] for item in service.list_printers()
                    }:
                        abort(404)

                    diameter = int(form.get("diameter_um", "0"))

                    if not 50 <= diameter <= 3000:
                        raise ValueError("Invalid nozzle diameter")

                    service.create_nozzle(
                        printer_id,
                        form.get("name", ""),
                        diameter,
                        nozzle_material=optional(
                            form, "nozzle_material"
                        ),
                    )

                    result_url = (
                        "./?page=printer&id=" + str(printer_id)
                    )

                elif command == "parameters":
                    code = form["roll_number"]
                    printer, nozzle = map(
                        int,
                        form["scope"].split(":"),
                    )

                    service.confirm_parameters(
                        code,
                        printer,
                        nozzle,
                        {
                            "nozzle_temperature_c":
                                number(form, "nozzle_temp"),
                            "bed_temperature_c":
                                number(form, "bed_temp"),
                            "cooling_fan_percent":
                                number(form, "fan"),
                            "max_print_speed_mm_s":
                                number(form, "speed"),
                        },
                        confirmed_by=request.environ.get(
                            "filament.confirmed_by",
                            "local-web-user",
                        ),
                        confirmed=(
                            form.get("confirmed") == "yes"
                        ),
                    )

                    result_url = (
                        "./?roll=" + code
                        + "&printer_id=" + str(printer)
                        + "&nozzle_id=" + str(nozzle)
                    )

                else:
                    abort(400)

            return redirect(result_url, code=303)

        except RegistrationValidationError as error:
            return show(
                "Bitte die markierten Felder korrigieren.",
                field_errors=error.fields,
            ), 400

        except (
            ValueError, TypeError, LookupError,
            ArithmeticError, sqlite3.IntegrityError,
        ):
            if command == "register_unified":
                return show(
                    "Speicherung abgebrochen. Keine Teilanlage erfolgt.",
                    field_errors={
                        "_form": (
                            "Die Eingaben konnten nicht eindeutig "
                            "gespeichert werden. Materialidentität, "
                            "Etikett und Druckparameter prüfen. "
                            "Fehlercode FM06-SAVE."
                        )
                    },
                ), 400

            if command in ("printer_edit", "nozzle_rename"):
                return show(
                    "Änderung konnte nicht gespeichert werden. "
                    "Bitte Namen, Zuordnung und zwischenzeitliche "
                    "Änderungen prüfen. "
                    "Düsendurchmesser und Düsenmaterial sind geschützt."
                ), 400

            if command == "material_edit":
                return show(
                    "Material konnte nicht gespeichert werden. "
                    "Bitte Angaben, gemeinsame Herstellerdaten "
                    "und zwischenzeitliche Änderungen prüfen. "
                    "Es wurde keine Teiländerung gespeichert."
                ), 400

            return show(
                "Eingaben konnten nicht gespeichert "
                "werden. Bitte Angaben pruefen."
            ), 400

    return app


TEMPLATE = '\n<style>\n.panel { max-width: 760px; }\n.field { display:block; margin:9px 0; }\n.field input, .field select, .field textarea {\n width:100%; padding:10px; font-size:16px;\n border:1px solid #bbb; border-radius:6px;\n}\nbutton { margin:6px 0; }\ndetails { margin:14px 0; }\nsummary { cursor:pointer; font-weight:bold; }\n.roll-card { border-bottom:1px solid #ddd; padding:10px 0; }\nsmall { color:#555; }\n#photo-status { white-space:pre-wrap; }\n.danger { color:#9d2525; }\n</style>\n\n\n{% macro product_field(key) %}\n<label class="field">{{ labels[key] }}\n<input name="{{ key }}"\nvalue="{{ submitted.get(key, \'\') }}"\n{% if key in [\'manufacturer\',\'product_name\',\'material\'] %}\nrequired{% endif %}>\n</label>\n{% endmacro %}\n\n{% macro parameter_fields(current=None) %}\n{% set p = current.parameters if current else {} %}\n{% for name,key,title in [\n(\'nozzle_temp\',\'nozzle_temperature_c\',\'Düsentemperatur (°C)\'),\n(\'bed_temp\',\'bed_temperature_c\',\'Druckbett (°C)\'),\n(\'fan\',\'cooling_fan_percent\',\'Lüfterleistung (%)\'),\n(\'speed\',\'max_print_speed_mm_s\',\'Druckgeschwindigkeit (mm/s)\'),\n(\'flow_percent\',\'flow_percent\',\'Flow (%)\'),\n(\'retraction_mm\',\'retraction_mm\',\'Retraction (mm)\'),\n(\'pressure_advance\',\'pressure_advance\',\'Pressure Advance\'),\n(\'max_volumetric_flow_mm3_s\',\'max_volumetric_flow_mm3_s\',\'Maximaler Volumenstrom (mm³/s)\')\n] %}\n<label class="field">{{ title }}\n<input name="{{ name }}" inputmode="decimal"\nvalue="{{ submitted.get(name, p[key].value if key in p else \'\') }}">\n</label>\n{% endfor %}\n<label class="field">Art der Kalibrierung\n<select name="calibration_kind">\n{% for code,title in [\n(\'manual\',\'Manuelle Festlegung\'),\n(\'heat_tower\',\'Heat Tower\'),\n(\'flow\',\'Flow-Test\'),\n(\'retraction\',\'Retraction-Test\'),\n(\'pressure_advance\',\'Pressure Advance\'),\n(\'volumetric\',\'Maximaler Volumenstrom\')\n] %}\n<option value="{{ code }}"\n{% if submitted.get(\'calibration_kind\') == code %}selected{% endif %}>\n{{ title }}</option>\n{% endfor %}\n</select>\n</label>\n<label class="field">Datum des Kalibrierungsdrucks (optional)\n<input type="date" name="calibration_date"\nvalue="{{ submitted.get(\'calibration_date\',\'\') }}"></label>\n<label>\n<input type="checkbox" name="confirmed" value="yes"\n{% if submitted.get(\'confirmed\') == \'yes\' %}checked{% endif %}>\nIch bestätige die angegebenen Druckparameter.\n</label>\n{% endmacro %}\n\n{% macro calibration_help() %}\n<details>\n<summary>Kalibrierungsdrucke</summary>\n<p>Alle Kalibrierungen sind freiwillig. Bereits gedruckte\nTests können hier nachgetragen werden.</p>\n<details><summary>Heat Tower</summary>\n<p>Temperaturturm im Slicer vorbereiten, Temperaturbereich\ndes Materials verwenden, drucken und die beste Stufe\nvisuell auswählen. Ergebnis als Düsentemperatur eintragen.</p>\n</details>\n<details><summary>Flow-Test</summary>\n<p>Flow-Kalibrierung im Slicer durchführen und den besten\nMaterialfluss in Prozent eintragen.</p></details>\n<details><summary>Retraction-Test</summary>\n<p>Rückzugstest im Slicer durchführen. Den besten\nRückzugsabstand in Millimetern eintragen.</p></details>\n<details><summary>Pressure Advance</summary>\n<p>Nur bei unterstützter Firmware kalibrieren.\nDen ermittelten Wert eintragen.</p></details>\n<details><summary>Maximaler Volumenstrom</summary>\n<p>Volumenstromtest im Slicer durchführen und den\nermittelten geeigneten Wert in mm³/s eintragen.</p></details>\n<p>Automatische Druckübermittlung ist noch nicht verfügbar.</p>\n</details>\n{% endmacro %}\n\n<nav id="main-navigation" class="panel"\nstyle="display:flex;flex-wrap:wrap;gap:8px"\naria-label="Filamentverwaltung Navigation">\n{% for key,title in [\n(\'catalog\',\'Materialkatalog\'),\n(\'new\',\'Neue Rolle erfassen\'),\n(\'printers\',\'Drucker\'),\n(\'labels\',\'QR-Etiketten\')\n] %}\n<a href="./?page={{ key }}"\n{% if page_key == key or\n(key == \'catalog\' and page_key in [\'roll\',\'material\']) or\n(key == \'printers\' and page_key == \'printer\') %}\naria-current="page"\nstyle="font-weight:bold;text-decoration:underline"\n{% endif %}>{{ title }}</a>\n{% endfor %}\n</nav>\n<div id="fm-global-notices">\n{% if pending_slot %}\n<div class="notice" id="pending-slot">\n<strong>Einlegen: {{ pending_title }}</strong>\n<p>Jetzt Rollen-QR-Code mit derselben Smartphone-Kamera\nscannen und im selben Browser öffnen.\nDie Auswahl gilt zehn Minuten.</p>\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="cancel_slot">\n<button>Schachtauswahl abbrechen</button>\n</form>\n</div>\n{% endif %}\n{% if message %}\n<p class="notice">{{ message }}</p>\n{% endif %}\n</div>\n\n{% if page_key == \'catalog\' %}\n<section class="panel" id="material-catalog">\n<h1>Materialkatalog</h1>\n\n<form method="get" action="./">\n<input type="hidden" name="page" value="catalog">\n<label class="field">Material suchen\n<input name="q" value="{{ search_text }}"\nplaceholder="Hersteller, Material, Farbe oder Artikelnummer">\n</label>\n<button>Suchen</button>\n{% if search_text %}\n<a href="./?page=catalog">Suche zurücksetzen</a>\n{% endif %}\n</form>\n\n{% for item in catalog_products %}\n<div class="roll-card">\n<a href="./?page=material&amp;id={{ item.id }}"\nstyle="display:block">\n<strong>{{ makers.get(item.manufacturer_id, \'\') }}\n{{ item.name }}</strong>\n<div>{{ item.material_family }} –\n{{ item.color_name or \'Farbe unbekannt\' }}</div>\n{% if item.rgb_hex %}\n<span style="display:inline-block;width:18px;height:18px;\nborder:1px solid #888;border-radius:50%;\nbackground:{{ item.rgb_hex }}"></span>\n{% endif %}\n<div>\n{{ rolls|selectattr(\'product_id\',\'equalto\',item.id)|list|length }}\naktive Rollen\n</div>\n</a>\n<a href="./?page=new&amp;product={{ item.id }}">\nNeue Rolle dieses Materials erfassen\n</a>\n</div>\n{% else %}\n<p>{% if search_text %}\nKeine passenden Materialien gefunden.\n{% else %}\nNoch keine Materialien erfasst.\n{% endif %}</p>\n{% endfor %}\n</section>\n\n<section class="panel" id="inventory">\n<h2>Rollenbestand</h2>\n\n<form method="get" action="./">\n<label class="field">Rollennummer direkt öffnen\n<input name="scan" placeholder="F0001" required>\n</label>\n<button>Rolle öffnen</button>\n</form>\n<a href="./">Rollenübersicht</a>\n\n\n<h2>Aktive Rollen ({{ rolls|length }})</h2>\n\n{% for item in rolls %}\n<div class="roll-card">\n<a href="./?roll={{ item.roll_number }}">\n<strong>{{ item.roll_number }}</strong>\n{{ item.manufacturer_name }}\n{{ item.product_name }}\n{{ item.color_name or \'\' }}\n</a>\n<div>Restbestand: {{ grams(item.remaining_weight_ug) }}</div>\n</div>\n{% else %}\n<p>Noch keine Rollen erfasst.</p>\n{% endfor %}\n\n<details id="archived-rolls">\n<summary>Archivierte Rollen ({{ archived|length }})</summary>\n{% for item in archived %}\n<p>\n<a href="./?roll={{ item.roll_number }}">\n{{ item.roll_number }} – {{ item.product_name }}\n</a>\n</p>\n{% endfor %}\n</details>\n</section>\n{% endif %}\n\n\n{% if page_key == \'material\' and material_detail %}\n<section class="panel" id="material-detail">\n<p><a href="./?page=catalog">Zurück zum Materialkatalog</a></p>\n\n<h1>{{ material_detail.product.manufacturer_name }}\n{{ material_detail.product.name }}</h1>\n\n{% if material_edit %}\n\n<h2>Material bearbeiten</h2>\n\n<form method="post" id="material-edit-form">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="material_edit">\n<input type="hidden" name="material_id"\nvalue="{{ material_detail.product.id }}">\n<input type="hidden" name="revision"\nvalue="{{ material_detail.revision }}">\n\n{% for key,title in labels.items() %}\n<label class="field">{{ title }}\n<input name="{{ key }}"\nvalue="{{ material_values.get(key,\'\') }}"\n{% if key in [\'manufacturer\',\'product_name\',\'material\'] %}\nrequired{% endif %}>\n</label>\n{% if key in material_detail.conflicts %}\n<p class="notice">Widersprüchliche Quellen.\nBitte den zutreffenden Wert ausdrücklich eingeben.</p>\n{% endif %}\n{% endfor %}\n\n<label class="field">RGB-Farbe (#RRGGBB)\n<input name="rgb_hex" value="{{ material_values.get(\'rgb_hex\',\'\') }}">\n</label>\n\n<label>\n<input type="checkbox" name="confirm_manufacturer" value="yes">\nFalls Herstellername oder Herstellerseite geändert wurden:\nÄnderung für alle Materialien dieses Herstellers bestätigen.\n</label>\n\n<p>Leere freiwillige Felder bleiben unbekannt.\nFrühere Quellen bleiben als Nachweise erhalten.</p>\n\n<button>Speichern</button>\n<a href="./?page=material&amp;id={{ material_detail.product.id }}">\nAbbrechen\n</a>\n</form>\n\n{% else %}\n\n<p>\n<a id="material-edit-button"\nhref="./?page=material&amp;id={{ material_detail.product.id }}&amp;edit=1">\nBearbeiten\n</a>\n</p>\n\n<h2>Materialangaben</h2>\n\n{% for key,title in labels.items() %}\n<div style="padding:6px 0;border-bottom:1px solid #8884">\n<strong>{{ title }}</strong><br>\n{% if key in material_detail.conflicts %}\nWidersprüchliche Angaben – bitte prüfen\n{% elif key in material_values %}\n{% if key in [\'manufacturer_url\',\'datasheet_url\'] %}\n{{ material_values[key] }}\n{% else %}\n{{ material_values[key] }}\n{% endif %}\n{% else %}\nNicht angegeben\n{% endif %}\n</div>\n{% endfor %}\n\n<div style="padding:6px 0">\n<strong>RGB-Farbe</strong><br>\n{{ material_values.get(\'rgb_hex\',\'Nicht angegeben\') }}\n</div>\n\n<details>\n<summary>Quellen und frühere Angaben</summary>\n{% for item in material_detail.properties %}\n<p>\n{{ labels.get(item.property_key,item.property_key) }}:\n{% if item.number_value is not none %}\n{{ item.number_value }}\n{% else %}\n{{ item.text_value }}\n{% endif %}\n{{ item.unit or \'\' }}\n({{ item.source_kind }})\n{% if item.locator %}\n<br>{{ item.locator }}\n{% endif %}\n</p>\n{% else %}\n<p>Keine zusätzlichen Quellen gespeichert.</p>\n{% endfor %}\n</details>\n\n{% endif %}\n</section>\n\n<section class="panel" id="material-rolls">\n<h2>Zugehörige Rollen</h2>\n\n{% for item in material_rolls %}\n<div class="roll-card">\n<a href="./?roll={{ item.roll_number }}">\n<strong>{{ item.roll_number }}</strong>\n</a>\n<div>\n{{ \'Aktiv\' if item.status == \'active\' else \'Archiviert\' }}\n– {{ grams(item.remaining_weight_ug) }}\n</div>\n</div>\n{% else %}\n<p>Keine Rollen vorhanden.</p>\n{% endfor %}\n\n<a href="./?page=new&amp;product={{ material_detail.product.id }}">\nWeitere Rolle dieses Materials erfassen\n</a>\n</section>\n{% endif %}\n\n{% if roll and page_key == \'roll\' %}\n<section class="panel">\n<p><a href="./?page=catalog">Zurück zum Materialkatalog</a></p>\n<h2 id="roll-detail">{{ roll.roll_number }} – {{ roll.product_name }}</h2>\n<p>{{ roll.manufacturer_name }} / {{ roll.color_name or \'\' }}</p>\n<p>Status: {{ \'Aktiv\' if roll.status == \'active\' else \'Archiviert\' }}</p>\n<p>Restbestand: {{ grams(roll.remaining_weight_ug) }}</p>\n<p>Gesamtgewicht: {{ grams(roll.gross_weight_ug) }}</p>\n<p>Tara: {{ grams(roll.tare_weight_ug) }}</p>\n\n<a href="./labels?code={{ roll.roll_number }}">QR-Etikett nachdrucken</a>\n\n{% if roll.status == \'active\' %}\n\n{% macro hidden(action) %}\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="{{ action }}">\n<input type="hidden" name="roll_number" value="{{ roll.roll_number }}">\n{% endmacro %}\n\n<details open>\n<summary>Einlegeposition</summary>\n{% if slots %}\n<p>Aktuell:\n{{ slot_names.get(current_slot, \'Nicht eingelegt\') }}</p>\n<form method="post">\n{{ hidden(\'assign_slot\') }}\n<label class="field">Schacht auswählen\n<select name="slot_code">\n<option value="">Nicht eingelegt / ausbauen</option>\n{% for item in slots %}\n<option value="{{ item.code }}"\n{% if item.code == (pending_slot or current_slot) %}\nselected{% endif %}>\n{{ item.title }} -\n{{ item.roll_number or \'frei\' }}\n</option>\n{% endfor %}\n</select>\n</label>\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nIch bestätige das Einlegen, Wechseln oder Ausbauen.\nEine bisherige Zuordnung wird dabei beendet.\n</label>\n<button>Zuordnung speichern</button>\n</form>\n{% else %}\n<p>Zuerst Kobra S1 und ACE-Schächte einrichten.</p>\n{% endif %}\n</details>\n\n<details>\n<summary>Restbestand korrigieren</summary>\n<form method="post">\n{{ hidden(\'correct\') }}\n<label class="field">Restbestand (g)\n<input name="remaining" inputmode="decimal" required></label>\n<label><input type="checkbox" name="estimated" value="yes">\nGeschätzt</label>\n<button>Speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Rolle wiegen</summary>\n<form method="post">\n{{ hidden(\'weigh\') }}\n<label class="field">Gesamtgewicht (g)\n<input name="gross" inputmode="decimal" required></label>\n<label class="field">Tara (g)\n<input name="tare" inputmode="decimal"></label>\n<p>Die Wägung ändert den gebuchten Restbestand nicht automatisch.</p>\n<button>Wägung speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Chargennummer und Notizen bearbeiten</summary>\n<form method="post">\n{{ hidden(\'metadata\') }}\n<label class="field">Charge\n<input name="batch_code" value="{{ roll.batch_code or \'\' }}"></label>\n<label class="field">Notizen\n<textarea name="notes">{{ roll.notes or \'\' }}</textarea></label>\n<button>Speichern</button>\n</form>\n</details>\n\n\n<details open>\n<summary>Druckparameter und Kalibrierung</summary>\n{% if nozzles %}\n<p>Drucker und Düse auswählen:</p>\n{% for nozzle in nozzles %}\n<p><a href="./?roll={{ roll.roll_number }}&printer_id={{ nozzle.printer_id }}&nozzle_id={{ nozzle.id }}#roll-detail">\n{{ nozzle.printer_name }} – {{ nozzle.name }}</a>\n{% if active_scope == (nozzle.printer_id|string + \':\' + nozzle.id|string) %}\n<strong> (ausgewählt)</strong>{% endif %}</p>\n{% endfor %}\n\n{% if profile %}\n<p>Bestätigter Parametersatz für diese Kombination.</p>\n{% if profile.calibration_date %}\n<p>Kalibrierungsdatum: {{ profile.calibration_date }}</p>\n{% endif %}\n{% else %}\n<p>Noch keine bestätigten Parameter für diese Kombination.</p>\n{% endif %}\n\n<form method="post">\n{{ hidden(\'calibration_result\') }}\n<input type="hidden" name="scope" value="{{ active_scope }}">\n{{ parameter_fields(profile) }}\n<button>Parameter / Ergebnis speichern</button>\n</form>\n\n{% for item in profiles if item.scope != active_scope %}\n<details>\n<summary>Vorschlag aus {{ item.title }} – nicht bestätigt für diesen Drucker</summary>\n{% for key,value in item.profile.parameters.items() %}\n<p>{{ key }}: {{ value.value }} {{ value.unit }}</p>\n{% endfor %}\n</details>\n{% endfor %}\n{% else %}\n<p>Zuerst Drucker und Düse unter Verwaltung anlegen.</p>\n{% endif %}\n\n{{ calibration_help() }}\n</details>\n\n<details>\n<summary class="danger">Rolle archivieren</summary>\n<form method="post">\n{{ hidden(\'archive\') }}\n<p>Archivierte Rollen gelten als verbraucht.\nEine Reaktivierung ist nicht möglich.</p>\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nRolle endgültig archivieren\n</label>\n<button>Archivieren</button>\n</form>\n</details>\n{% endif %}\n</section>\n{% endif %}\n\n\n{% if page_key == \'new\' %}\n<section class="panel">\n<h2 id="new-roll">Neue Rolle erfassen</h2>\n\n{% if scanned_free %}\n<p class="notice">\nQR-Etikett {{ scanned_free }} ist frei.\nDie Rollennummer ist vorausgewählt.\n</p>\n{% endif %}\n<p>Bis zu vier Fotos derselben Rolle gemeinsam auswerten.</p>\n\n<label class="field">Kamera\n<input id="mv-camera" type="file" accept="image/*"\ncapture="environment"></label>\n\n<label class="field">Galerie\n<input id="mv-gallery" type="file" accept="image/*" multiple></label>\n\n<p id="photo-count">0 Fotos ausgewählt</p><div id="photo-previews" style="display:flex;flex-wrap:wrap;gap:8px"></div>\n\n<button type="button" id="photo-read">Etikett erkennen</button>\n<button type="button" id="photo-clear">Fotos entfernen</button>\n\n<p id="photo-status" role="status"></p>\n\n\n\n<form method="post" id="product-form">\n\n{% if field_errors %}\n<div id="registration-errors" role="alert"\n style="border:2px solid #b42318;border-radius:8px;\n padding:12px;background:#fff0ee;color:#8f1717">\n<strong>Die Rolle wurde nicht gespeichert.</strong>\n<p>Bitte folgende Angaben korrigieren:</p>\n<ul>\n{% for field,error in field_errors.items() %}\n<li data-error-field="{{ field }}">\n<strong>{{ labels.get(field, {\n\'remaining\':\'Restbestand\',\n\'gross\':\'Gesamtgewicht\',\n\'tare\':\'Tara\',\n\'roll_number\':\'Rollennummer\',\n\'scope\':\'Drucker und Düse\',\n\'confirmed\':\'Bestätigung\',\n\'nozzle_temp\':\'Düsentemperatur\',\n\'bed_temp\':\'Betttemperatur\',\n\'rgb_hex\':\'RGB-Farbe\',\n\'flow_percent\':\'Flow\',\n\'retraction_mm\':\'Retraction\',\n\'pressure_advance\':\'Pressure Advance\',\n\'max_volumetric_flow_mm3_s\':\'Volumenstrom\',\n\'fan\':\'Lüfterleistung\',\n\'speed\':\'Druckgeschwindigkeit\',\n\'calibration_kind\':\'Kalibrierungsart\',\n\'calibration_date\':\'Kalibrierungsdatum\',\n\'_form\':\'Speicherung\'\n}.get(field,field)) }}:</strong>\n{{ error }}\n</li>\n{% endfor %}\n</ul>\n<p>Die bereits eingegebenen Angaben bleiben erhalten.</p>\n</div>\n{% endif %}\n\n<div id="native-registration-error"\n role="alert" style="color:#b42318"></div>\n\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="register_unified">\n\n<label class="field">Rollennummer\n<select name="roll_number">\n<option value="">Neue Nummer automatisch vergeben</option>\n{% for item in free %}\n<option value="{{ item.roll_number }}"\n{% if item.roll_number == scanned_free %}selected{% endif %}>\n{{ item.roll_number }}\n</option>\n{% endfor %}\n</select>\n</label>\n\n<h3>Materialangaben</h3>\n\n{% for key in [\'manufacturer\',\'material\',\'product_name\',\'color\',\'material_variant\',\'diameter_mm\'] %}\n{{ product_field(key) }}\n{% endfor %}\n\n<details>\n<summary>Weitere Herstellerangaben</summary>\n{% for key in labels\nif key not in [\'manufacturer\',\'material\',\'product_name\',\'color\',\'material_variant\',\'diameter_mm\',\'net_weight_g\',\'empty_spool_weight_g\'] %}\n{{ product_field(key) }}\n{% endfor %}\n\n<label class="field">RGB-Farbe, optional (#RRGGBB)\n<input name="rgb_hex" value="{{ submitted.get(\'rgb_hex\',\'\') }}">\n</label>\n</details>\n\n<button type="button" id="research-button">\nFehlende Angaben recherchieren\n</button>\n<p id="research-status" role="status"></p>\n\n<p>Erkannte Daten bitte kontrollieren. Ein passendes\nvorhandenes Material wird automatisch wiederverwendet.</p>\n\n<details {% if submitted.get(\'scope\') %}open{% endif %}>\n<summary>Individuelle Druckparameter (optional)</summary>\n{% if nozzles %}\n<label class="field">Drucker und Düse\n<select name="scope">\n<option value="">Keine Parameter erfassen</option>\n{% for nozzle in nozzles %}\n{% set code = nozzle.printer_id|string + \':\' + nozzle.id|string %}\n<option value="{{ code }}"\n{% if submitted.get(\'scope\') == code %}selected{% endif %}>\n{{ nozzle.printer_name }} – {{ nozzle.name }}\n</option>\n{% endfor %}\n</select>\n</label>\n{{ parameter_fields() }}\n{% else %}\n<p>Nach dem Speichern der Rolle können Drucker und\nDüsen unter Verwaltung eingerichtet werden.</p>\n{% endif %}\n</details>\n\n{{ calibration_help() }}\n\n<h3>Zusätzliche Rollenangaben (optional)</h3>\n\n<label class="field">Charge\n<input name="batch_code" value="{{ submitted.get(\'batch_code\',\'\') }}">\n</label>\n\n<label class="field">Neugewicht (g)\n<input name="net_weight_g" inputmode="decimal"\nvalue="{{ submitted.get(\'net_weight_g\',\'\') }}">\n</label>\n\n<label class="field">Restbestand (g)\n<input name="remaining" inputmode="decimal"\nvalue="{{ submitted.get(\'remaining\',\'\') }}">\n</label>\n\n<label>\n<input type="checkbox" name="estimated" value="yes"\n{% if submitted.get(\'estimated\') == \'yes\' %}checked{% endif %}>\nRestbestand geschätzt\n</label>\n\n<details>\n<summary>Optionale Wägung</summary>\n<label class="field">Gewogenes Gesamtgewicht (g)\n<input name="gross" inputmode="decimal"\nvalue="{{ submitted.get(\'gross\',\'\') }}">\n</label>\n\n<label class="field">Tara dieser Rolle (g)\n<input name="tare" inputmode="decimal"\nvalue="{{ submitted.get(\'tare\',\'\') }}">\n</label>\n\n<label class="field">Tara laut Hersteller (g)\n<input name="empty_spool_weight_g" inputmode="decimal"\nvalue="{{ submitted.get(\'empty_spool_weight_g\',\'\') }}">\n</label>\n<p>Herstellerangaben zur Tara sind nicht automatisch\neine bestätigte Wägung dieser Rolle.</p>\n</details>\n\n<label class="field">Notizen\n<textarea name="notes">{{ submitted.get(\'notes\',\'\') }}</textarea>\n</label>\n\n<p>Alle Gewichte und Kalibrierungen sind freiwillig.</p>\n<button>Rolle speichern</button>\n</form>\n</section>\n{% endif %}\n\n{% if page_key == \'printers\' %}\n<section class="panel" id="printer-list">\n<h1>Drucker</h1>\n{% for printer in printers %}\n<div class="roll-card">\n<a href="./?page=printer&amp;id={{ printer.id }}"\nstyle="display:block">\n<strong>{{ printer.name }}</strong>\n<div>{{ printer.manufacturer or \'\' }}\n{{ printer.model or \'\' }}</div>\n</a>\n{% for nozzle in nozzles %}\n{% if nozzle.printer_id == printer.id %}\n<p>{{ nozzle.name }}</p>\n{% endif %}\n{% endfor %}\n</div>\n{% else %}\n<p>Noch keine Drucker eingerichtet.</p>\n{% endfor %}\n</section>\n\n{% if not slots %}\n<section class="panel">\n<h2>Kobra S1 / ACE 2 Pro einrichten</h2>\n<form method="post" action="./">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="setup_slots">\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nVier ACE-Schächte und externe Rolle einrichten.\n</label>\n<button>Schächte einrichten</button>\n</form>\n</section>\n{% endif %}\n{% endif %}\n\n{% if page_key == \'printer\' and printer_detail %}\n{% set p = printer_detail.printer %}\n<section class="panel" id="printer-detail">\n<p><a href="./?page=printers">Zurück zur Druckerliste</a></p>\n<h1>{{ p.name }}</h1>\n\n{% if printer_edit %}\n<h2>Drucker bearbeiten</h2>\n\n<form method="post" action="./" id="printer-edit-form">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="printer_edit">\n<input type="hidden" name="printer_id" value="{{ p.id }}">\n<input type="hidden" name="revision" value="{{ printer_detail.revision }}">\n\n{% for key,title in [\n(\'name\',\'Druckername\'),\n(\'manufacturer\',\'Hersteller\'),\n(\'model\',\'Modell\')\n] %}\n<label class="field">{{ title }}\n<input name="{{ key }}"\nvalue="{{ printer_values.get(key) or \'\' }}"\nmaxlength="500" {% if key == \'name\' %}required{% endif %}>\n</label>\n{% endfor %}\n\n<button>Speichern</button>\n<a href="./?page=printer&amp;id={{ p.id }}">Abbrechen</a>\n</form>\n\n{% else %}\n\n<p><a id="printer-edit-button"\nhref="./?page=printer&amp;id={{ p.id }}&amp;edit=1">\nBearbeiten\n</a></p>\n\n<p><strong>Hersteller:</strong>\n{{ p.manufacturer or \'Nicht angegeben\' }}</p>\n<p><strong>Modell:</strong>\n{{ p.model or \'Nicht angegeben\' }}</p>\n<p><strong>Integration:</strong>\n{{ p.integration_kind }}</p>\n\n{% endif %}\n</section>\n\n<section class="panel" id="printer-nozzles">\n<h2>Düsenkonfigurationen</h2>\n\n{% for item in printer_detail.nozzles %}\n<div class="roll-card">\n<strong>{{ item.name }}</strong>\n<p>Durchmesser: {{ item.diameter_um / 1000 }} mm</p>\n<p>Material: {{ item.nozzle_material or \'Nicht angegeben\' }}</p>\n\n{% if printer_edit %}\n<form method="post" action="./">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="nozzle_rename">\n<input type="hidden" name="printer_id" value="{{ p.id }}">\n<input type="hidden" name="nozzle_id" value="{{ item.id }}">\n<input type="hidden" name="revision" value="{{ printer_detail.revision }}">\n<label class="field">Düsenbezeichnung\n<input name="name" value="{{ item.name }}" required maxlength="500">\n</label>\n<button>Düsenname speichern</button>\n</form>\n{% endif %}\n\n</div>\n{% else %}\n<p>Noch keine Düsen hinterlegt.</p>\n{% endfor %}\n\n{% if printer_edit %}\n<h3>Neue Düsenkonfiguration hinzufügen</h3>\n\n<form method="post" action="./" id="new-nozzle-form">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="nozzle">\n<input type="hidden" name="printer_id" value="{{ p.id }}">\n\n<label class="field">Düsenbezeichnung\n<input name="name" required maxlength="500">\n</label>\n\n<label class="field">Durchmesser\n<select name="diameter_um">\n<option value="200">0,2 mm</option>\n<option value="250">0,25 mm</option>\n<option value="300">0,3 mm</option>\n<option value="400" selected>0,4 mm</option>\n<option value="500">0,5 mm</option>\n<option value="600">0,6 mm</option>\n<option value="800">0,8 mm</option>\n<option value="1000">1,0 mm</option>\n</select>\n</label>\n\n<label class="field">Düsenmaterial\n<input name="nozzle_material" maxlength="500">\n</label>\n\n<p>Andere Durchmesser oder Düsenmaterialien erhalten\neine eigene Konfiguration. Vorhandene Kalibrierungen\nbleiben ihrer bisherigen Düse zugeordnet.</p>\n\n<button>Düse hinzufügen</button>\n</form>\n{% endif %}\n</section>\n\n<section class="panel" id="printer-slot-details">\n<h2>Filamentbelegung</h2>\n\n{% if printer_slots %}\n{% for item in printer_slots %}\n<p>\n<strong>{{ item.title }}</strong>:\n{% if item.roll_number %}\n<a href="./?roll={{ item.roll_number }}">\n{{ item.roll_number }}\n</a>\n{% else %}Frei{% endif %}\n<a href="./?slot={{ item.code }}">Einlegen</a>\n</p>\n{% endfor %}\n<a href="./labels?slots=1">Schacht-QR-Etiketten drucken</a>\n{% else %}\n<p>Für diesen Drucker sind keine Filamentschächte eingerichtet.</p>\n{% endif %}\n</section>\n{% endif %}\n\n{% if page_key == \'labels\' %}\n<section class="panel">\n<h1 id="qr-labels">QR-Etiketten</h1>\n<p>{{ free|length }} freie Etiketten</p>\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="reserve">\n\n<label class="field">Neue Etiketten\n<input type="number" name="count" min="1" max="1000"\nvalue="30" required></label>\n<button>Nummern reservieren</button>\n</form>\n\n<a href="./labels">Freie Etiketten drucken</a>\n<a href="./labels?export=1">Etikettennummern exportieren</a>\n\n<h2>Einzeletikett nachdrucken</h2>\n<form method="get" action="./labels">\n<label class="field">Rollennummer\n<input name="code" placeholder="F0001"\npattern="F[0-9]{4,19}" required>\n</label>\n<button>Etikett anzeigen</button>\n</form>\n\n<h2>Etikettenbereich drucken</h2>\n<form method="get" action="./labels" id="label-range-form">\n<label class="field">Von\n<input name="from" placeholder="F0001"\npattern="[Ff]?[0-9]{1,19}" required>\n</label>\n<label class="field">Bis einschließlich\n<input name="to" placeholder="F0012"\npattern="[Ff]?[0-9]{1,19}" required>\n</label>\n<p>Freie, zugeordnete und archivierte Nummern\nkönnen nachgedruckt werden.\nEs werden keine neuen Etiketten reserviert.</p>\n<button>Druckvorschau öffnen</button>\n</form>\n</section>\n\n\n{% endif %}\n\n\n{% if page_key == \'printers\' %}\n<section class="panel" id="administration">\n<details>\n<summary>Drucker hinzufügen</summary>\n\n<form method="post" action="./" id="new-printer-form">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="printer">\n\n<label class="field">Druckername\n<input name="name" required maxlength="500"></label>\n\n<label class="field">Hersteller\n<input name="manufacturer" maxlength="500"></label>\n\n<label class="field">Modell\n<input name="model" maxlength="500"></label>\n\n<button>Drucker anlegen</button>\n</form>\n</details>\n</section>\n{% endif %}\n\n{% if page_key == \'new\' %}\n<script>\n"use strict";\n\nconst csrf = {{ csrf|tojson }};\n\nconst form = document.getElementById("product-form");\n\nfunction openFieldParents(field) {\n let parent = field.parentElement;\n while (parent && parent !== form) {\n  if (parent.tagName === "DETAILS") parent.open = true;\n  parent = parent.parentElement;\n }\n}\n\nfunction showFieldError(field,message) {\n if (!field) return;\n\n openFieldParents(field);\n\n field.setAttribute("aria-invalid","true");\n field.style.outline = "2px solid #b42318";\n field.style.borderColor = "#b42318";\n\n const old = form.querySelectorAll(".fm-field-error");\n\n for (const item of old) {\n  if (item.dataset.field === field.name) item.remove();\n }\n\n const error = document.createElement("div");\n error.className = "fm-field-error";\n error.dataset.field = field.name;\n error.style.color = "#b42318";\n error.style.fontSize = "14px";\n error.style.margin = "4px 0 10px";\n error.textContent = message;\n error.id = "fm-error-" + field.name;\n field.setAttribute("aria-describedby",error.id);\n\n const label = field.closest("label");\n (label || field).insertAdjacentElement("afterend",error);\n\n field.addEventListener("input",function clearError() {\n  error.remove();\n  field.removeAttribute("aria-invalid");\n  field.removeAttribute("aria-describedby");\n  field.style.outline = "";\n  field.style.borderColor = "";\n },{once:true});\n}\n\nconst fieldErrors = {{ field_errors|tojson }};\nlet firstError = null;\n\nfor (const [name,message] of Object.entries(fieldErrors)) {\n const field = form.elements.namedItem(name);\n if (!field || !field.tagName) continue;\n\n showFieldError(field,message);\n\n if (!firstError) firstError = field;\n}\n\nif (firstError) {\n setTimeout(() => {\n  firstError.scrollIntoView({block:"center"});\n  firstError.focus({preventScroll:true});\n },120);\n} else if (Object.keys(fieldErrors).length) {\n const summary = document.getElementById("registration-errors");\n if (summary) summary.scrollIntoView({block:"center"});\n}\n\nlet nativeInvalidPending = false;\n\nform.addEventListener("invalid",event => {\n const field = event.target;\n\n openFieldParents(field);\n\n showFieldError(\n  field,\n  field.validity.valueMissing\n   ? "Bitte dieses Feld ausfüllen."\n   : "Bitte diese Eingabe prüfen."\n );\n\n if (!nativeInvalidPending) {\n  nativeInvalidPending = true;\n\n  const label = field.closest("label");\n\n  document.getElementById("native-registration-error").textContent =\n   "Bitte markierte Eingabe korrigieren: " +\n   (label ? label.textContent.trim() : field.name);\n\n  setTimeout(() => {\n   field.scrollIntoView({block:"center"});\n   field.focus({preventScroll:true});\n   nativeInvalidPending = false;\n  },100);\n }\n},true);\n\nconst photos = [];\nconst photoStatus = document.getElementById("photo-status");\nconst researchStatus = document.getElementById("research-status");\n\nconst numericFields = new Set([\n "diameter_mm","net_weight_g","density_g_cm3",\n "nozzle_min_c","nozzle_max_c","bed_min_c","bed_max_c",\n "drying_temp_c","drying_hours","empty_spool_weight_g",\n "max_print_speed_mm_s","cooling_fan_percent"\n]);\n\nfunction refreshPhotoPreviews() {\n const container = document.getElementById("photo-previews");\n container.replaceChildren();\n\n photos.forEach((file,index) => {\n  const box = document.createElement("div");\n  const img = document.createElement("img");\n  const url = URL.createObjectURL(file);\n  img.src = url;\n  img.style.width = "80px";\n  img.style.height = "80px";\n  img.style.objectFit = "cover";\n  img.onload = img.onerror = () => URL.revokeObjectURL(url);\n  const remove = document.createElement("button");\n  remove.type = "button";\n  remove.textContent = "Entfernen";\n  remove.onclick = () => {\n   photos.splice(index,1);\n   refreshPhotoPreviews();\n  };\n  box.append(img,remove);\n  container.append(box);\n });\n\n document.getElementById("photo-count").textContent =\n  photos.length + " von 4 Fotos ausgewählt";\n}\n\nfunction addPhotos(input) {\n for (const file of input.files) {\n  if (photos.length >= 4) break;\n  if (file.type.startsWith("image/")) photos.push(file);\n }\n input.value = "";\n refreshPhotoPreviews();\n}\n\nfor (const id of ["mv-camera", "mv-gallery"]) {\n const input = document.getElementById(id);\n input.addEventListener("change", () => addPhotos(input));\n}\n\ndocument.getElementById("photo-clear").onclick = () => {\n photos.length = 0;\n refreshPhotoPreviews();\n photoStatus.textContent = "";\n};\n\nasync function preparePhoto(file) {\n const url = URL.createObjectURL(file);\n try {\n  const img = new Image();\n  img.src = url;\n  await img.decode();\n\n  const scale = Math.min(\n   1, 1500 / Math.max(img.width, img.height)\n  );\n\n  const canvas = document.createElement("canvas");\n  canvas.width = Math.max(1, Math.round(img.width * scale));\n  canvas.height = Math.max(1, Math.round(img.height * scale));\n\n  canvas.getContext("2d").drawImage(\n   img, 0, 0, canvas.width, canvas.height\n  );\n\n  return canvas.toDataURL("image/jpeg", 0.82).split(",")[1];\n } finally {\n  URL.revokeObjectURL(url);\n }\n}\n\nasync function postJson(path, data) {\n const response = await fetch(path, {\n  method:"POST",\n  headers:{\n   "Content-Type":"application/json",\n   "X-Filament-CSRF":csrf\n  },\n  body:JSON.stringify(data)\n });\n\n const body = await response.json();\n\n if (path === "./research") {\n  return {\n   ok: response.ok,\n   result: body.result || {},\n   error: body.error || "",\n   code: body.code || "",\n   field_errors: body.field_errors || {}\n  };\n }\n\n if (!response.ok) {\n  throw new Error(body.error || "Anfrage fehlgeschlagen");\n }\n\n return body.result;\n}\n\nfunction applyValue(name, value) {\n const field = form.elements.namedItem(name);\n\n if (\n  field && !field.value &&\n  value !== null && value !== undefined\n ) {\n  field.value = String(value);\n }\n}\n\ndocument.getElementById("photo-read").onclick = async function() {\n if (!photos.length) {\n  photoStatus.textContent = "Bitte Fotos auswählen.";\n  return;\n }\n\n this.disabled = true;\n photoStatus.textContent = "Etikett wird ausgewertet ...";\n\n try {\n  const images = await Promise.all(\n   photos.map(preparePhoto)\n  );\n\n  const result = await postJson("./photo", {images});\n\n  for (const [name,value] of Object.entries(result)) {\n   applyValue(name,value);\n  }\n\n  photoStatus.textContent =\n   "Erkennung abgeschlossen. Angaben bitte prüfen.";\n\n } catch(error) {\n  photoStatus.textContent = error.message;\n } finally {\n  this.disabled = false;\n }\n};\n\ndocument.getElementById("research-button").onclick = async function() {\n this.disabled = true;\n researchStatus.textContent = "Recherche läuft ...";\n\n try {\n  const data = {};\n\n  for (const [name,value] of new FormData(form)) {\n   if (!Object.keys({{ labels|tojson }}).includes(name)) continue;\n   if (!value.trim()) continue;\n\n   data[name] = value.trim();\n  }\n\n  const response = await postJson("./research", data);\n  const result = response.result;\n  const lines = [];\n  let first = null;\n\n  for (const [name,message] of Object.entries(response.field_errors)) {\n   const field = form.elements.namedItem(name);\n\n   if (field && field.tagName) {\n    showFieldError(field,message);\n    if (!first) first = field;\n   }\n\n   const labels = {{ labels|tojson }};\n   lines.push((labels[name] || name) + ": " + message);\n  }\n\n  if (first) {\n   setTimeout(() => {\n    first.scrollIntoView({block:"center"});\n    first.focus({preventScroll:true});\n   },120);\n  }\n\n  if (!response.ok) {\n   researchStatus.textContent =\n    [response.error, response.code, ...lines]\n      .filter(Boolean).join(" | ");\n   return;\n  }\n\n  if (lines.length) {\n   lines.unshift(\n    "Recherche mit gültigen Angaben durchgeführt."\n   );\n  }\n\n  for (const [name,item] of Object.entries(result)) {\n   applyValue(name,item.value);\n   lines.push(name + ": " + item.value +\n    " – " + (item.source_url || ""));\n  }\n\n  researchStatus.textContent =\n   lines.join(" | ") || "Keine weiteren Angaben gefunden.";\n\n } catch(error) {\n  researchStatus.textContent = error.message;\n } finally {\n  this.disabled = false;\n }\n};\n</script>\n{% endif %}\n\n<script>\n"use strict";\n\n// HA frontend and ingress iframe share the HA origin.\n// Transfer only validated QR identifiers, never auth information.\nfunction filamentReadParentQR() {\n    try {\n        if (window.parent === window) return;\n\n        if (window.parent.location.origin !== location.origin) return;\n\n        const outer = new URL(window.parent.location.href);\n        const roll = outer.searchParams.get("fm_roll");\n        const slot = outer.searchParams.get("fm_slot");\n\n        if (!roll && !slot) return;\n        if (roll && slot) return;\n\n        if (roll && !/^F[0-9]{4,19}$/.test(roll)) return;\n        if (slot && !/^(ACE[1-4]|EXT)$/.test(slot)) return;\n\n        const inner = new URL("./", location.href);\n\n        if (roll) inner.searchParams.set("scan", roll);\n        if (slot) inner.searchParams.set("slot", slot);\n\n        outer.searchParams.delete("fm_roll");\n        outer.searchParams.delete("fm_slot");\n\n        window.parent.history.replaceState(\n            window.parent.history.state, "", outer.href\n        );\n\n        location.replace(inner.href);\n    } catch (_) {\n        // Never bypass HA authentication on a bridge failure.\n    }\n}\n\nwindow.addEventListener("pageshow", filamentReadParentQR);\nwindow.addEventListener("focus", filamentReadParentQR);\nwindow.addEventListener("message", function(event) {\n    if (\n        event.source === window.parent &&\n        event.origin === location.origin\n    ) {\n        filamentReadParentQR();\n    }\n});\n\nif (window.parent !== window) {\n    window.parent.postMessage(\n        {type: "home-assistant/subscribe-properties"},\n        location.origin\n    );\n}\n\nfilamentReadParentQR();\n\nconst scanParams = new URL(location.href).searchParams;\nif (scanParams.has("scan")) {\n    const target = document.getElementById("roll-detail") ||\n                   document.getElementById("new-roll");\n    if (target) target.scrollIntoView();\n}\n</script>\n'

LABEL_TEMPLATE = '\n<div class="panel no-print">\n<h1>QR-Etiketten</h1>\n<a href="./?page=labels">Zurück zu QR-Etiketten</a>\n<button onclick="window.print()">Drucken</button>\n</div>\n\n{% for chunk in records|batch(30) %}\n<div class="sheet-scroll">\n<div class="sheet">\n{% for item in chunk %}\n<div class="label">\n{{ qr_svg(item.qr_payload)|safe }}\n<div class="rollid">{{ item.roll_number }}</div>\n<div class="no-print" style="font-size:8px;overflow-wrap:anywhere">\n{{ item.qr_payload }}\n</div>\n<div class="brand">Filamentverwaltung</div>\n</div>\n{% endfor %}\n</div>\n</div>\n{% endfor %}\n\n<script>\n"use strict";\n\n// Select the actual stable HA panel path.\n// The server accepts only explicitly supported non-token paths.\ntry {\n    if (\n        window.parent !== window &&\n        window.parent.location.origin === location.origin\n    ) {\n        const paths = {{ panel_paths|tojson }};\n        const current = {{ panel_path|tojson }};\n        const path = window.parent.location.pathname.replace(/\\/+$/, "");\n\n        if (paths.includes(path) && path !== current) {\n            const url = new URL(location.href);\n            url.searchParams.set("panel", path);\n            location.replace(url.href);\n        }\n    }\n} catch (_) {}\n</script>\n'
