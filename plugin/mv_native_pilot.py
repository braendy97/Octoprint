"""Explicit, single-job OctoPrint native pilot registration.

This module is not installed or enabled by repository tests.
The factory requires a verified deployment bundle.
"""

import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import sys
from pathlib import Path

import octoprint.plugin


LOGGER = logging.getLogger("octoprint.plugins.mv_native_pilot")

MODULE_NAMES = (
    "material_core",
    "spoolmanager_adapter",
    "print_material_policy",
    "calibration_contract",
    "material_preflight",
    "calibrated_preflight",
    "print_gcode_inspector",
    "verified_file_preflight",
    "offset_lifecycle",
    "offset_journal",
    "offset_controller",
    "native_pilot",
)

APPROVED_PATH = "AI3MX_Schl\u00fcsselanh\u00e4nger.gcode"

APPROVED_SHA256 = (
    "cf2ebb7f56d22b2af2f65d5ed671cfba3"
    "55c4aa71661b5f57b5c2c49de416f04"
)

APPROVED_SPOOL_ID = 1

OFFSET_SETTINGS = (
    "toolOffsetEnabled",
    "bedOffsetEnabled",
    "enclosureOffsetEnabled",
)

BUNDLE = (
    Path.home()
    / ".config/octoprint-materialverwaltung"
    / "native-pilot-D4"
)

FACTORY_PRINTER = None


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_native_sources():

    if importlib.metadata.version("OctoPrint") != "2.0.3":
        raise RuntimeError("NATIVE_OCTOPRINT_VERSION_CHANGED")

    spec = importlib.util.find_spec("octoprint")
    root = Path(list(spec.submodule_search_locations)[0])

    expected = {
        "printer/standard.py":
            "3311730199fafec48841514c1a80eda27d8aa10c8e1084045db868c74b144443",
        "plugins/serial_connector/connector.py":
            "b5f3d1f18570242447885dab5bf67b0edbb53e81be50811f7c4f218453de3f9c",
        "plugins/serial_connector/serial_comm.py":
            "35e85787edfd0f61f93a48170926314f207e37f6047b5e55957f0a6a95333e0f",
        "server/__init__.py":
            "98f347e9e892cb5b11a1ccfd47e727588ad846656038232d3255ce2579222b7f",
    }

    for name, value in expected.items():
        if digest(root / name) != value:
            raise RuntimeError("NATIVE_SOURCE_CHANGED:" + name)


def load_bundle(bundle):

    bundle = Path(bundle)

    manifest_path = bundle / "manifest.json"

    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RuntimeError("PILOT_MANIFEST_REQUIRED")

    manifest = json.loads(
        manifest_path.read_text(encoding="utf-8")
    )

    if manifest.get("approval") != {
        "path": APPROVED_PATH,
        "sha256": APPROVED_SHA256,
        "spool_id": APPROVED_SPOOL_ID,
    }:
        raise RuntimeError("PILOT_APPROVAL_MISMATCH")

    hashes = manifest.get("helpers") or {}

    if set(hashes) != set(MODULE_NAMES):
        raise RuntimeError("PILOT_HELPER_SET_INVALID")

    result = {}

    for name in MODULE_NAMES:

        path = bundle / "modules" / (name + ".py")

        if path.is_symlink() or not path.is_file():
            raise RuntimeError("PILOT_HELPER_MISSING:" + name)

        if digest(path) != hashes[name]:
            raise RuntimeError("PILOT_HELPER_HASH_MISMATCH:" + name)

        key = "mv_native_pilot_" + name

        spec = importlib.util.spec_from_file_location(
            key, path
        )

        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        spec.loader.exec_module(module)

        result[name] = module

    return result


