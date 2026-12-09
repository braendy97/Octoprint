import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import (
    Request, build_opener, ProxyHandler
)

from plugin.leveling.local_server import create_server


class HTTPTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)

        self.server = create_server(
            Path(temp.name) / "journal.json"
        )

        self.thread = Thread(
            target=self.server.serve_forever,
            daemon=True
        )

        self.thread.start()

        self.addCleanup(self.close_server)

        self.url = self.server.url

        self.opener = build_opener(
            ProxyHandler({})
        )

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path, body=None, headers=None):
        values = {
            "X-Leveling-Token": self.server.token,
            "Origin": self.url,
        }

        if headers:
            values.update(headers)

        data = None

        if body is not None:
            data = json.dumps(body).encode("utf-8")
            values["Content-Type"] = "application/json"

        request = Request(
            self.url + path,
            data=data,
            headers=values
        )

        try:
            with self.opener.open(
                request, timeout=10
            ) as response:
                return (
                    response.status,
                    response.read().decode("utf-8")
                )

        except HTTPError as exc:
            return (
                exc.code,
                exc.read().decode("utf-8")
            )

    def status(self):
        code, result = self.request("/status")

        self.assertEqual(code, 200)

        return json.loads(result)

    def body(self, action_name, **params):
        status = self.status()

        return {
            "action": action_name,
            "revision": status["revision"],
            "session": status["session"],
            "params": params
        }

    def act(self, action_name, **params):
        code, result = self.request(
            "/action",
            self.body(action_name, **params)
        )

        self.assertEqual(code, 200, result)

        return json.loads(result)["state"]

    def test_loopback_only(self):
        self.assertEqual(
            self.server.server_address[0],
            "127.0.0.1"
        )

    def test_initial_status(self):
        state = self.status()

        self.assertTrue(state["simulation"])
        self.assertFalse(state["live_enabled"])
        self.assertFalse(state["mesh_saved"])
        self.assertEqual(state["state"], "IDLE")

    def test_page(self):
        code, page = self.request("/")

        self.assertEqual(code, 200)

        self.assertIn(
            'data-mode="server-simulation"', page
        )

        self.assertIn(
            '/leveling_server.js', page
        )

    def test_invalid_token(self):
        code, _ = self.request(
            "/status",
            headers={"X-Leveling-Token": "invalid"}
        )

        self.assertEqual(code, 403)

    def test_wrong_origin(self):
        code, _ = self.request(
            "/action",
            self.body("start_four"),
            headers={"Origin": "http://example.invalid"}
        )

        self.assertEqual(code, 403)
        self.assertEqual(self.status()["state"], "IDLE")

    def test_wrong_host(self):
        code, _ = self.request(
            "/status",
            headers={"Host": "example.invalid"}
        )

        self.assertEqual(code, 403)

    def test_stale_revision(self):
        body = self.body("start_four")

        code, _ = self.request("/action", body)
        self.assertEqual(code, 200)

        code, _ = self.request("/action", body)
        self.assertEqual(code, 409)

        self.assertEqual(
            self.status()["point"], 0
        )

    def test_unknown_action(self):
        code, _ = self.request(
            "/action",
            self.body("raw_gcode")
        )

        self.assertEqual(code, 400)

        self.assertEqual(
            self.server.controller.printer.commands,
            []
        )

    def test_four_workflow(self):
        self.act("start_four")

        self.assertEqual(
            self.act("next")["position"],
            [295, 15, 0]
        )

        self.assertEqual(
            self.act("corner", name="M")["position"],
            [155, 155, 0]
        )

        self.assertEqual(
            self.act("finish_four")["state"],
            "FINISHED"
        )

    def test_mesh_workflow(self):
        self.act("start_mesh")
        self.act("step", value="0.01")

        self.act("adjust", direction=1)

        state = self.act("confirm")

        self.assertEqual(
            state["draft_values"],
            [[0, 0, 0.21]]
        )

        for _ in range(24):
            self.act("confirm")

        state = self.status()

        self.assertTrue(state["mesh_complete"])
        self.assertEqual(len(state["draft_values"]), 25)

        state = self.act("save")

        self.assertTrue(state["mesh_saved"])
        self.assertTrue(state["mesh_trusted"])
        self.assertFalse(state["mesh_active"])

        self.assertTrue(
            self.act("activate")["mesh_active"]
        )

        self.assertFalse(
            self.act("deactivate")["mesh_active"]
        )

    def test_temperature_workflow(self):
        state = self.act(
            "heat", tool=190, bed=60
        )

        self.assertFalse(
            state["temperature_stable"]
        )

        code, _ = self.request(
            "/action",
            self.body("start_mesh")
        )

        self.assertEqual(code, 409)

        self.assertTrue(
            self.act("settle_simulation")[
                "temperature_stable"
            ]
        )

        self.assertEqual(
            self.act("cool")["target_temperatures"],
            [0, 0]
        )

    def test_invalid_parameters(self):
        code, _ = self.request(
            "/action",
            self.body("start_mesh", unexpected=True)
        )

        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
