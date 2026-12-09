"""OctoPrint integration shell.

Hardware mutation is deliberately unavailable in this revision.
"""

import math

import octoprint.plugin
from octoprint.access.permissions import Permissions
from flask import abort, jsonify, request
from flask_login import current_user

from .probe_bridge import ProbeBridge, ProbeError
from .probe_runtime import ProbeRuntime


def check_permission(permission):
    if not current_user.is_authenticated:
        abort(403)

    if not current_user.is_active:
        abort(403)

    if not permission.can():
        abort(403)


def finite_temperature(value):
    if type(value) not in (int, float):
        return None

    return value if math.isfinite(value) else None


class LevelingPlugin(
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.BlueprintPlugin,
    octoprint.plugin.EventHandlerPlugin,
    octoprint.plugin.ShutdownPlugin,
):

    def __init__(self):
        super().__init__()

        self._probe_bridge = ProbeBridge()

        self._probe_runtime = ProbeRuntime(
            lambda: getattr(self, "_printer", None),
            self._probe_bridge,
        )

    def on_event(self, event, payload):
        self._probe_runtime.on_event(event)

    def on_shutdown(self):
        self._probe_runtime.shutdown()

    @octoprint.plugin.BlueprintPlugin.route(
        "/probe", methods=["GET"]
    )
    def probe_status(self):
        check_permission(Permissions.CONTROL)

        return jsonify(
            self._probe_runtime.snapshot()
        )

    @octoprint.plugin.BlueprintPlugin.route(
        "/probe", methods=["POST"]
    )
    def probe_start(self):
        check_permission(Permissions.CONTROL)

        if request.get_json(silent=True) != {}:
            abort(400)

        try:
            result = self._probe_runtime.start()

        except ProbeError:
            return jsonify({
                "ok": False,
                "error": "Diagnostic currently unavailable",
            }), 409

        return jsonify(result), 202

    @octoprint.plugin.BlueprintPlugin.route(
        "/probe/cancel", methods=["POST"]
    )
    def probe_cancel(self):
        check_permission(Permissions.CONTROL)

        if request.get_json(silent=True) != {}:
            abort(400)

        return jsonify({
            "cancelled": self._probe_runtime.cancel(),
        })

    def get_template_configs(self):
        return [
            {
                "type": "tab",
                "name": "Leveling",
                "template": "leveling_tab.jinja2",
                "custom_bindings": True,
            }
        ]

    def get_assets(self):
        return {
            "js": ["js/leveling_octoprint.js"],
            "css": ["css/leveling.css"],
        }

    def is_blueprint_protected(self):
        return True

    def is_blueprint_csrf_protected(self):
        return True

    @octoprint.plugin.BlueprintPlugin.route(
        "/status", methods=["GET"]
    )
    def leveling_status(self):
        check_permission(Permissions.STATUS)

        printer = getattr(self, "_printer", None)

        result = {
            "mode": "hardware-locked",
            "simulation": False,
            "live_enabled": False,
            "state": "LOCKED",
            "operational": False,
            "ready": False,
            "printing": False,
            "paused": False,
            "control_permission": bool(Permissions.CONTROL.can()),
            "temperatures": {},
        }

        if printer is not None:
            result["operational"] = bool(printer.is_operational())
            result["ready"] = bool(printer.is_ready())
            result["printing"] = bool(printer.is_printing())
            result["paused"] = bool(printer.is_paused())

            cached = printer.get_current_temperatures() or {}

            for name in ("tool0", "bed"):
                item = cached.get(name)

                if isinstance(item, dict):
                    result["temperatures"][name] = {
                        "actual": finite_temperature(item.get("actual")),
                        "target": finite_temperature(item.get("target")),
                    }

        return jsonify(result)

    @octoprint.plugin.BlueprintPlugin.route(
        "/action", methods=["POST"]
    )
    def leveling_action(self):
        check_permission(Permissions.CONTROL)

        return jsonify({
            "ok": False,
            "live_enabled": False,
            "error": "Hardwarefreigabe nicht vorhanden",
        }), 423
