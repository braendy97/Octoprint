"""Local integration server. Never connects to a real printer."""

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets

from .controller import LevelingController
from .core import load_profile
from .safety import Rejected, SafetyError
from .simulator import SimPrinter

ROOT = Path(__file__).parent


def create_page(token):
    template = (
        ROOT / "templates" / "leveling_tab.jinja2"
    ).read_text(encoding="utf-8")

    if template.count('data-mode="locked"') != 1:
        raise RuntimeError("Unexpected template structure")

    template = template.replace(
        'data-mode="locked"',
        'data-mode="server-simulation"',
        1
    )

    extra = """
    <section class="lv-panel">
      <h3>Simulationssteuerung</h3>
      <p>Nur lokaler Test. Keine Verbindung zum Drucker.</p>
      <div class="lv-actions">
        <button type="button" data-action="settle" disabled>
          Temperatur erreicht (simulieren)
        </button>
        <button type="button" data-action="recover" disabled>
          Gesichertes Mesh wiederherstellen
        </button>
        <button type="button" data-action="reset" disabled>
          Fehlerzustand zuruecksetzen
        </button>
      </div>
    </section>
    """

    end = template.rfind("</section>")

    if end < 0:
        raise RuntimeError("Missing template end")

    template = template[:end] + extra + template[end:]

    profile = json.dumps(
        load_profile(), ensure_ascii=True
    ).replace("<", "\\u003c")

    return (
        '<!doctype html><html lang="de"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="lv-token" content="' + token + '">'
        '<title>Leveling - integrierte Offline-Simulation</title>'
        '<link rel="stylesheet" href="/leveling.css">'
        '</head><body style="font:15px system-ui,sans-serif;margin:16px">'
        + template +
        '<script type="application/json" id="lv-profile">'
        + profile +
        '</script>'
        '<script src="/leveling_server.js" defer></script>'
        '</body></html>'
    )


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    server_version = "LevelingSimulation"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def send_data(self, status, data, content_type):
        if isinstance(data, str):
            data = data.encode("utf-8")

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'"
        )
        self.send_header("Connection", "close")
        self.end_headers()

        self.wfile.write(data)
        self.close_connection = True

    def send_json(self, status, data):
        self.send_data(
            status,
            json.dumps(data, allow_nan=False),
            "application/json; charset=utf-8"
        )

    def correct_host(self):
        return (
            self.headers.get("Host") ==
            self.server.expected_host
        )

    def authorized(self):
        supplied = self.headers.get("X-Leveling-Token", "")

        if not supplied.isascii():
            return False

        return hmac.compare_digest(
            supplied, self.server.token
        )

    def do_GET(self):
        if not self.correct_host():
            self.send_json(403, {"error": "Invalid Host"})
            return

        if self.path == "/":
            self.send_data(
                200,
                create_page(self.server.token),
                "text/html; charset=utf-8"
            )

        elif self.path == "/leveling.css":
            self.send_data(
                200,
                (ROOT / "static/css/leveling.css").read_bytes(),
                "text/css; charset=utf-8"
            )

        elif self.path == "/leveling_server.js":
            self.send_data(
                200,
                (ROOT / "static/js/leveling_server.js").read_bytes(),
                "text/javascript; charset=utf-8"
            )

        elif self.path == "/status":
            if not self.authorized():
                self.send_json(403, {"error": "Forbidden"})
                return

            self.send_json(
                200, self.server.controller.status()
            )

        else:
            self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        if not self.correct_host():
            self.send_json(403, {"error": "Invalid Host"})
            return

        if self.path != "/action":
            self.send_json(404, {"error": "Not found"})
            return

        if (
            not self.authorized()
            or self.headers.get("Origin") != self.server.url
        ):
            self.send_json(403, {"error": "Forbidden"})
            return

        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "JSON required"})
            return

        try:
            length = int(
                self.headers.get("Content-Length", "0")
            )

            if not 0 < length <= 8192:
                raise ValueError("Invalid request size")

            body = json.loads(
                self.rfile.read(length).decode("utf-8")
            )

            if not isinstance(body, dict):
                raise ValueError("Object required")

            if set(body) != {
                "action", "revision", "session", "params"
            }:
                raise ValueError("Invalid request fields")

            if type(body["action"]) is not str:
                raise ValueError("Invalid action")

            if type(body["revision"]) is not int:
                raise ValueError("Invalid revision")

            if (
                body["session"] is not None
                and type(body["session"]) is not str
            ):
                raise ValueError("Invalid session")

            if not isinstance(body["params"], dict):
                raise ValueError("Invalid parameters")

            allowed = self.server.controller.ARGUMENTS.get(
                body["action"]
            )

            if allowed is None or set(body["params"]) != allowed:
                raise ValueError("Invalid action parameters")

        except (ValueError, UnicodeError, TimeoutError):
            self.send_json(
                400, {"error": "Invalid request"}
            )
            return

        controller = self.server.controller

        try:
            state = controller.dispatch(
                body["action"],
                body["revision"],
                body["session"],
                **body["params"]
            )

            self.send_json(200, {
                "ok": True,
                "state": state
            })

        except (Rejected, SafetyError) as exc:
            self.send_json(409, {
                "ok": False,
                "error": str(exc),
                "state": controller.status()
            })

        except Exception:
            self.send_json(500, {
                "ok": False,
                "error": "Simulation controller error",
                "state": controller.status()
            })


def create_server(journal_path, port=0):
    profile = load_profile()

    controller = LevelingController(
        SimPrinter(profile),
        journal_path,
        profile
    )

    server = LocalServer(
        ("127.0.0.1", port),
        Handler
    )

    server.expected_host = (
        "127.0.0.1:" + str(server.server_port)
    )

    server.url = "http://" + server.expected_host
    server.token = secrets.token_urlsafe(32)
    server.controller = controller

    return server


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--port",
        type=int,
        default=8769
    )

    parser.add_argument(
        "--journal",
        required=True,
        type=Path
    )

    args = parser.parse_args()

    with create_server(args.journal, args.port) as server:
        print(
            "SIMULATION_URL=" + server.url,
            flush=True
        )

        print(
            "LIVE_HARDWARE_ENABLED=NO",
            flush=True
        )

        try:
            server.serve_forever()

        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
