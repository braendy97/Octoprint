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
            roll = None

            if selected:
                roll = service.get_roll(selected)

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

            try:
                if code:
                    records = [
                        service.labels.get_label(code)
                    ]
                else:
                    records = (
                        service.labels.list_free_labels()
                    )
            except (ValueError, LookupError):
                abort(404)

            if request.args.get("export") == "1":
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


TEMPLATE = '\n<style>\n.panel { max-width: 760px; }\n.field { display:block; margin:9px 0; }\n.field input, .field select, .field textarea {\n width:100%; padding:10px; font-size:16px;\n border:1px solid #bbb; border-radius:6px;\n}\nbutton { margin:6px 0; }\ndetails { margin:14px 0; }\nsummary { cursor:pointer; font-weight:bold; }\n.roll-card { border-bottom:1px solid #ddd; padding:10px 0; }\nsmall { color:#555; }\n#photo-status { white-space:pre-wrap; }\n.danger { color:#9d2525; }\n</style>\n\n<section class="panel">\n<h1>Filamentverwaltung</h1>\n<a href="./">Rollenübersicht</a>\n{% if message %}\n<p class="notice">{{ message }}</p>\n{% endif %}\n\n<h2>Aktive Rollen ({{ rolls|length }})</h2>\n\n{% for item in rolls %}\n<div class="roll-card">\n<a href="./?roll={{ item.roll_number }}">\n<strong>{{ item.roll_number }}</strong>\n{{ item.manufacturer_name }}\n{{ item.product_name }}\n{{ item.color_name or \'\' }}\n</a>\n<div>Restbestand: {{ grams(item.remaining_weight_ug) }}</div>\n</div>\n{% else %}\n<p>Noch keine Rollen erfasst.</p>\n{% endfor %}\n\n<details>\n<summary>Archivierte Rollen ({{ archived|length }})</summary>\n{% for item in archived %}\n<p>\n<a href="./?roll={{ item.roll_number }}">\n{{ item.roll_number }} – {{ item.product_name }}\n</a>\n</p>\n{% endfor %}\n</details>\n</section>\n\n{% if roll %}\n<section class="panel">\n<h2>{{ roll.roll_number }} – {{ roll.product_name }}</h2>\n<p>{{ roll.manufacturer_name }} / {{ roll.color_name or \'\' }}</p>\n<p>Status: {{ \'Aktiv\' if roll.status == \'active\' else \'Archiviert\' }}</p>\n<p>Restbestand: {{ grams(roll.remaining_weight_ug) }}</p>\n<p>Gesamtgewicht: {{ grams(roll.gross_weight_ug) }}</p>\n<p>Tara: {{ grams(roll.tare_weight_ug) }}</p>\n\n<a href="./labels?code={{ roll.roll_number }}">QR-Etikett nachdrucken</a>\n\n{% if roll.status == \'active\' %}\n\n{% macro hidden(action) %}\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="{{ action }}">\n<input type="hidden" name="roll_number" value="{{ roll.roll_number }}">\n{% endmacro %}\n\n<details>\n<summary>Restbestand korrigieren</summary>\n<form method="post">\n{{ hidden(\'correct\') }}\n<label class="field">Restbestand (g)\n<input name="remaining" inputmode="decimal" required></label>\n<label><input type="checkbox" name="estimated" value="yes">\nGeschätzt</label>\n<button>Speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Rolle wiegen</summary>\n<form method="post">\n{{ hidden(\'weigh\') }}\n<label class="field">Gesamtgewicht (g)\n<input name="gross" inputmode="decimal" required></label>\n<label class="field">Tara (g)\n<input name="tare" inputmode="decimal"></label>\n<p>Die Wägung ändert den gebuchten Restbestand nicht automatisch.</p>\n<button>Wägung speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Chargennummer und Notizen bearbeiten</summary>\n<form method="post">\n{{ hidden(\'metadata\') }}\n<label class="field">Charge\n<input name="batch_code" value="{{ roll.batch_code or \'\' }}"></label>\n<label class="field">Notizen\n<textarea name="notes">{{ roll.notes or \'\' }}</textarea></label>\n<button>Speichern</button>\n</form>\n</details>\n\n<details open>\n<summary>Bestätigte Druckparameter</summary>\n\n{% if profile %}\n<p>Aktuell bestätigter Parametersatz:</p>\n{% for key, item in profile.parameters.items() %}\n<p>{{ key }}: {{ item.value }} {{ item.unit }}</p>\n{% endfor %}\n{% endif %}\n\n{% for nozzle in nozzles %}\n<a href="./?roll={{ roll.roll_number }}&printer_id={{ nozzle.printer_id }}&nozzle_id={{ nozzle.id }}">\n{{ nozzle.printer_name }} – {{ nozzle.name }} anzeigen\n</a>\n{% endfor %}\n\n{% if nozzles %}\n<form method="post">\n{{ hidden(\'parameters\') }}\n\n<label class="field">Drucker und Düse\n<select name="scope" required>\n{% for nozzle in nozzles %}\n<option value="{{ nozzle.printer_id }}:{{ nozzle.id }}">\n{{ nozzle.printer_name }} – {{ nozzle.name }}\n</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Düsentemperatur (°C)\n<input name="nozzle_temp" inputmode="decimal"></label>\n\n<label class="field">Betttemperatur (°C)\n<input name="bed_temp" inputmode="decimal"></label>\n\n<label class="field">Lüfterleistung (%)\n<input name="fan" inputmode="decimal"></label>\n\n<label class="field">Max. Druckgeschwindigkeit (mm/s)\n<input name="speed" inputmode="decimal"></label>\n\n<p>Die Bestätigung ersetzt den aktuellen Parametersatz\ndieser Rolle, dieses Druckers und dieser Düse.</p>\n\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nIch bestätige die angegebenen Druckparameter.\n</label>\n\n<button>Parameter bestätigen</button>\n</form>\n{% else %}\n<p>Zuerst einen Drucker und eine Düse anlegen.</p>\n{% endif %}\n\n<p>Ein Heat Tower ist nicht erforderlich.</p>\n</details>\n\n<details>\n<summary class="danger">Rolle archivieren</summary>\n<form method="post">\n{{ hidden(\'archive\') }}\n<p>Archivierte Rollen gelten als verbraucht.\nEine Reaktivierung ist nicht möglich.</p>\n<label>\n<input type="checkbox" name="confirmed" value="yes" required>\nRolle endgültig archivieren\n</label>\n<button>Archivieren</button>\n</form>\n</details>\n{% endif %}\n</section>\n{% endif %}\n\n<section class="panel">\n<h2>Neue Rolle erfassen</h2>\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="register">\n\n<label class="field">Material\n<select name="product_id" required>\n<option value="">Material auswählen</option>\n{% for item in products %}\n<option value="{{ item.id }}"\n{% if selected_product == item.id %}selected{% endif %}>\n{{ makers.get(item.manufacturer_id, \'\') }}\n{{ item.name }} – {{ item.color_name or \'\' }}\n</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Rollennummer\n<select name="roll_number">\n<option value="">Neue Nummer automatisch vergeben</option>\n{% for item in free %}\n<option value="{{ item.roll_number }}">{{ item.roll_number }}</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Charge\n<input name="batch_code"></label>\n\n<label class="field">Filamentdurchmesser (mm)\n<input name="diameter_mm" inputmode="decimal"></label>\n\n<label class="field">Nenngewicht (g)\n<input name="nominal" inputmode="decimal"></label>\n\n<label class="field">Restbestand (g)\n<input name="remaining" inputmode="decimal"></label>\n\n<label>\n<input type="checkbox" name="estimated" value="yes">\nRestbestand geschätzt\n</label>\n\n<details>\n<summary>Optionale Wägung</summary>\n<label class="field">Gesamtgewicht (g)\n<input name="gross" inputmode="decimal"></label>\n<label class="field">Tara (g)\n<input name="tare" inputmode="decimal"></label>\n</details>\n\n<label class="field">Notizen\n<textarea name="notes"></textarea></label>\n\n<button>Rolle speichern</button>\n</form>\n\n<p>Alle Gewichtsangaben sind freiwillig.</p>\n</section>\n\n<section class="panel">\n<h2>Materialkatalog</h2>\n\n<details {% if not products %}open{% endif %}>\n<summary>Neues Material erfassen</summary>\n\n<p>Bis zu vier Fotos derselben Rolle gemeinsam auswerten.</p>\n\n<label class="field">Kamera\n<input id="mv-camera" type="file" accept="image/*"\ncapture="environment"></label>\n\n<label class="field">Galerie\n<input id="mv-gallery" type="file" accept="image/*" multiple></label>\n\n<p id="photo-count">0 Fotos ausgewählt</p>\n\n<button type="button" id="photo-read">Etikett erkennen</button>\n<button type="button" id="photo-clear">Fotos entfernen</button>\n\n<p id="photo-status" role="status"></p>\n\n<form method="post" id="product-form">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="product">\n\n{% for key, label in labels.items() %}\n<label class="field">{{ label }}\n<input name="{{ key }}"\n{% if key in [\'manufacturer\',\'product_name\',\'material\'] %}\nrequired\n{% endif %}>\n</label>\n{% endfor %}\n\n<label class="field">RGB-Farbe, optional (#RRGGBB)\n<input name="rgb_hex"></label>\n\n<button type="button" id="research-button">\nFehlende Angaben recherchieren\n</button>\n\n<p id="research-status" role="status"></p>\n\n<p>Erkannte und recherchierte Angaben vor dem Speichern prüfen.</p>\n\n<button>Material speichern</button>\n</form>\n</details>\n\n<details>\n<summary>Vorhandene Materialien ({{ products|length }})</summary>\n{% for item in products %}\n<p>\n{{ makers.get(item.manufacturer_id, \'\') }}\n{{ item.name }} – {{ item.color_name or \'\' }}\n</p>\n{% endfor %}\n</details>\n</section>\n\n<section class="panel">\n<h2>QR-Etiketten</h2>\n<p>{{ free|length }} freie Etiketten</p>\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="reserve">\n\n<label class="field">Neue Etiketten\n<input type="number" name="count" min="1" max="1000"\nvalue="30" required></label>\n<button>Nummern reservieren</button>\n</form>\n\n<a href="./labels">Freie Etiketten drucken</a>\n<a href="./labels?export=1">Etikettennummern exportieren</a>\n</section>\n\n<section class="panel">\n<details>\n<summary>Drucker und Düsen verwalten</summary>\n\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="printer">\n\n<label class="field">Druckername\n<input name="name" required></label>\n\n<label class="field">Hersteller\n<input name="manufacturer"></label>\n\n<label class="field">Modell\n<input name="model"></label>\n\n<button>Drucker anlegen</button>\n</form>\n\n{% if printers %}\n<form method="post">\n<input type="hidden" name="csrf" value="{{ csrf }}">\n<input type="hidden" name="action" value="nozzle">\n\n<label class="field">Drucker\n<select name="printer_id">\n{% for item in printers %}\n<option value="{{ item.id }}">{{ item.name }}</option>\n{% endfor %}\n</select>\n</label>\n\n<label class="field">Düsenbezeichnung\n<input name="name" required></label>\n\n<label class="field">Durchmesser\n<select name="diameter_um">\n<option value="250">0,25 mm</option>\n<option value="400" selected>0,4 mm</option>\n<option value="600">0,6 mm</option>\n<option value="800">0,8 mm</option>\n</select>\n</label>\n\n<label class="field">Düsenmaterial\n<input name="nozzle_material"></label>\n\n<button>Düse anlegen</button>\n</form>\n{% endif %}\n</details>\n</section>\n\n<script>\n"use strict";\n\nconst csrf = {{ csrf|tojson }};\nconst form = document.getElementById("product-form");\nconst photos = [];\nconst photoStatus = document.getElementById("photo-status");\nconst researchStatus = document.getElementById("research-status");\n\nconst numericFields = new Set([\n "diameter_mm","net_weight_g","density_g_cm3",\n "nozzle_min_c","nozzle_max_c","bed_min_c","bed_max_c",\n "drying_temp_c","drying_hours","empty_spool_weight_g",\n "max_print_speed_mm_s","cooling_fan_percent"\n]);\n\nfunction addPhotos(input) {\n for (const file of input.files) {\n  if (photos.length >= 4) break;\n  if (file.type.startsWith("image/")) photos.push(file);\n }\n input.value = "";\n document.getElementById("photo-count").textContent =\n  photos.length + " von 4 Fotos ausgewählt";\n}\n\nfor (const id of ["mv-camera", "mv-gallery"]) {\n const input = document.getElementById(id);\n input.addEventListener("change", () => addPhotos(input));\n}\n\ndocument.getElementById("photo-clear").onclick = () => {\n photos.length = 0;\n document.getElementById("photo-count").textContent =\n  "0 Fotos ausgewählt";\n photoStatus.textContent = "";\n};\n\nasync function preparePhoto(file) {\n const url = URL.createObjectURL(file);\n try {\n  const img = new Image();\n  img.src = url;\n  await img.decode();\n\n  const scale = Math.min(\n   1, 1500 / Math.max(img.width, img.height)\n  );\n\n  const canvas = document.createElement("canvas");\n  canvas.width = Math.max(1, Math.round(img.width * scale));\n  canvas.height = Math.max(1, Math.round(img.height * scale));\n\n  canvas.getContext("2d").drawImage(\n   img, 0, 0, canvas.width, canvas.height\n  );\n\n  return canvas.toDataURL("image/jpeg", 0.82).split(",")[1];\n } finally {\n  URL.revokeObjectURL(url);\n }\n}\n\nasync function postJson(path, data) {\n const response = await fetch(path, {\n  method:"POST",\n  headers:{\n   "Content-Type":"application/json",\n   "X-Filament-CSRF":csrf\n  },\n  body:JSON.stringify(data)\n });\n\n const body = await response.json();\n\n if (!response.ok) {\n  throw new Error(body.error || "Anfrage fehlgeschlagen");\n }\n\n return body.result;\n}\n\nfunction applyValue(name, value) {\n const field = form.elements.namedItem(name);\n\n if (\n  field && !field.value &&\n  value !== null && value !== undefined\n ) {\n  field.value = String(value);\n }\n}\n\ndocument.getElementById("photo-read").onclick = async function() {\n if (!photos.length) {\n  photoStatus.textContent = "Bitte Fotos auswählen.";\n  return;\n }\n\n this.disabled = true;\n photoStatus.textContent = "Etikett wird ausgewertet ...";\n\n try {\n  const images = await Promise.all(\n   photos.map(preparePhoto)\n  );\n\n  const result = await postJson("./photo", {images});\n\n  for (const [name,value] of Object.entries(result)) {\n   applyValue(name,value);\n  }\n\n  photoStatus.textContent =\n   "Erkennung abgeschlossen. Angaben bitte prüfen.";\n\n } catch(error) {\n  photoStatus.textContent = error.message;\n } finally {\n  this.disabled = false;\n }\n};\n\ndocument.getElementById("research-button").onclick = async function() {\n this.disabled = true;\n researchStatus.textContent = "Recherche läuft ...";\n\n try {\n  const data = {};\n\n  for (const [name,value] of new FormData(form)) {\n   if (["action","csrf","rgb_hex"].includes(name)) continue;\n   if (!value.trim()) continue;\n\n   data[name] = numericFields.has(name)\n    ? Number(value.replace(",","."))\n    : value;\n  }\n\n  const result = await postJson("./research", data);\n  const lines = [];\n\n  for (const [name,item] of Object.entries(result)) {\n   applyValue(name,item.value);\n   lines.push(name + ": " + item.value +\n    " – " + (item.source_url || ""));\n  }\n\n  researchStatus.textContent =\n   lines.join("\\n") || "Keine weiteren Angaben gefunden.";\n\n } catch(error) {\n  researchStatus.textContent = error.message;\n } finally {\n  this.disabled = false;\n }\n};\n</script>\n'

LABEL_TEMPLATE = '\n<div class="panel no-print">\n<h1>QR-Etiketten</h1>\n<a href="./">Zurück</a>\n<button onclick="window.print()">Drucken</button>\n</div>\n\n{% for chunk in records|batch(30) %}\n<div class="sheet-scroll">\n<div class="sheet">\n{% for item in chunk %}\n<div class="label">\n{{ qr_svg(item.qr_payload)|safe }}\n<div class="rollid">{{ item.roll_number }}</div>\n<div class="brand">Filamentverwaltung</div>\n</div>\n{% endfor %}\n</div>\n</div>\n{% endfor %}\n'
