import base64
import io
import tempfile
import unittest

from pathlib import Path

from PIL import Image

from filament_web.app import create_app
from filament_core.database import open_database
from filament_core.roll_service import RollService


class WebTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        self.photo_calls = []
        self.research_calls = []

        def photo(images):
            self.photo_calls.append(len(images))
            return {
                "manufacturer": "Synthetic",
                "product_name": "Synthetic PLA",
                "material": "PLA",
                "color": "Blue",
                "density_g_cm3": None,
            }

        def research(product):
            self.research_calls.append(product)

            return {
                "nozzle_min_c": {
                    "value": 190,
                    "source_url":
                        "https://example.invalid/material",
                    "evidence":
                        "Synthetic test evidence",
                }
            }

        self.app = create_app(
            self.root,
            photo_provider=photo,
            research_provider=research,
        )

        self.app.testing = True
        self.client = self.app.test_client()

        self.client.get("/")

        with self.client.session_transaction() as state:
            self.csrf = state["csrf"]

    def post(self, action, **data):
        return self.client.post(
            "/",
            data={
                "csrf": self.csrf,
                "action": action,
                **data,
            },
        )

    def create_product(self):
        response = self.post(
            "product",
            manufacturer="Synthetic",
            product_name="Synthetic PLA",
            material="PLA",
            color="Blue",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            return RollService(
                connection
            ).catalogue.list_products()[0]["id"]

    def register(self, **kwargs):
        product = self.create_product()

        response = self.post(
            "register",
            product_id=str(product),
            **kwargs,
        )

        self.assertEqual(response.status_code, 303)














    def fm09_material_id(self):
        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            return RollService(
                connection
            ).catalogue.list_products()[0]["id"]

    def fm09_edit(self, material_id, **values):
        import re

        url = (
            "/?page=material&id="
            + str(material_id) + "&edit=1"
        )

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        from html.parser import HTMLParser

        class RevisionParser(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.revisions = []

            def handle_starttag(self, tag, attrs):
                values = dict(attrs)

                if (
                    tag == "input"
                    and values.get("type") == "hidden"
                    and values.get("name") == "revision"
                ):
                    self.revisions.append(
                        values.get("value", "")
                    )

        parser = RevisionParser()
        parser.feed(response.get_data(as_text=True))
        parser.close()

        self.assertEqual(len(parser.revisions), 1)

        revision = parser.revisions[0]

        self.assertIsNotNone(
            re.fullmatch(r"[0-9a-f]{64}", revision)
        )

        data = {
            "material_id": str(material_id),
            "revision": revision,
        }

        data.update(values)

        return self.post("material_edit", **data)

    def test_fm09_material_detail_read_only(self):
        self.assertEqual(
            self.fm05_new(density_g_cm3="1.24").status_code,
            303,
        )

        material_id = self.fm09_material_id()
        before = self.fm05_counts()

        response = self.client.get(
            "/?page=material&id=" + str(material_id)
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="material-detail"', response.data)
        self.assertIn(b'id="material-edit-button"', response.data)
        self.assertIn(b"1.24", response.data)
        self.assertIn(b"F0001", response.data)
        self.assertNotIn(b'id="material-edit-form"', response.data)
        self.assertNotIn(b'id="product-form"', response.data)
        self.assertEqual(self.fm05_counts(), before)

    def test_fm09_material_edit_mode(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        material_id = self.fm09_material_id()
        before = self.fm05_counts()

        response = self.client.get(
            "/?page=material&id="
            + str(material_id) + "&edit=1"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="material-edit-form"', response.data)
        self.assertIn(b'name="revision"', response.data)
        self.assertIn(b"Abbrechen", response.data)
        self.assertEqual(self.fm05_counts(), before)

    def test_fm09_material_update_preserves_roll_identity(self):
        self.assertEqual(
            self.fm05_new(
                density_g_cm3="1.24",
                remaining="500",
            ).status_code,
            303,
        )

        material_id = self.fm09_material_id()

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            service = RollService(connection)
            before = service.get_roll("F0001")
            old_properties = (
                service.catalogue.list_properties(material_id)
            )

        response = self.fm09_edit(
            material_id,
            product_name="Corrected PLA",
            density_g_cm3="1,25",
        )

        self.assertEqual(response.status_code, 303)
        self.assertIn("page=material", response.headers["Location"])

        from filament_web.app import material_view

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            service = RollService(connection)
            after = service.get_roll("F0001")
            view = material_view(service, material_id)

            for key in (
                "id", "roll_number", "product_id",
                "remaining_weight_ug", "status",
                "nominal_net_weight_ug", "diameter_um",
            ):
                self.assertEqual(before[key], after[key])

            self.assertEqual(
                view["values"]["product_name"],
                "Corrected PLA",
            )
            self.assertEqual(
                view["values"]["density_g_cm3"],
                1.25,
            )

            for item in old_properties:
                self.assertIn(item, view["properties"])

    def test_fm09_material_clear_optional_preserves_evidence(self):
        self.assertEqual(
            self.fm05_new(density_g_cm3="1.24").status_code,
            303,
        )

        material_id = self.fm09_material_id()

        response = self.fm09_edit(
            material_id,
            density_g_cm3="",
        )

        self.assertEqual(response.status_code, 303)

        from filament_web.app import material_view

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            view = material_view(
                RollService(connection), material_id
            )

            self.assertNotIn(
                "density_g_cm3", view["values"]
            )

            self.assertTrue(any(
                item["property_key"] == "density_g_cm3"
                and item["number_value"] == 1.24
                for item in view["properties"]
            ))

    def test_fm09_material_noop_does_not_add_evidence(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        material_id = self.fm09_material_id()
        before = self.fm05_counts()

        response = self.fm09_edit(
            material_id,
            product_name="Basic PLA",
        )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.fm05_counts(), before)

    def test_fm09_material_invalid_range_rolls_back(self):
        self.assertEqual(
            self.fm05_new(
                nozzle_min_c="190",
                nozzle_max_c="220",
            ).status_code,
            303,
        )

        material_id = self.fm09_material_id()
        before = self.fm05_counts()

        response = self.fm09_edit(
            material_id,
            product_name="Must not persist",
            nozzle_min_c="240",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(b'id="material-edit-form"', response.data)
        self.assertEqual(self.fm05_counts(), before)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            product = RollService(
                connection
            ).catalogue.get_product(material_id)

            self.assertEqual(product["name"], "Basic PLA")

    def test_fm09_shared_manufacturer_confirmation(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        material_id = self.fm09_material_id()

        response = self.fm09_edit(
            material_id,
            manufacturer_url="www.example.invalid",
        )

        self.assertEqual(response.status_code, 400)

        response = self.fm09_edit(
            material_id,
            manufacturer_url="www.example.invalid",
            confirm_manufacturer="yes",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            product = RollService(
                connection
            ).catalogue.get_product(material_id)

            self.assertEqual(
                product["manufacturer_website"],
                "https://www.example.invalid",
            )

    def test_fm09_material_stale_edit_rejected(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        material_id = self.fm09_material_id()

        response = self.fm09_edit(
            material_id,
            revision="0" * 64,
            product_name="Stale update",
        )

        self.assertEqual(response.status_code, 400)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            product = RollService(
                connection
            ).catalogue.get_product(material_id)

            self.assertEqual(product["name"], "Basic PLA")

    def test_fm09_material_search_and_prefill(self):
        self.assertEqual(
            self.fm05_new(density_g_cm3="1.24").status_code,
            303,
        )
        self.assertEqual(
            self.fm05_new(
                product_name="Other PETG",
                material="PETG",
                color="Black",
            ).status_code,
            303,
        )

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            products = RollService(
                connection
            ).catalogue.list_products()

            material_id = next(
                item["id"] for item in products
                if item["name"] == "Basic PLA"
            )

        response = self.client.get(
            "/?page=catalog&q=Turquoise"
        )

        self.assertEqual(response.status_code, 200)
        catalog = response.data.split(
            b'id="material-catalog"', 1
        )[1].split(b"</section>", 1)[0]

        self.assertIn(b"Basic PLA", catalog)
        self.assertNotIn(b"Other PETG", catalog)

        response = self.client.get(
            "/?page=new&product=" + str(material_id)
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="product-form"', response.data)
        self.assertIn(b'1.24', response.data)

    def test_fm09_material_duplicate_identity_rejected(self):
        self.assertEqual(self.fm05_new().status_code, 303)

        first = self.fm09_material_id()

        self.assertEqual(
            self.fm05_new(color="Black").status_code,
            303,
        )

        before = self.fm05_counts()

        response = self.fm09_edit(first, color="Black")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.fm05_counts(), before)



    def fm09_printer_revision(self, printer_id):
        from html.parser import HTMLParser
        import re

        class Parser(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.revisions = []

            def handle_starttag(self, tag, attrs):
                values = dict(attrs)

                if (
                    tag == "input"
                    and values.get("name") == "revision"
                    and values.get("type") == "hidden"
                ):
                    self.revisions.append(
                        values.get("value", "")
                    )

        response = self.client.get(
            "/?page=printer&id="
            + str(printer_id) + "&edit=1"
        )

        self.assertEqual(response.status_code, 200)

        parser = Parser()
        parser.feed(response.get_data(as_text=True))
        parser.close()

        revisions = set(parser.revisions)

        self.assertEqual(len(revisions), 1)
        revision = revisions.pop()

        self.assertIsNotNone(
            re.fullmatch(r"[0-9a-f]{64}", revision)
        )

        return revision

    def fm09_printer_edit(self, printer_id, **values):
        data = {
            "printer_id": str(printer_id),
            "revision": self.fm09_printer_revision(printer_id),
        }
        data.update(values)
        return self.post("printer_edit", **data)

    def test_fm09_printer_detail_read_only(self):
        (p1,n1), *_ = self.fm05_scopes()

        page = self.client.get(
            "/?page=printer&id=" + str(p1)
        )

        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="printer-detail"', page.data)
        self.assertIn(b'id="printer-edit-button"', page.data)
        self.assertNotIn(b'id="printer-edit-form"', page.data)
        self.assertNotIn(b'id="printer-list"', page.data)
        self.assertIn(b"Synthetic Mega X", page.data)

    def test_fm09_printer_edit_mode(self):
        (p1,n1), *_ = self.fm05_scopes()

        response = self.client.get(
            "/?page=printer&id=" + str(p1) + "&edit=1"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="printer-edit-form"', response.data)
        self.assertIn(b'id="new-nozzle-form"', response.data)
        self.assertIn(b"Abbrechen", response.data)

    def test_fm09_printer_update_preserves_profile(self):
        (p1,n1), *_ = self.fm05_scopes()

        self.assertEqual(self.fm05_new().status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            service = RollService(c)
            service.confirm_parameters(
                "F0001", p1, n1,
                {"nozzle_temperature_c": 210},
                confirmed=True,
                confirmed_by="synthetic-user",
            )
            before = service.get_confirmed_parameters(
                "F0001", p1, n1
            )
            nozzles = service.list_nozzles(p1)

        response = self.fm09_printer_edit(
            p1,
            name="Mega X Workshop",
            manufacturer="Anycubic",
            model="Mega X",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            service = RollService(c)
            self.assertEqual(
                service.get_printer(p1)["name"],
                "Mega X Workshop",
            )
            self.assertEqual(service.list_nozzles(p1), nozzles)
            self.assertEqual(
                service.get_confirmed_parameters(
                    "F0001", p1, n1
                ),
                before,
            )

    def test_fm09_printer_duplicate_name_rejected(self):
        (p1,n1), *_ = self.fm05_scopes()

        response = self.fm09_printer_edit(
            p1, name="Synthetic Kobra S1"
        )

        self.assertEqual(response.status_code, 400)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                RollService(c).get_printer(p1)["name"],
                "Synthetic Mega X",
            )

    def test_fm09_printer_stale_revision_rejected(self):
        (p1,n1), *_ = self.fm05_scopes()

        response = self.fm09_printer_edit(
            p1,
            name="Stale edit",
            revision="0" * 64,
        )

        self.assertEqual(response.status_code, 400)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                RollService(c).get_printer(p1)["name"],
                "Synthetic Mega X",
            )

    def test_fm09_nozzle_rename_preserves_identity(self):
        (p1,n1), *_ = self.fm05_scopes()

        with open_database(self.root / "filament.sqlite3") as c:
            before = RollService(c).list_nozzles(p1)[0]

        response = self.post(
            "nozzle_rename",
            printer_id=str(p1),
            nozzle_id=str(n1),
            revision=self.fm09_printer_revision(p1),
            name="Standard nozzle",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            after = RollService(c).list_nozzles(p1)[0]

        expected = dict(before)
        expected["name"] = "Standard nozzle"
        self.assertEqual(after, expected)

    def test_fm09_nozzle_physical_identity_protected(self):
        (p1,n1), (p2,n2) = self.fm05_scopes()[:2]

        with open_database(self.root / "filament.sqlite3") as c:
            before = RollService(c).list_nozzles(p1)

        revision = self.fm09_printer_revision(p1)

        for extra in (
            {"diameter_um": "250"},
            {"nozzle_material": "Steel"},
            {"nozzle_id": str(n2)},
        ):
            data = {
                "printer_id": str(p1),
                "nozzle_id": str(n1),
                "name": "Invalid change",
                "revision": revision,
            }
            data.update(extra)

            self.assertEqual(
                self.post("nozzle_rename", **data).status_code,
                400,
            )

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                RollService(c).list_nozzles(p1), before
            )

    def test_fm09_new_nozzle_separate_configuration(self):
        (p1,n1), *_ = self.fm05_scopes()

        response = self.post(
            "nozzle",
            printer_id=str(p1),
            name="Fine steel",
            diameter_um="250",
            nozzle_material="Steel",
        )

        self.assertEqual(response.status_code, 303)
        self.assertIn("page=printer", response.headers["Location"])

        with open_database(self.root / "filament.sqlite3") as c:
            rows = RollService(c).list_nozzles(p1)

            self.assertEqual(len(rows), 2)
            self.assertEqual(
                {row["diameter_um"] for row in rows},
                {250, 400},
            )
            self.assertEqual(
                next(row for row in rows if row["id"] == n1)
                ["diameter_um"],
                400,
            )

    def test_fm09_kobra_rename_preserves_slots_and_qr(self):
        from filament_web.app import list_kobra_slots

        self.assertEqual(
            self.post(
                "setup_slots", confirmed="yes"
            ).status_code,
            303,
        )

        self.assertEqual(self.fm05_new().status_code, 303)

        self.assertEqual(
            self.post(
                "assign_slot",
                roll_number="F0001",
                slot_code="ACE2",
                confirmed="yes",
            ).status_code,
            303,
        )

        with open_database(self.root / "filament.sqlite3") as c:
            before = list_kobra_slots(c)
            printer_id = before[0]["printer_id"]

        urls = self.client.get(
            "/labels?slots=1&export=urls"
        ).data

        response = self.fm09_printer_edit(
            printer_id,
            name="Kobra S1 Wohnzimmer",
            manufacturer="Anycubic",
            model="Kobra S1",
        )

        self.assertEqual(response.status_code, 303)

        self.assertEqual(
            self.post(
                "setup_slots", confirmed="yes"
            ).status_code,
            303,
        )

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(list_kobra_slots(c), before)
            self.assertEqual(
                len(RollService(c).list_printers()), 1
            )

        self.assertEqual(
            self.client.get(
                "/labels?slots=1&export=urls"
            ).data,
            urls,
        )

        page = self.client.get(
            "/?page=printer&id=" + str(printer_id)
        )
        self.assertIn(b"F0001", page.data)

        self.assertEqual(
            self.client.get("/?slot=ACE2").status_code,
            200,
        )

    def test_fm09_printer_slots_are_not_shown_for_other_printer(self):
        (p1,n1), *_ = self.fm05_scopes()

        self.assertEqual(
            self.post(
                "setup_slots", confirmed="yes"
            ).status_code,
            303,
        )

        response = self.client.get(
            "/?page=printer&id=" + str(p1)
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(
            b'./labels?slots=1',
            response.data,
        )

    def test_fm09_catalog_is_default_page(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="material-catalog"', response.data)
        self.assertIn(b"Basic PLA", response.data)
        self.assertIn(b'id="main-navigation"', response.data)
        self.assertNotIn(b'id="product-form"', response.data)
        self.assertNotIn(b'id="label-range-form"', response.data)

    def test_fm09_registration_is_independent_page(self):
        response = self.client.get("/?page=new")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="product-form"', response.data)
        self.assertIn(b'id="photo-previews"', response.data)
        self.assertNotIn(b'id="material-catalog"', response.data)
        self.assertNotIn(b'id="printer-list"', response.data)

    def test_fm09_printer_page(self):
        self.post("printer", name="Synthetic Printer")
        response = self.client.get("/?page=printers")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="printer-list"', response.data)
        self.assertIn(b"Synthetic Printer", response.data)
        self.assertNotIn(b'id="product-form"', response.data)
        self.assertNotIn(b'id="label-range-form"', response.data)

    def test_fm09_label_page_and_reservation_redirect(self):
        response = self.client.get("/?page=labels")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="label-range-form"', response.data)
        self.assertIn(b'./labels?export=1', response.data)
        self.assertNotIn(b'id="product-form"', response.data)
        self.assertNotIn(b'id="printer-list"', response.data)

        response = self.post("reserve", count="2")
        self.assertEqual(response.status_code, 303)
        self.assertIn("page=labels", response.headers["Location"])

    def test_fm09_label_range_mixed_statuses(self):
        self.post("reserve", count="3")
        self.assertEqual(
            self.fm05_new(
                roll_number="F0001"
            ).status_code, 303
        )
        self.assertEqual(
            self.fm05_new(
                roll_number="F0002"
            ).status_code, 303
        )
        self.assertEqual(
            self.post(
                "archive",
                roll_number="F0002",
                confirmed="yes",
            ).status_code, 303
        )

        before = self.fm05_counts()

        response = self.client.get(
            "/labels?from=F001&to=F0003"
        )

        self.assertEqual(response.status_code, 200)
        for number in ("F0001", "F0002", "F0003"):
            self.assertIn(
                ('class="rollid">' + number + '</div>').encode(),
                response.data
            )

        self.assertEqual(self.fm05_counts(), before)

    def test_fm09_missing_labels_are_not_created(self):
        self.post("reserve", count="2")
        before = self.fm05_counts()

        response = self.client.get(
            "/labels?from=F0001&to=F0004"
        )

        self.assertEqual(response.status_code, 404)
        self.assertIn(b"F0003", response.data)
        self.assertIn(b"F0004", response.data)
        self.assertNotIn(b'class="rollid"', response.data)
        self.assertEqual(self.fm05_counts(), before)

    def test_fm09_invalid_and_excessive_ranges(self):
        before = self.fm05_counts()

        for query in (
            "from=F0003&to=F0001",
            "from=F0001&to=F1001",
            "from=F0000&to=F0001",
            "from=invalid&to=F0001",
            "from=F0001",
            "from=F0001&to=F0002&slots=1",
            "from=F0001&to=F0002&code=F0001",
        ):
            with self.subTest(query=query):
                response = self.client.get("/labels?" + query)
                self.assertEqual(response.status_code, 400)

        self.assertEqual(self.fm05_counts(), before)

    def test_fm09_range_export_and_qr_identity(self):
        from filament_web.app import qr_address

        self.post("reserve", count="3")
        before = self.fm05_counts()

        response = self.client.get(
            "/labels?from=2&to=3&export=urls"
        )

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.data.decode().splitlines(),
            [
                qr_address("roll", "F0002"),
                qr_address("roll", "F0003"),
            ],
        )

        self.assertEqual(self.fm05_counts(), before)

        response = self.client.get("/?scan=F0002")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="product-form"', response.data)
        self.assertIn(b"QR-Etikett F0002 ist frei", response.data)

    def test_fm08_www_manufacturer_website_registration(self):
        response = self.fm05_new(
            manufacturer_url="www.example.invalid"
        )
        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            makers = RollService(
                connection
            ).catalogue.list_manufacturers()

        self.assertEqual(len(makers), 1)
        self.assertEqual(
            makers[0]["website"],
            "https://www.example.invalid",
        )
        self.assertEqual(self.fm05_counts()["spools"], 1)

    def test_fm08_bare_domain_with_path_registration(self):
        response = self.fm05_new(
            manufacturer_url="example.invalid/filament"
        )
        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            makers = RollService(
                connection
            ).catalogue.list_manufacturers()

        self.assertEqual(
            makers[0]["website"],
            "https://example.invalid/filament",
        )

    def test_fm08_existing_http_https_remain_unchanged(self):
        from filament_web.product_validation import clean_product

        for value in (
            "http://www.example.invalid",
            "https://www.example.invalid",
            "https://example.invalid/path?x=1",
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    clean_product(
                        {"manufacturer_url": value}
                    )["manufacturer_url"],
                    value,
                )

    def test_fm08_blank_manufacturer_website_optional(self):
        response = self.fm05_new(manufacturer_url="")
        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            makers = RollService(
                connection
            ).catalogue.list_manufacturers()

        self.assertIsNone(makers[0]["website"])

    def test_fm08_manufacturer_website_security_preserved(self):
        from filament_web.product_validation import clean_product

        for value in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "ftp://example.invalid",
            "https://user:pass@example.invalid",
            "not a website",
            "www.",
            "example.invalid:99999",
            "//example.invalid",
            "example.invalid\\path",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    clean_product(
                        {"manufacturer_url": value}
                    )

        self.fm06_rejected(
            "manufacturer_url",
            manufacturer_url="javascript:alert(1)",
        )

        # Datasheet validation remains unchanged.
        with self.assertRaises(ValueError):
            clean_product(
                {"datasheet_url": "www.example.invalid"}
            )

    def test_fm08_www_manufacturer_website_research(self):
        response = self.fm07_research(
            manufacturer="Synthetic",
            product_name="Basic PLA",
            manufacturer_url="www.example.invalid",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json["field_errors"], {}
        )
        self.assertEqual(len(self.research_calls), 1)
        self.assertEqual(
            self.research_calls[0]["manufacturer_url"],
            "https://www.example.invalid",
        )

    def fm07_research(self, **values):
        return self.client.post(
            "/research",
            json=values,
            headers={"X-Filament-CSRF": self.csrf},
        )

    def test_fm07_research_without_density_or_weight(self):
        before = self.fm05_counts()
        response = self.fm07_research(
            manufacturer="Synthetic",
            product_name="Basic PLA",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.research_calls), 1)
        self.assertNotIn(
            "density_g_cm3", self.research_calls[0]
        )
        self.assertNotIn(
            "net_weight_g", self.research_calls[0]
        )
        self.assertEqual(self.fm05_counts(), before)

    def test_fm07_invalid_optional_ean_does_not_block(self):
        response = self.fm07_research(
            manufacturer="Synthetic",
            product_name="Basic PLA",
            ean="1234567890123",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("ean", response.json["field_errors"])
        self.assertNotIn("ean", self.research_calls[0])

    def test_fm07_invalid_optional_number_is_visible(self):
        response = self.fm07_research(
            manufacturer="Synthetic",
            product_name="Basic PLA",
            density_g_cm3="1.24 g/cm3",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "density_g_cm3", response.json["field_errors"]
        )
        self.assertNotIn(
            "density_g_cm3", self.research_calls[0]
        )

    def test_fm07_german_decimal_value(self):
        response = self.fm07_research(
            manufacturer="Synthetic",
            product_name="Basic PLA",
            density_g_cm3="1,24",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.research_calls[0]["density_g_cm3"], 1.24
        )

    def test_fm07_conflicting_temperature_range(self):
        response = self.fm07_research(
            manufacturer="Synthetic",
            product_name="Basic PLA",
            nozzle_min_c="220",
            nozzle_max_c="190",
        )
        self.assertEqual(response.status_code, 200)
        for field in ("nozzle_min_c", "nozzle_max_c"):
            self.assertIn(field, response.json["field_errors"])
            self.assertNotIn(field, self.research_calls[0])

    def test_fm07_insufficient_identity_no_provider_call(self):
        response = self.fm07_research(material="PLA")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json["code"], "RESEARCH_IDENTITY"
        )
        self.assertIn(
            "manufacturer", response.json["field_errors"]
        )
        self.assertEqual(self.research_calls, [])

    def test_fm07_valid_ean_alone(self):
        response = self.fm07_research(ean="4006381333931")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.research_calls), 1)

    def test_fm07_provider_error_not_product_error(self):
        def fail(product):
            raise ValueError("INVALID_RESULT_FIELDS")

        app = create_app(
            self.root,
            research_provider=fail,
        )
        app.testing = True
        client = app.test_client()
        client.get("/")

        with client.session_transaction() as state:
            csrf = state["csrf"]

        response = client.post(
            "/research",
            json={
                "manufacturer":"Synthetic",
                "product_name":"Basic PLA",
            },
            headers={"X-Filament-CSRF":csrf},
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            response.json["code"], "INVALID_RESULT_FIELDS"
        )

    def fm06_rejected(self, field, **values):
        before = self.fm05_counts()
        response = self.fm05_new(**values)

        self.assertEqual(response.status_code,400)
        self.assertEqual(self.fm05_counts(),before)
        self.assertIn(b'id="registration-errors"',response.data)
        self.assertIn(
            ('data-error-field="' + field + '"').encode(),
            response.data,
        )

        return response

    def test_fm06_required_material_field(self):
        self.fm06_rejected(
            "product_name",product_name=""
        )

    def test_fm06_invalid_density_field(self):
        response = self.fm06_rejected(
            "density_g_cm3",density_g_cm3="1.24 g/cm3"
        )
        self.assertIn(b"Turquoise",response.data)
        self.assertIn(b"1.24 g/cm3",response.data)

    def test_fm06_invalid_temperature_range(self):
        self.fm06_rejected(
            "nozzle_max_c",
            nozzle_min_c="220",
            nozzle_max_c="190",
        )

    def test_fm06_invalid_ean_field(self):
        self.fm06_rejected(
            "ean",ean="1234567890123"
        )

    def test_fm06_invalid_gross_and_tare(self):
        self.fm06_rejected(
            "gross",gross="100",tare="200"
        )

    def test_fm06_estimate_requires_value(self):
        self.fm06_rejected(
            "remaining",estimated="yes"
        )

    def test_fm06_multiple_calibration_errors(self):
        response = self.fm06_rejected(
            "scope",nozzle_temp="210"
        )
        self.assertIn(
            b'data-error-field="confirmed"',
            response.data,
        )

    def fm05_new(self, **overrides):
        data = {
            "manufacturer": "FM05 Synthetic",
            "product_name": "Basic PLA",
            "material": "PLA",
            "color": "Turquoise",
        }
        data.update(overrides)
        return self.post("register_unified", **data)

    def fm05_counts(self):
        with open_database(self.root / "filament.sqlite3") as c:
            return {
                name: c.execute(
                    "SELECT COUNT(*) FROM " + name
                ).fetchone()[0]
                for name in (
                    "manufacturers", "material_products",
                    "spools", "qr_labels", "batches",
                    "product_sources", "product_properties",
                    "calibrations", "calibration_values",
                )
            }

    def fm05_scopes(self):
        with open_database(self.root / "filament.sqlite3") as c:
            service = RollService(c)
            p1 = service.create_printer("Synthetic Mega X")
            p2 = service.create_printer("Synthetic Kobra S1")
            n1 = service.create_nozzle(p1, "0.4 mm", 400)
            n2 = service.create_nozzle(p2, "0.4 mm", 400)
            n3 = service.create_nozzle(p2, "0.25 mm", 250)
            return (p1,n1), (p2,n2), (p2,n3)

    def test_fm05_unified_empty_catalogue(self):
        result = self.fm05_new()
        self.assertEqual(result.status_code, 303)
        self.assertIn("roll=F0001", result.headers["Location"])
        counts = self.fm05_counts()
        self.assertEqual(counts["manufacturers"], 1)
        self.assertEqual(counts["material_products"], 1)
        self.assertEqual(counts["spools"], 1)

    def test_fm05_automatic_material_reuse(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        self.assertEqual(self.fm05_new().status_code, 303)
        counts = self.fm05_counts()
        self.assertEqual(counts["material_products"], 1)
        self.assertEqual(counts["spools"], 2)

    def test_fm05_distinct_colour_not_merged(self):
        self.assertEqual(self.fm05_new().status_code, 303)
        self.assertEqual(
            self.fm05_new(color="Red").status_code, 303
        )
        self.assertEqual(
            self.fm05_counts()["material_products"], 2
        )

    def test_fm05_atomic_rollback_invalid_weight(self):
        before = self.fm05_counts()
        result = self.fm05_new(remaining="-1", batch_code="ABC")
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.fm05_counts(), before)
        self.assertIn(b"Turquoise", result.data)

    def test_fm05_atomic_rollback_invalid_label(self):
        before = self.fm05_counts()
        result = self.fm05_new(roll_number="F9999")
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.fm05_counts(), before)

    def test_fm05_free_label_registration(self):
        self.post("reserve", count="1")
        result = self.fm05_new(
            roll_number="F0001",
            net_weight_g="1000",
            remaining="750",
            estimated="yes",
            batch_code="ABC",
        )
        self.assertEqual(result.status_code, 303)
        self.assertIn("roll=F0001", result.headers["Location"])
        self.assertEqual(self.fm05_counts()["qr_labels"], 1)
        with open_database(self.root / "filament.sqlite3") as c:
            row = RollService(c).get_roll("F0001")
            self.assertEqual(row["nominal_net_weight_ug"], 1000000000)
            self.assertEqual(row["remaining_weight_ug"], 750000000)
            self.assertEqual(row["batch_code"], "ABC")

    def test_fm05_calibration_at_registration(self):
        first, second, third = self.fm05_scopes()
        scope = ":".join(map(str,first))
        result = self.fm05_new(
            scope=scope,
            nozzle_temp="210",
            calibration_kind="heat_tower",
            calibration_date="2026-12-09",
            confirmed="yes",
        )
        self.assertEqual(result.status_code, 303)
        with open_database(self.root / "filament.sqlite3") as c:
            service = RollService(c)
            profile = service.get_confirmed_parameters("F0001",*first)
            self.assertEqual(
                profile["parameters"]["nozzle_temperature_c"]["value"],
                210,
            )
            self.assertEqual(profile["calibration_date"], "2026-12-09")
            self.assertIn("heat_tower", profile["notes"])
            self.assertIsNone(
                service.get_confirmed_parameters("F0001",*second)
            )

    def test_fm05_calibration_requires_confirmation(self):
        first, second, third = self.fm05_scopes()
        before = self.fm05_counts()
        result = self.fm05_new(
            scope=":".join(map(str,first)),
            nozzle_temp="210",
        )
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.fm05_counts(), before)

    def test_fm05_profile_isolation_and_partial_update(self):
        first, second, third = self.fm05_scopes()
        self.assertEqual(self.fm05_new().status_code, 303)

        for scope, temperature in (
            (first,210),(second,205),(third,215)
        ):
            result = self.post(
                "calibration_result",
                roll_number="F0001",
                scope=":".join(map(str,scope)),
                nozzle_temp=str(temperature),
                calibration_kind="heat_tower",
                confirmed="yes",
            )
            self.assertEqual(result.status_code, 303)

        result = self.post(
            "calibration_result",
            roll_number="F0001",
            scope=":".join(map(str,first)),
            flow_percent="98",
            calibration_kind="flow",
            confirmed="yes",
        )
        self.assertEqual(result.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            service = RollService(c)
            for scope, temperature in (
                (first,210),(second,205),(third,215)
            ):
                profile = service.get_confirmed_parameters(
                    "F0001",*scope
                )
                self.assertEqual(
                    profile["parameters"]["nozzle_temperature_c"]["value"],
                    temperature,
                )
                if scope == first:
                    self.assertEqual(
                        profile["parameters"]["flow_percent"]["value"],
                        98,
                    )
                else:
                    self.assertNotIn(
                        "flow_percent",profile["parameters"]
                    )

            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM calibrations "
                    "WHERE status='superseded'"
                ).fetchone()[0],1,
            )

    def test_fm05_invalid_calibration_scope_rolls_back(self):
        first, second, third = self.fm05_scopes()
        before = self.fm05_counts()
        result = self.fm05_new(
            scope=str(first[0])+":"+str(second[1]),
            nozzle_temp="210",
            confirmed="yes",
        )
        self.assertEqual(result.status_code,400)
        self.assertEqual(self.fm05_counts(),before)

    def test_fm05_single_form_and_no_mandatory_catalogue(self):
        page = self.client.get("/?page=new")
        self.assertEqual(page.status_code,200)
        self.assertIn(b'name="action" value="register_unified"',page.data)
        self.assertNotIn(b'name="product_id" required',page.data)
        self.assertEqual(page.data.count(b'id="product-form"'),1)
        self.assertIn(b"Kalibrierungsdrucke",page.data)
        self.assertIn(b'id="photo-previews"',page.data)

    def test_fm05_optional_values_remain_optional(self):
        self.assertEqual(self.fm05_new().status_code,303)
        self.assertEqual(self.fm05_counts()["calibrations"],0)
        with open_database(self.root / "filament.sqlite3") as c:
            row = RollService(c).get_roll("F0001")
            self.assertIsNone(row["remaining_weight_ug"])
            self.assertEqual(row["status"],"active")

    def test_fm05_invalid_calibration_kind_rejected(self):
        first, second, third = self.fm05_scopes()
        self.assertEqual(self.fm05_new().status_code,303)
        before = self.fm05_counts()
        result = self.post(
            "calibration_result",
            roll_number="F0001",
            scope=":".join(map(str,first)),
            calibration_kind="heat_tower",
            flow_percent="98",
            confirmed="yes",
        )
        self.assertEqual(result.status_code,400)
        self.assertEqual(self.fm05_counts(),before)

    def test_fm05_ordinary_nested_transaction_still_rejected(self):
        from filament_core.database import transaction, DatabaseError
        with open_database(self.root / "filament.sqlite3") as c:
            with transaction(c):
                with self.assertRaises(DatabaseError):
                    with transaction(c):
                        pass

    def test_fm05_unified_source_metadata_preserved(self):
        self.assertEqual(
            self.fm05_new(
                nozzle_min_c="190",
                nozzle_max_c="220",
                density_g_cm3="1.24",
            ).status_code,303,
        )
        with open_database(self.root / "filament.sqlite3") as c:
            service = RollService(c)
            product = service.catalogue.list_products()[0]
            props = service.catalogue.list_properties(product["id"])
            keys = {item["property_key"] for item in props}
            self.assertTrue({
                "nozzle_min_c","nozzle_max_c","density_g_cm3"
            } <= keys)

    def test_fm04_free_qr_scan_is_read_only(self):
        self.post("reserve", count="1")
        response = self.client.get("/?scan=F0001")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"QR-Etikett F0001 ist frei", response.data)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM spools").fetchone()[0],
                0,
            )

        self.assertEqual(
            self.client.get("/?scan=F9999").status_code, 404
        )

    def test_fm04_qr_payload_is_real_url(self):
        from filament_web.app import qr_address
        from filament_web.presentation import qr_svg

        self.post("reserve", count="1")
        expected = (
            "http://192.168.2.61:8123/app/"
            "local_filamentverwaltung?fm_roll=F0001"
        )

        self.assertEqual(qr_address("roll", "F0001"), expected)
        response = self.client.get("/labels?code=F0001")
        self.assertIn(expected.encode(), response.data)
        self.assertIn(qr_svg(expected).encode(), response.data)

        self.assertEqual(
            self.client.get("/labels?export=urls").data.decode(),
            expected,
        )
        self.assertEqual(
            self.client.get(
                "/labels?panel=https://example.invalid"
            ).status_code,
            400,
        )

    def test_fm04_material_preserves_scanned_roll(self):
        self.post("reserve", count="1")

        response = self.post(
            "product",
            manufacturer="FM04 Synthetic",
            product_name="Test PLA",
            material="PLA",
            scan_code="F0001",
        )

        self.assertEqual(response.status_code, 303)
        self.assertIn("scan=F0001", response.headers["Location"])

    def test_fm04_slot_setup_is_idempotent(self):
        for _ in range(2):
            response = self.post("setup_slots", confirmed="yes")
            self.assertEqual(response.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM feeder_slots"
                ).fetchone()[0], 5
            )

        response = self.client.get("/labels?slots=1&export=urls")
        self.assertEqual(response.status_code, 200)
        urls = response.data.decode().splitlines()
        self.assertEqual(len(urls), 5)
        self.assertTrue(any("fm_slot=ACE4" in url for url in urls))
        self.assertTrue(any("fm_slot=EXT" in url for url in urls))

    def test_fm04_double_scan_needs_confirmation(self):
        self.register(remaining="0")
        self.post("setup_slots", confirmed="yes")

        self.assertEqual(
            self.client.get("/?slot=ACE2").status_code, 200
        )

        response = self.client.get("/?scan=F0001")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"pending-slot", response.data)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM slot_assignments"
                ).fetchone()[0], 0
            )

        response = self.post(
            "assign_slot", roll_number="F0001", slot_code="ACE2"
        )
        self.assertEqual(response.status_code, 400)

        response = self.post(
            "assign_slot", roll_number="F0001",
            slot_code="ACE2", confirmed="yes"
        )
        self.assertEqual(response.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM slot_assignments "
                    "WHERE released_at IS NULL"
                ).fetchone()[0], 1
            )

        with self.client.session_transaction() as state:
            self.assertNotIn("fm_pending_slot", state)

    def test_fm04_replacement_move_and_archive_history(self):
        product = self.create_product()

        for _ in range(2):
            response = self.post("register", product_id=str(product))
            self.assertEqual(response.status_code, 303)

        self.post("setup_slots", confirmed="yes")

        for roll, slot in (
            ("F0001", "ACE1"),
            ("F0002", "ACE1"),
            ("F0002", "ACE2"),
            ("F0002", "ACE2"),
        ):
            response = self.post(
                "assign_slot", roll_number=roll,
                slot_code=slot, confirmed="yes"
            )
            self.assertEqual(response.status_code, 303)

        response = self.post(
            "archive", roll_number="F0002", confirmed="yes"
        )
        self.assertEqual(response.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM slot_assignments"
                ).fetchone()[0], 3
            )
            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM slot_assignments "
                    "WHERE released_at IS NULL"
                ).fetchone()[0], 0
            )
            service = RollService(c)
            self.assertEqual(service.get_roll("F0001")["status"], "active")
            self.assertEqual(service.get_roll("F0002")["status"], "archived")

        response = self.post(
            "assign_slot", roll_number="F0002",
            slot_code="ACE1", confirmed="yes"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self.client.get("/?scan=F0002").status_code, 200
        )

    def test_fm04_unload_and_session_isolation(self):
        self.register()
        self.post("setup_slots", confirmed="yes")
        self.client.get("/?slot=EXT")

        other = self.app.test_client()
        self.assertNotIn(
            b'id="pending-slot"',
            other.get("/?scan=F0001").data,
        )

        response = self.post(
            "assign_slot", roll_number="F0001",
            slot_code="EXT", confirmed="yes"
        )
        self.assertEqual(response.status_code, 303)

        response = self.post(
            "assign_slot", roll_number="F0001",
            slot_code="", confirmed="yes"
        )
        self.assertEqual(response.status_code, 303)

        with open_database(self.root / "filament.sqlite3") as c:
            self.assertEqual(
                c.execute(
                    "SELECT COUNT(*) FROM slot_assignments "
                    "WHERE released_at IS NULL"
                ).fetchone()[0], 0
            )
            self.assertEqual(
                RollService(c).get_roll("F0001")["status"], "active"
            )

    def test_index(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Filamentverwaltung", response.data)

    def test_csrf_required(self):
        response = self.client.post(
            "/", data={"action": "reserve", "count": "1"}
        )

        self.assertEqual(response.status_code, 403)

    def test_registration_without_weight_or_density(self):
        self.register()

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            row = RollService(connection).get_roll(
                "F0001"
            )

            self.assertIsNone(row["remaining_weight_ug"])
            self.assertEqual(row["status"], "active")

    def test_registration_zero_balance_active(self):
        self.register(remaining="0")

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            service = RollService(connection)

            self.assertEqual(
                service.get_roll("F0001")["status"],
                "active",
            )

    def test_label_reservation_export_and_qr(self):
        response = self.post("reserve", count="3")
        self.assertEqual(response.status_code, 303)

        response = self.client.get(
            "/labels?export=1"
        )

        self.assertEqual(
            response.data.decode(),
            "F0001\nF0002\nF0003",
        )

        self.assertIn(
            b"<svg",
            self.client.get("/labels").data,
        )

    def test_free_label_assignment(self):
        self.post("reserve", count="3")
        self.register(roll_number="F0003")

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            service = RollService(connection)

            self.assertEqual(
                service.labels.export_free_numbers(),
                "F0001\nF0002",
            )

    def test_archive_confirmation(self):
        self.register()

        response = self.post(
            "archive", roll_number="F0001"
        )

        self.assertEqual(response.status_code, 400)

        response = self.post(
            "archive",
            roll_number="F0001",
            confirmed="yes",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            row = RollService(connection).get_roll(
                "F0001"
            )

            self.assertEqual(row["status"], "archived")

    def test_manual_correction(self):
        self.register()

        response = self.post(
            "correct",
            roll_number="F0001",
            remaining="123,5",
            estimated="yes",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            row = RollService(connection).get_roll(
                "F0001"
            )

            self.assertEqual(
                row["remaining_weight_ug"],
                123500000,
            )

    def test_multi_photo_uses_original_cleaning(self):
        stream = io.BytesIO()

        Image.new("RGB", (20, 20)).save(
            stream, format="PNG"
        )

        encoded = base64.b64encode(
            stream.getvalue()
        ).decode()

        response = self.client.post(
            "/photo",
            json={
                "images": [
                    encoded, encoded, encoded, encoded
                ]
            },
            headers={
                "X-Filament-CSRF": self.csrf
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.photo_calls, [4])

    def test_invalid_photo_rejected(self):
        response = self.client.post(
            "/photo",
            json={"images": ["invalid"]},
            headers={
                "X-Filament-CSRF": self.csrf
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.photo_calls, [])

    def test_research_provider_and_evidence(self):
        response = self.client.post(
            "/research",
            json={
                "manufacturer": "Synthetic",
                "product_name": "Synthetic PLA",
                "material": "PLA",
            },
            headers={
                "X-Filament-CSRF": self.csrf
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.research_calls), 1)

        response = self.post(
            "product",
            manufacturer="Synthetic",
            product_name="Synthetic PLA",
            material="PLA",
            nozzle_min_c="190",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            row = connection.execute(
                "SELECT source_kind FROM product_sources"
            ).fetchone()

            self.assertEqual(row[0], "research")

    def test_confirm_manual_parameters(self):
        self.register()

        self.assertEqual(
            self.post(
                "printer", name="Synthetic printer"
            ).status_code,
            303,
        )

        self.assertEqual(
            self.post(
                "nozzle",
                printer_id="1",
                name="0.4 mm",
                diameter_um="400",
            ).status_code,
            303,
        )

        response = self.post(
            "parameters",
            roll_number="F0001",
            scope="1:1",
            nozzle_temp="210",
            bed_temp="60",
            confirmed="yes",
        )

        self.assertEqual(response.status_code, 303)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            value = RollService(
                connection
            ).get_confirmed_parameters(
                "F0001", 1, 1
            )

            self.assertEqual(
                value["parameters"][
                    "nozzle_temperature_c"
                ]["value"],
                210,
            )

            self.assertIsNone(
                value["calibration_date"]
            )

    def test_duplicate_product_not_created(self):
        self.create_product()

        response = self.post(
            "product",
            manufacturer="Synthetic",
            product_name="Synthetic PLA",
            material="PLA",
            color="Blue",
        )

        self.assertEqual(response.status_code, 409)

        with open_database(
            self.root / "filament.sqlite3"
        ) as connection:
            self.assertEqual(
                len(
                    RollService(connection)
                    .catalogue.list_products()
                ),
                1,
            )

    def test_user_text_is_html_escaped(self):
        self.post(
            "product",
            manufacturer="Synthetic",
            product_name="<script>alert(1)</script>",
            material="PLA",
        )

        self.register()

        response = self.client.get("/")

        self.assertNotIn(
            b"<script>alert(1)</script>",
            response.data,
        )


if __name__ == "__main__":
    unittest.main()