def build_printer_type(
    components,
    uploads,
    registry_path,
    journal_path,
    attempt_path,
    modules,
    base_type,
    reader_type,
):

    manager = components["plugin_manager"]

    native = modules["native_pilot"]
    verified = modules["verified_file_preflight"]
    lifecycle = modules["offset_lifecycle"]
    journal = modules["offset_journal"]
    controller = modules["offset_controller"]

    approval = native.PilotApproval(
        APPROVED_PATH,
        APPROVED_SHA256,
        APPROVED_SPOOL_ID,
    )

    def spool_plugin():

        info = manager.get_plugin_info(
            "SpoolManager",
            require_enabled=True,
        )

        implementation = (
            info.implementation
            if info is not None
            else None
        )

        if implementation is None:
            raise RuntimeError("SPOOLMANAGER_UNAVAILABLE")

        return implementation

    def external_offsets():

        settings = spool_plugin()._settings

        values = [
            settings.get_boolean([name])
            for name in OFFSET_SETTINGS
        ]

        if any(type(value) is not bool for value in values):
            raise RuntimeError("OFFSET_SETTINGS_UNKNOWN")

        return any(values)

    def registry_reader():

        path = Path(registry_path)

        if path.is_symlink() or not path.is_file():
            raise RuntimeError("ROLL_REGISTRY_UNAVAILABLE")

        return json.loads(
            path.read_text(encoding="utf-8")
        )

    class PilotSource(verified.ReadOnlyJobSource):

        def capture_spool(self):

            selection, model, registry, calibration = (
                super().capture_spool()
            )

            if (
                model.get("code") != "F0001"
                or selection.spool.database_id != 1
                or calibration.confirmed is not True
                or calibration.nozzle_temperature != 210
            ):
                raise ValueError("PILOT_CALIBRATION_CHANGED")

            return selection, model, registry, calibration

        def read_plan(self, job, expected, offsets):

            result = super().read_plan(
                job, expected, offsets
            )

            if result.status == "READY_OFFLINE" and (
                result.tool_offset != 10
                or result.bed_offset != 0
            ):
                raise ValueError("PILOT_OFFSET_CHANGED")

            return result

    def source_factory(printer):

        if external_offsets() is not False:
            raise RuntimeError("EXTERNAL_OFFSETS_ENABLED")

        return PilotSource(
            file_manager=components["file_manager"],
            upload_root=uploads,
            spool_plugin=spool_plugin(),
            registry_reader=registry_reader,
            external_offsets_reader=external_offsets,
            lifecycle=lifecycle,
            material_core=modules["material_core"],
            adapter=modules["spoolmanager_adapter"],
            policy=modules["print_material_policy"],
            calibration_contract=modules["calibration_contract"],
            material_preflight=modules["material_preflight"],
            calibrated_preflight=modules["calibrated_preflight"],
            strict_inspector=modules["print_gcode_inspector"],
            tool_limits=(190, 230),
            bed_limits=(40, 80),
        )

    def controller_factory(printer, source):

        port = controller.NativeOffsetPort(
            printer, external_offsets
        )

        if port.is_idle() is not True:
            raise RuntimeError("NATIVE_PRINTER_NOT_IDLE")

        # A persistent single-use marker also prevents
        # replay after a service restart.
        fd = os.open(
            attempt_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )

        with os.fdopen(fd, "wb") as stream:
            stream.write(
                approval.sha256.encode("ascii")
            )
            stream.flush()
            os.fsync(stream.fileno())

        journal.sync_directory(
            Path(attempt_path).parent
        )

        return controller.Controller(
            lifecycle,
            journal,
            Path(journal_path),
            port,
            native_mode=True,
        )

    return native.make_pilot_printer(
        base_type,
        approval,
        source_factory,
        controller_factory,
        verified.NativeDispatchSession,
        reader_type,
    )


def printer_factory(components):

    global FACTORY_PRINTER

    enabled = BUNDLE / "enabled"

    if not enabled.is_file() or enabled.is_symlink():
        return None

    verify_native_sources()

    modules = load_bundle(BUNDLE)

    from octoprint.settings import settings
    from octoprint.printer.standard import Printer

    from octoprint.plugins.serial_connector.serial_comm import (
        PrintingGcodeFileInformation,
    )

    uploads = Path(
        settings().getBaseFolder("uploads")
    )

    registry = (
        Path.home()
        / ".octoprint/data/materialverwaltung"
        / "rollennummern.json"
    )

    printer_type = build_printer_type(
        components,
        uploads,
        registry,
        BUNDLE / "offset-journal.json",
        BUNDLE / "attempted",
        modules,
        Printer,
        PrintingGcodeFileInformation,
    )

    FACTORY_PRINTER = printer_type(
        components["file_manager"],
        components["analysis_queue"],
        components["printer_profile_manager"],
    )

    LOGGER.info(
        "MV_NATIVE_PILOT_FACTORY_CREATED"
    )

    return FACTORY_PRINTER


class PilotStatusPlugin(
    octoprint.plugin.BlueprintPlugin
):

    @octoprint.plugin.BlueprintPlugin.route(
        "/status", methods=["GET"]
    )
    def status(self):

        import flask
        import octoprint.server

        from octoprint.access.permissions import Permissions

        if not Permissions.CONTROL.can():
            flask.abort(403)

        printer = octoprint.server.printer

        active = (
            FACTORY_PRINTER is not None
            and printer is FACTORY_PRINTER
            and getattr(
                printer, "mv_pilot_mode", False
            ) is True
        )

        session = (
            getattr(printer, "_mv_session", None)
            if active else None
        )

        return flask.jsonify({
            "factory_active": active,
            "approval_path": APPROVED_PATH,
            "approval_sha256": APPROVED_SHA256,
            "spool_id": APPROVED_SPOOL_ID,
            "attempted": (BUNDLE / "attempted").exists(),
            "phase": (
                session.controller.state.phase
                if session is not None else None
            ),
            "fault": (
                getattr(printer, "_mv_fault", None)
                if active else None
            ),
        })


__plugin_name__ = "Materialverwaltung Native Pilot"
__plugin_version__ = "0.1.0"
__plugin_pythoncompat__ = ">=3.9,<4"
__plugin_implementation__ = PilotStatusPlugin()

__plugin_hooks__ = {
    "octoprint.printer.factory": printer_factory,
}
