"""Local filament registration application.

Explicit data directory, no OctoPrint or printer connection.
Production access restrictions belong to the HA ingress deployment.
"""

from __future__ import annotations

import importlib.util
import secrets
import sqlite3
import threading
import time

from pathlib import Path
from urllib.parse import urlencode
from filament_core.contracts import RollNumber
from filament_core.database import transaction
from decimal import Decimal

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


def setup_kobra_slots(connection):
    # Explicit, idempotent setup. No automatic hardware access.
    with transaction(connection):
        connection.execute(
            """
            INSERT OR IGNORE INTO printers(name, manufacturer, model)
            VALUES ('Kobra S1', 'Anycubic', 'Kobra S1')
            """
        )
        printer = connection.execute(
            "SELECT id FROM printers WHERE name = ?",
            ("Kobra S1",),
        ).fetchone()

        for name, count in (("ACE 2 Pro", 4), ("External", 1)):
            connection.execute(
                """
                INSERT OR IGNORE INTO feeder_units(printer_id, name, model)
                VALUES (?, ?, ?)
                """,
                (printer["id"], name, name),
            )
            feeder = connection.execute(
                """
                SELECT id FROM feeder_units
                WHERE printer_id = ? AND name = ?
                """,
                (printer["id"], name),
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
               s.roll_serial, s.id AS spool_id
        FROM feeder_slots fs
        JOIN feeder_units f ON f.id = fs.feeder_id
        JOIN printers p ON p.id = f.printer_id
        LEFT JOIN slot_assignments a
          ON a.slot_id = fs.id AND a.released_at IS NULL
        LEFT JOIN spools s ON s.id = a.spool_id
        WHERE p.name = 'Kobra S1'
          AND f.name IN ('ACE 2 Pro', 'External')
        ORDER BY f.name, fs.slot_number
        """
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

    def show(message=None):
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

            return page(
                "Filamentverwaltung",
                render_template_string(
                    TEMPLATE,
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

        if not external_lock.acquire(blocking=False):
            return jsonify(error="Bitte erneut versuchen"), 409

        try:
            product = clean_product(
                request.get_json()
            )

            result = research_provider(product)

            if not isinstance(result, dict):
                raise ValueError("Invalid research result")

            remember("research", result)

            return jsonify(result=result)

        except ValueError:
            return jsonify(
                error="Produktangaben ungueltig"
            ), 400

        except Exception:
            return jsonify(
                error="Herstellerrecherche nicht verfuegbar"
            ), 503

        finally:
            external_lock.release()

    @app.get("/labels")
    def labels():
        with open_database(db_path) as connection:
            service = RollService(connection)

            code = request.args.get("code")
            panel = request.args.get("panel", PANEL_PATHS[0])
            slot_labels = request.args.get("slots") == "1"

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
        result_url = "./"

        try:
            with open_database(db_path) as connection:
                service = RollService(connection)

                if command == "reserve":
                    service.labels.reserve(
                        int(form["count"])
                    )

                elif command == "product":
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

                    if duplicates:
                        return show(
                            "Material bereits vorhanden. "
                            "Bitte vorhandenes Material "
                            "auswaehlen."
                        ), 409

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

                    with cache_lock:
                        cache.pop((csrf(), "photo"), None)
                        cache.pop((csrf(), "research"), None)

                    result_url = "./?product=" + str(product)
                    scan = optional(form, "scan_code")
                    if scan:
                        label = service.labels.get_label(scan)
                        if label["status"] == "free":
                            result_url += "&scan=" + label["roll_number"]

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
                    service.create_printer(
                        form["name"],
                        manufacturer=optional(
                            form, "manufacturer"
                        ),
                        model=optional(form, "model"),
                    )

                elif command == "nozzle":
                    service.create_nozzle(
                        int(form["printer_id"]),
                        form["name"],
                        int(form["diameter_um"]),
                        nozzle_material=optional(
                            form, "nozzle_material"
                        ),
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

        except (
            ValueError, TypeError, LookupError,
            ArithmeticError, sqlite3.IntegrityError,
        ):
            return show(
                "Eingaben konnten nicht gespeichert "
                "werden. Bitte Angaben pruefen."
            ), 400

    return app


TEMPLATE = '\n<style>\n.panel { max-width: 760px; }\n.field { display:block; margin:9px 0; }\n.field input, .field select, .field textarea {\n width:100%; padding:10px; font-size:16px;\n border:1px solid #bbb; border-radius:6px;\n}\nbutton { margin:6px 0; }\ndetails { margin:14px 0; }\nsummary { cursor:pointer; font-weight:bold; }\n.roll-card { border-bottom:1px solid #ddd; padding:10px 0; }\nsmall { color:#555; }\n#photo-status { white-space:pre-wrap; }\n.danger { color:#9d2525; }\n</style>\n\n<section class="panel">\n<h1>Filamentverwaltung</h1>\n{% if pending_slot %}\n<div class="notice" id="pending-slot">\n<strong>Einlegen: {{ pending_title }}</strong>\n<p>Jetzt Rollen-QR-Code mit derselben Smartphone-Kamera\nscannen und im selben Browser öffnen.\nDie Auswahl gilt zehn Minuten.</p>\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="cancel_slot">\n<button>Schachtauswahl abbrechen</button>\n</form>\n</div>\n{% endif %}\n<form method="get" action="./">\n<label class="field">Rollennummer direkt öffnen\n<input name="scan" placeholder="F0001" required>\n</label>\n<button>Rolle öffnen</button>\n</form>\n<a href="./">Rollenübersicht</a>\n{% if message %}\n<p class="notice">{{ message }}</p>\n{% endif %}\n\n<h2>Aktive Rollen ({{ rolls|length }})</h2>\n\n{% for item in rolls %}\n<div class="roll-card">\n<a href="./?roll={{ item.roll_number }}">\n<strong>{{ item.roll_number }}</strong>\n{{ item.manufacturer_name }}\n{{ item.product_name }}\n{{ item.color_name or \'\' }}\n</a>\n<div>Restbestand: {{ grams(item.remaining_weight_ug) }}</div>\n</div>\n{% else %}\n<p>Noch keine Rollen erfasst.</p>\n{% endfor %}\n\n<details>\n<summary>Archivierte Rollen ({{ archived|length }})</summary>\n{% for item in archived %}\n<p>\n<a href="./?roll={{ item.roll_number }}">\n{{ item.roll_number }} – {{ item.product_name }}\n</a>\n</p>\n{% endfor %}\n</details>\n</section>\n\n{% if roll %}\n<section class="panel">\n<h2 id="roll-detail">{{ roll.roll_number }} – {{ roll.product_name }}</h2>\n<p>{{ roll.manufacturer_name }} / {{ roll.color_name or \'\' }}</p>\n<p>Status: {{ \'Aktiv\' if roll.status == \'active\' else \'Archiviert\' }}</p>\n<p>Restbestand: {{ grams(roll.remaining_weight_ug) }}</p>\n<p>Gesamtgewicht: {{ grams(roll.gross_weight_ug) }}</p>\n<p>Tara: {{ grams(roll.tare_weight_ug) }}</p>\n\n<a href="./labels?code={{ roll.roll_number }}">QR-Etikett nachdrucken</a>\n\n{% if roll.status == \'active\' %}\n\n{% macro hidden(action) %}\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="{{ action }}">\n<input type="hidden" name="roll_number" value="{{ roll.roll_number }}">\n{% endmacro %}\n\n<details open>\n<summary>Einlegeposition</summary>\n{% if slots %}\n<p>Aktuell:\n{{ slot_names.get(current_slot, \'Nicht eingelegt\') }}</p>\n<form method="post">\n{{ hidden(\'assign_slot\') }}\n<label class="field">Schacht auswählen\n<select name="slot_code">\n<option value="">Nicht eingelegt / ausbauen</option>\n{% for item in slots %}\n<option value="{{ item.code }}"\n{% if item.code == (pending_slot or current_slot) %}\nselected{% endif %}>\n{{ item.title }} -\n{{ item.roll_number or \'frei\' }}\n</option>\n{% endfor %}\n</select>\n</label>\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nIch bestätige das Einlegen, Wechseln oder Ausbauen.\nEine bisherige Zuordnung wird dabei beendet.\n</label>\n<button>Zuordnung speichern</button>\n</form>\n{% else %}\n<p>Zuerst Kobra S1 und ACE-Schächte einrichten.</p>\n{% endif %}\n</details>\n\n<details>\n<summary>Restbestand korrigieren</summary>\n<form method="post">\n{{ hidden(\'correct\') }}\n<label class="field">Restbestand (g)\n<input name="remaining" inputmode="decimal" required></label>\n<label><input type="checkbox" name="estimated" value="yes">\nGeschätzt</label>\n<button>Speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Rolle wiegen</summary>\n<form method="post">\n{{ hidden(\'weigh\') }}\n<label class="field">Gesamtgewicht (g)\n<input name="gross" inputmode="decimal" required></label>\n<label class="field">Tara (g)\n<input name="tare" inputmode="decimal"></label>\n<p>Die Wägung ändert den gebuchten Restbestand nicht automatisch.</p>\n<button>Wägung speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Chargennummer und Notizen bearbeiten</summary>\n<form method="post">\n{{ hidden(\'metadata\') }}\n<label class="field">Charge\n<input name="batch_code" value="{{ roll.batch_code or \'\' }}"></label>\n<label class="field">Notizen\n<textarea name="notes">{{ roll.notes or \'\' }}</textarea></label>\n<button>Speichern</button>\n</form>\n</details>\n\n<details open>\n<summary>Bestätigte Druckparameter</summary>\n\n{% if profile %}\n<p>Aktuell bestätigter Parametersatz:</p>\n{% for key, item in profile.parameters.items() %}\n<p>{{ key }}: {{ item.value }} {{ item.unit }}</p>\n{% endfor %}\n{% endif %}\n\n{% for nozzle in nozzles %}\n<a href="./?roll={{ roll.roll_number }}&printer_id={{ nozzle.printer_id }}&nozzle_id={{ nozzle.id }}">\n{{ nozzle.printer_name }} – {{ nozzle.name }} anzeigen\n</a>\n{% endfor %}\n\n{% if nozzles %}\n<form method="post">\n{{ hidden(\'parameters\') }}\n\n<label class="field">Drucker und Düse\n<select name="scope" required>\n{% for nozzle in nozzles %}\n<option value="{{ nozzle.printer_id }}:{{ nozzle.id }}">\n{{ nozzle.printer_name }} – {{ nozzle.name }}\n</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Düsentemperatur (°C)\n<input name="nozzle_temp" inputmode="decimal"></label>\n\n<label class="field">Betttemperatur (°C)\n<input name="bed_temp" inputmode="decimal"></label>\n\n<label class="field">Lüfterleistung (%)\n<input name="fan" inputmode="decimal"></label>\n\n<label class="field">Max. Druckgeschwindigkeit (mm/s)\n<input name="speed" inputmode="decimal"></label>\n\n<p>Die Bestätigung ersetzt den aktuellen Parametersatz\ndieser Rolle, dieses Druckers und dieser Düse.</p>\n\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nIch bestätige die angegebenen Druckparameter.\n</label>\n\n<button>Parameter bestätigen</button>\n</form>\n{% else %}\n<p>Zuerst einen Drucker und eine Düse anlegen.</p>\n{% endif %}\n\n<p>Ein Heat Tower ist nicht erforderlich.</p>\n</details>\n\n<details>\n<summary class="danger">Rolle archivieren</summary>\n<form method="post">\n{{ hidden(\'archive\') }}\n<p>Archivierte Rollen gelten als verbraucht.\nEine Reaktivierung ist nicht möglich.</p>\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nRolle endgültig archivieren\n</label>\n<button>Archivieren</button>\n</form>\n</details>\n{% endif %}\n</section>\n{% endif %}\n\n<section class="panel">\n<h2 id="new-roll">Neue Rolle erfassen</h2>\n{% if scanned_free %}\n<p class="notice">\nQR-Etikett {{ scanned_free }} ist frei.\nDie Rollennummer ist vorausgewählt.\n</p>\n{% endif %}\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="register">\n\n<label class="field">Material\n<select name="product_id" required>\n<option value="">Material auswählen</option>\n{% for item in products %}\n<option value="{{ item.id }}"\n{% if selected_product == item.id %}selected{% endif %}>\n{{ makers.get(item.manufacturer_id, \'\') }}\n{{ item.name }} – {{ item.color_name or \'\' }}\n</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Rollennummer\n<select name="roll_number">\n<option value="">Neue Nummer automatisch vergeben</option>\n{% for item in free %}\n<option value="{{ item.roll_number }}"\n{% if item.roll_number == scanned_free %}selected{% endif %}>\n{{ item.roll_number }}\n</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Charge\n<input name="batch_code"></label>\n\n<label class="field">Filamentdurchmesser (mm)\n<input name="diameter_mm" inputmode="decimal"></label>\n\n<label class="field">Nenngewicht (g)\n<input name="nominal" inputmode="decimal"></label>\n\n<label class="field">Restbestand (g)\n<input name="remaining" inputmode="decimal"></label>\n\n<label>\n<input type="checkbox" name="estimated" value="yes">\nRestbestand geschätzt\n</label>\n\n<details>\n<summary>Optionale Wägung</summary>\n<label class="field">Gesamtgewicht (g)\n<input name="gross" inputmode="decimal"></label>\n<label class="field">Tara (g)\n<input name="tare" inputmode="decimal"></label>\n</details>\n\n<label class="field">Notizen\n<textarea name="notes"></textarea></label>\n\n<button>Rolle speichern</button>\n</form>\n\n<p>Alle Gewichtsangaben sind freiwillig.</p>\n</section>\n\n<section class="panel">\n<h2>Materialkatalog</h2>\n\n<details {% if not products or scanned_free %}open{% endif %}>\n<summary>Neues Material erfassen</summary>\n\n<p>Bis zu vier Fotos derselben Rolle gemeinsam auswerten.</p>\n\n<label class="field">Kamera\n<input id="mv-camera" type="file" accept="image/*"\ncapture="environment"></label>\n\n<label class="field">Galerie\n<input id="mv-gallery" type="file" accept="image/*" multiple></label>\n\n<p id="photo-count">0 Fotos ausgewählt</p>\n\n<button type="button" id="photo-read">Etikett erkennen</button>\n<button type="button" id="photo-clear">Fotos entfernen</button>\n\n<p id="photo-status" role="status"></p>\n\n<form method="post" id="product-form">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="product">\n{% if scanned_free %}\n<input type="hidden" name="scan_code" value="{{ scanned_free }}">\n{% endif %}\n\n{% for key, label in labels.items() %}\n<label class="field">{{ label }}\n<input name="{{ key }}"\n{% if key in [\'manufacturer\',\'product_name\',\'material\'] %}\nrequired\n{% endif %}>\n</label>\n{% endfor %}\n\n<label class="field">RGB-Farbe, optional (#RRGGBB)\n<input name="rgb_hex"></label>\n\n<button type="button" id="research-button">\nFehlende Angaben recherchieren\n</button>\n\n<p id="research-status" role="status"></p>\n\n<p>Erkannte und recherchierte Angaben vor dem Speichern prüfen.</p>\n\n<button>Material speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Vorhandene Materialien ({{ products|length }})</summary>\n{% for item in products %}\n<p>\n{{ makers.get(item.manufacturer_id, \'\') }}\n{{ item.name }} – {{ item.color_name or \'\' }}\n</p>\n{% endfor %}\n</details>\n</section>\n\n<section class="panel">\n<h2>Druckerbelegung</h2>\n{% if slots %}\n{% for item in slots %}\n<p>\n<strong>{{ item.title }}</strong>:\n{% if item.roll_number %}\n<a href="./?roll={{ item.roll_number }}">\n{{ item.roll_number }}</a>\n{% else %}Frei{% endif %}\n<a href="./?slot={{ item.code }}">Einlegen</a>\n</p>\n{% endfor %}\n<a href="./labels?slots=1">Schacht-QR-Etiketten drucken</a>\n{% else %}\n<p>Kobra S1 und ACE 2 Pro sind noch nicht eingerichtet.</p>\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="setup_slots">\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nKobra S1 mit vier ACE-Schächten und externer Rolle\nin der Filamentverwaltung einrichten.\n</label>\n<button>Schächte einrichten</button>\n</form>\n{% endif %}\n<h2>QR-Etiketten</h2>\n<p>{{ free|length }} freie Etiketten</p>\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="reserve">\n\n<label class="field">Neue Etiketten\n<input type="number" name="count" min="1" max="1000"\nvalue="30" required></label>\n<button>Nummern reservieren</button>\n</form>\n\n<a href="./labels">Freie Etiketten drucken</a>\n<a href="./labels?export=1">Etikettennummern exportieren</a>\n</section>\n\n<section class="panel">\n<details>\n<summary>Drucker und Düsen verwalten</summary>\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="printer">\n\n<label class="field">Druckername\n<input name="name" required></label>\n\n<label class="field">Hersteller\n<input name="manufacturer"></label>\n\n<label class="field">Modell\n<input name="model"></label>\n\n<button>Drucker anlegen</button>\n</form>\n\n{% if printers %}\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="nozzle">\n\n<label class="field">Drucker\n<select name="printer_id">\n{% for item in printers %}\n<option value="{{ item.id }}">{{ item.name }}</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Düsenbezeichnung\n<input name="name" required></label>\n\n<label class="field">Durchmesser\n<select name="diameter_um">\n<option value="250">0,25 mm</option>\n<option value="400" selected>0,4 mm</option>\n<option value="600">0,6 mm</option>\n<option value="800">0,8 mm</option>\n</select>\n</label>\n\n<label class="field">Düsenmaterial\n<input name="nozzle_material"></label>\n\n<button>Düse anlegen</button>\n</form>\n{% endif %}\n</details>\n</section>\n\n<script>\n"use strict";\n\nconst csrf = {{ csrf|tojson }};\nconst form = document.getElementById("product-form");\nconst photos = [];\nconst photoStatus = document.getElementById("photo-status");\nconst researchStatus = document.getElementById("research-status");\n\nconst numericFields = new Set([\n "diameter_mm","net_weight_g","density_g_cm3",\n "nozzle_min_c","nozzle_max_c","bed_min_c","bed_max_c",\n "drying_temp_c","drying_hours","empty_spool_weight_g",\n "max_print_speed_mm_s","cooling_fan_percent"\n]);\n\nfunction addPhotos(input) {\n for (const file of input.files) {\n  if (photos.length >= 4) break;\n  if (file.type.startsWith("image/")) photos.push(file);\n }\n input.value = "";\n document.getElementById("photo-count").textContent =\n  photos.length + " von 4 Fotos ausgewählt";\n}\n\nfor (const id of ["mv-camera", "mv-gallery"]) {\n const input = document.getElementById(id);\n input.addEventListener("change", () => addPhotos(input));\n}\n\ndocument.getElementById("photo-clear").onclick = () => {\n photos.length = 0;\n document.getElementById("photo-count").textContent =\n  "0 Fotos ausgewählt";\n photoStatus.textContent = "";\n};\n\nasync function preparePhoto(file) {\n const url = URL.createObjectURL(file);\n try {\n  const img = new Image();\n  img.src = url;\n  await img.decode();\n\n  const scale = Math.min(\n   1, 1500 / Math.max(img.width, img.height)\n  );\n\n  const canvas = document.createElement("canvas");\n  canvas.width = Math.max(1, Math.round(img.width * scale));\n  canvas.height = Math.max(1, Math.round(img.height * scale));\n\n  canvas.getContext("2d").drawImage(\n   img, 0, 0, canvas.width, canvas.height\n  );\n\n  return canvas.toDataURL("image/jpeg", 0.82).split(",")[1];\n } finally {\n  URL.revokeObjectURL(url);\n }\n}\n\nasync function postJson(path, data) {\n const response = await fetch(path, {\n  method:"POST",\n  headers:{\n   "Content-Type":"application/json",\n   "X-Filament-CSRF":csrf\n  },\n  body:JSON.stringify(data)\n });\n\n const body = await response.json();\n\n if (!response.ok) {\n  throw new Error(body.error || "Anfrage fehlgeschlagen");\n }\n\n return body.result;\n}\n\nfunction applyValue(name, value) {\n const field = form.elements.namedItem(name);\n\n if (\n  field && !field.value &&\n  value !== null && value !== undefined\n ) {\n  field.value = String(value);\n }\n}\n\ndocument.getElementById("photo-read").onclick = async function() {\n if (!photos.length) {\n  photoStatus.textContent = "Bitte Fotos auswählen.";\n  return;\n }\n\n this.disabled = true;\n photoStatus.textContent = "Etikett wird ausgewertet ...";\n\n try {\n  const images = await Promise.all(\n   photos.map(preparePhoto)\n  );\n\n  const result = await postJson("./photo", {images});\n\n  for (const [name,value] of Object.entries(result)) {\n   applyValue(name,value);\n  }\n\n  photoStatus.textContent =\n   "Erkennung abgeschlossen. Angaben bitte prüfen.";\n\n } catch(error) {\n  photoStatus.textContent = error.message;\n } finally {\n  this.disabled = false;\n }\n};\n\ndocument.getElementById("research-button").onclick = async function() {\n this.disabled = true;\n researchStatus.textContent = "Recherche läuft ...";\n\n try {\n  const data = {};\n\n  for (const [name,value] of new FormData(form)) {\n   if (["action","csrf","rgb_hex"].includes(name)) continue;\n   if (!value.trim()) continue;\n\n   data[name] = numericFields.has(name)\n    ? Number(value.replace(",","."))\n    : value;\n  }\n\n  const result = await postJson("./research", data);\n  const lines = [];\n\n  for (const [name,item] of Object.entries(result)) {\n   applyValue(name,item.value);\n   lines.push(name + ": " + item.value +\n    " – " + (item.source_url || ""));\n  }\n\n  researchStatus.textContent =\n   lines.join("\\n") || "Keine weiteren Angaben gefunden.";\n\n } catch(error) {\n  researchStatus.textContent = error.message;\n } finally {\n  this.disabled = false;\n }\n};\n</script>\n\n<script>\n"use strict";\n\n// HA frontend and ingress iframe share the HA origin.\n// Transfer only validated QR identifiers, never auth information.\nfunction filamentReadParentQR() {\n    try {\n        if (window.parent === window) return;\n\n        if (window.parent.location.origin !== location.origin) return;\n\n        const outer = new URL(window.parent.location.href);\n        const roll = outer.searchParams.get("fm_roll");\n        const slot = outer.searchParams.get("fm_slot");\n\n        if (!roll && !slot) return;\n        if (roll && slot) return;\n\n        if (roll && !/^F[0-9]{4,19}$/.test(roll)) return;\n        if (slot && !/^(ACE[1-4]|EXT)$/.test(slot)) return;\n\n        const inner = new URL("./", location.href);\n\n        if (roll) inner.searchParams.set("scan", roll);\n        if (slot) inner.searchParams.set("slot", slot);\n\n        outer.searchParams.delete("fm_roll");\n        outer.searchParams.delete("fm_slot");\n\n        window.parent.history.replaceState(\n            window.parent.history.state, "", outer.href\n        );\n\n        location.replace(inner.href);\n    } catch (_) {\n        // Never bypass HA authentication on a bridge failure.\n    }\n}\n\nwindow.addEventListener("pageshow", filamentReadParentQR);\nwindow.addEventListener("focus", filamentReadParentQR);\nwindow.addEventListener("message", function(event) {\n    if (\n        event.source === window.parent &&\n        event.origin === location.origin\n    ) {\n        filamentReadParentQR();\n    }\n});\n\nif (window.parent !== window) {\n    window.parent.postMessage(\n        {type: "home-assistant/subscribe-properties"},\n        location.origin\n    );\n}\n\nfilamentReadParentQR();\n\nconst scanParams = new URL(location.href).searchParams;\nif (scanParams.has("scan")) {\n    const target = document.getElementById("roll-detail") ||\n                   document.getElementById("new-roll");\n    if (target) target.scrollIntoView();\n}\n</script>\n'

LABEL_TEMPLATE = '\n<div class="panel no-print">\n<h1>QR-Etiketten</h1>\n<a href="./">Zurück</a>\n<button onclick="window.print()">Drucken</button>\n</div>\n\n{% for chunk in records|batch(30) %}\n<div class="sheet-scroll">\n<div class="sheet">\n{% for item in chunk %}\n<div class="label">\n{{ qr_svg(item.qr_payload)|safe }}\n<div class="rollid">{{ item.roll_number }}</div>\n<div class="no-print" style="font-size:8px;overflow-wrap:anywhere">\n{{ item.qr_payload }}\n</div>\n<div class="brand">Filamentverwaltung</div>\n</div>\n{% endfor %}\n</div>\n</div>\n{% endfor %}\n\n<script>\n"use strict";\n\n// Select the actual stable HA panel path.\n// The server accepts only explicitly supported non-token paths.\ntry {\n    if (\n        window.parent !== window &&\n        window.parent.location.origin === location.origin\n    ) {\n        const paths = {{ panel_paths|tojson }};\n        const current = {{ panel_path|tojson }};\n        const path = window.parent.location.pathname.replace(/\\/+$/, "");\n\n        if (paths.includes(path) && path !== current) {\n            const url = new URL(location.href);\n            url.searchParams.set("panel", path);\n            location.replace(url.href);\n        }\n    }\n} catch (_) {}\n</script>\n'
