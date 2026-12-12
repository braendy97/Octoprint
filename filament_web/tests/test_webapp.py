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
