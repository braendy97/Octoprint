"""Offline HA runtime tests with synthetic configuration only."""

import base64
import io
import json
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from PIL import Image

from ha_package.template import runtime
from ha_package.build_bundle import (
    build,
    validate_config,
)
from filament_core.database import open_database
from filament_core.roll_service import RollService


SUPERVISOR = {
    "REMOTE_ADDR": "172.30.32.2",
    "HTTP_X_REMOTE_USER_ID": "synthetic-ha-user",
}


class HaRuntimeTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="filament-ha-test-"
        )

        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        self.data = self.root / "private"

        self.app = runtime.build_app(
            self.data,
            {},
        )

        self.app.testing = True

        self.client = self.app.test_client()

    def get(self, url="/", **kwargs):
        return self.client.get(
            url,
            environ_overrides=SUPERVISOR,
            **kwargs,
        )

    def csrf(self):
        self.assertEqual(
            self.get().status_code,
            200,
        )

        with self.client.session_transaction() as state:
            return state["csrf"]

    def post(self, action, **data):
        token = self.csrf()

        return self.client.post(
            "/",
            data={
                "csrf": token,
                "action": action,
                **data,
            },
            environ_overrides=SUPERVISOR,
        )

    def test_ingress_supervisor_allowed(self):
        response = self.get()

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertIn(
            b"Filamentverwaltung",
            response.data,
        )

    def test_direct_lan_access_denied(self):
        response = self.client.get(
            "/",
            environ_overrides={
                "REMOTE_ADDR": "192.168.2.50",
                "HTTP_X_REMOTE_USER_ID":
                    "synthetic-ha-user",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

    def test_forwarded_ip_spoofing_denied(self):
        response = self.client.get(
            "/",
            environ_overrides={
                "REMOTE_ADDR": "192.168.2.50",
                "HTTP_X_FORWARDED_FOR":
                    "172.30.32.2",
                "HTTP_X_REMOTE_USER_ID":
                    "synthetic-ha-user",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

    def test_missing_ha_identity_denied(self):
        response = self.client.get(
            "/",
            environ_overrides={
                "REMOTE_ADDR": "172.30.32.2",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

    def test_unauthorized_mutation_denied(self):
        token = self.csrf()

        response = self.client.post(
            "/",
            data={
                "csrf": token,
                "action": "reserve",
                "count": "5",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

        with open_database(
            self.data / "filament.sqlite3"
        ) as connection:
            self.assertEqual(
                RollService(
                    connection
                ).labels.list_free_labels(),
                [],
            )

    def test_csrf_required_through_ingress(self):
        response = self.client.post(
            "/",
            data={
                "action": "reserve",
                "count": "2",
            },
            environ_overrides=SUPERVISOR,
        )

        self.assertEqual(
            response.status_code,
            403,
        )

    def test_relative_redirects(self):
        response = self.post(
            "reserve",
            count="2",
        )

        self.assertEqual(
            response.status_code,
            303,
        )

        self.assertEqual(
            response.headers["Location"],
            "./?page=labels",
        )

        # Keep redirects relative for Home Assistant ingress.
        self.assertTrue(
            response.headers["Location"].startswith("./")
        )

        # Verify the authenticated destination itself.
        destination = self.get("/?page=labels")

        self.assertEqual(destination.status_code, 200)
        self.assertIn(
            b'id="label-range-form"',
            destination.data,
        )

        self.assertNotIn(
            b'id="product-form"',
            destination.data,
        )

        with open_database(
            self.data / "filament.sqlite3"
        ) as connection:
            self.assertEqual(
                len(
                    RollService(connection)
                    .labels.list_free_labels()
                ),
                2,
            )

    def test_persistent_data_after_app_restart(self):
        self.assertEqual(
            self.post(
                "reserve",
                count="3",
            ).status_code,
            303,
        )

        key_before = self.app.secret_key

        restarted = runtime.build_app(
            self.data,
            {},
        )

        self.assertEqual(
            restarted.secret_key,
            key_before,
        )

        response = restarted.test_client().get(
            "/labels?export=1",
            environ_overrides=SUPERVISOR,
        )

        self.assertEqual(
            response.data.decode(),
            "F0001\nF0002\nF0003",
        )

    def test_ai_disabled_by_default(self):
        readiness = self.app.extensions[
            "filament_ai_readiness"
        ]

        self.assertEqual(
            readiness,
            {
                "photo": False,
                "research": False,
            },
        )

        self.assertFalse(
            (self.data / "gemini.json").exists()
        )

        self.assertFalse(
            (self.data / "tavily.json").exists()
        )

    def test_manual_roll_entry_without_ai(self):
        self.assertEqual(
            self.post(
                "product",
                manufacturer="Synthetic",
                product_name="Test PLA",
                material="PLA",
            ).status_code,
            303,
        )

        self.assertEqual(
            self.post(
                "register",
                product_id="1",
            ).status_code,
            303,
        )

        with open_database(
            self.data / "filament.sqlite3"
        ) as connection:
            self.assertEqual(
                RollService(
                    connection
                ).get_roll("F0001")["status"],
                "active",
            )

    def test_invalid_optional_config_nonblocking(self):
        app = runtime.build_app(
            self.data,
            {
                "photo_enabled": True,
                "gemini_model": "invalid-model",
            },
        )

        self.assertFalse(
            app.extensions[
                "filament_ai_readiness"
            ]["photo"]
        )

        response = app.test_client().get(
            "/",
            environ_overrides=SUPERVISOR,
        )

        self.assertEqual(
            response.status_code,
            200,
        )

    def test_generated_ai_config_and_disable(self):
        options = {
            "photo_enabled": True,
            "research_enabled": True,
            "gemini_api_key": "synthetic-key",
            "gemini_model": "models/gemini-test",
            "tavily_api_key": "tvly-test",
            "research_monthly_limit": 30,
            "research_product_limit": 2,
        }

        readiness = runtime.configure_ai(
            self.data,
            options,
        )

        self.assertEqual(
            readiness,
            {
                "photo": True,
                "research": True,
            },
        )

        gemini = json.loads(
            (
                self.data / "gemini.json"
            ).read_text(encoding="utf-8")
        )

        self.assertIs(
            gemini["google_search_enabled"],
            False,
        )

        runtime.configure_ai(
            self.data,
            {},
        )

        self.assertFalse(
            (self.data / "gemini.json").exists()
        )

        self.assertFalse(
            (self.data / "tavily.json").exists()
        )

    def test_ha_identity_change_invalidates_csrf(self):
        token = self.csrf()

        response = self.client.post(
            "/",
            data={
                "csrf": token,
                "action": "reserve",
                "count": "2",
            },
            environ_overrides={
                "REMOTE_ADDR": "172.30.32.2",
                "HTTP_X_REMOTE_USER_ID":
                    "different-ha-user",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

    def test_parameter_confirmation_records_ha_identity(self):
        self.assertEqual(
            self.post(
                "product",
                manufacturer="Synthetic",
                product_name="Test PLA",
                material="PLA",
            ).status_code,
            303,
        )

        self.assertEqual(
            self.post(
                "register",
                product_id="1",
            ).status_code,
            303,
        )

        self.assertEqual(
            self.post(
                "printer",
                name="Synthetic printer",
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

        self.assertEqual(
            self.post(
                "parameters",
                roll_number="F0001",
                scope="1:1",
                nozzle_temp="210",
                confirmed="yes",
            ).status_code,
            303,
        )

        with open_database(
            self.data / "filament.sqlite3"
        ) as connection:

            value = RollService(
                connection
            ).get_confirmed_parameters(
                "F0001", 1, 1
            )

            self.assertEqual(
                value["confirmed_by"],
                "ha:synthetic-ha-user",
            )

    def test_configured_photo_provider_mocked(self):
        options = {
            "photo_enabled": True,
            "gemini_api_key": "synthetic-key",
            "gemini_model": "models/gemini-test",
        }

        with patch.object(
            runtime,
            "mv_photo_gemini",
            return_value={
                "material": "PLA",
            },
        ) as provider:

            app = runtime.build_app(
                self.data,
                options,
            )

            client = app.test_client()

            client.get(
                "/",
                environ_overrides=SUPERVISOR,
            )

            with client.session_transaction() as state:
                token = state["csrf"]

            stream = io.BytesIO()

            Image.new(
                "RGB", (20, 20)
            ).save(
                stream, format="PNG"
            )

            encoded = base64.b64encode(
                stream.getvalue()
            ).decode("ascii")

            response = client.post(
                "/photo",
                json={
                    "images": [
                        encoded,
                        encoded,
                    ]
                },
                headers={
                    "X-Filament-CSRF": token,
                },
                environ_overrides=SUPERVISOR,
            )

            self.assertEqual(
                response.status_code,
                200,
            )

            provider.assert_called_once()

            self.assertEqual(
                len(provider.call_args.args[0]),
                2,
            )

    def test_bundle_reproducibility(self):
        source = (
            Path(__file__).resolve().parents[2]
        )

        first = build(
            source,
            self.root / "bundle-one",
            "1" * 40,
        )

        second = build(
            source,
            self.root / "bundle-two",
            "1" * 40,
        )

        self.assertEqual(
            first["sha256"],
            second["sha256"],
        )

        self.assertTrue(
            first["verified"]
        )

        self.assertFalse(
            first["credentials_included"]
        )

    def test_config_forbids_host_ports(self):
        config_path = (
            Path(__file__).resolve()
            .parents[1]
            / "template"
            / "config.template.json"
        )

        config = json.loads(
            config_path.read_text(
                encoding="utf-8"
            )
        )

        validate_config(config)

        config["ports"] = {
            "8099/tcp": 8099,
        }

        with self.assertRaises(RuntimeError):
            validate_config(config)


if __name__ == "__main__":
    unittest.main()
