"""Server-side leveling state machine.

Only the deterministic simulator is accepted in this revision.
"""

from copy import deepcopy
from threading import RLock
from uuid import uuid4

from .core import (
    MeshDraft,
    four_points,
    load_profile,
    mesh_points,
)
from .journal import MeshJournal
from .safety import (
    Rejected,
    SafetyError,
    require,
    step_to_centi,
    validate_measurement,
    validate_snapshot,
    validate_temperature,
)
from .simulator import SimPrinter


class LevelingController:
    ACTIVE = {
        "PREPARING", "MOVING", "ADJUSTING",
        "MEASURED", "TRANSFERRING", "VERIFYING", "SAVING"
    }

    NORMAL = {"IDLE", "FINISHED", "ADJUSTING", "MEASURED"}

    ARGUMENTS = {
        "start_four": set(),
        "start_mesh": set(),
        "next": set(),
        "previous": set(),
        "repeat": set(),
        "corner": {"name"},
        "finish_four": set(),
        "step": {"value"},
        "adjust": {"direction"},
        "confirm": set(),
        "save": set(),
        "activate": set(),
        "deactivate": set(),
        "abort": set(),
        "heat": {"tool", "bed"},
        "pla": set(),
        "cool": set(),
        "settle_simulation": set(),
        "recover": set(),
        "reset": set(),
    }

    def __init__(self, printer, journal_path, profile=None):
        # Deliberately refuse arbitrary or live printer adapters.
        if type(printer) is not SimPrinter:
            raise SafetyError("Only offline simulation is allowed")

        self.printer = printer
        self.profile = deepcopy(
            profile if profile is not None else load_profile()
        )

        require(
            self.profile == printer.profile,
            "Printer profile mismatch"
        )

        self.journal = MeshJournal(journal_path)
        self.lock = RLock()

        self.revision = 0
        self.session = None

        self.state = (
            "RECOVERY_REQUIRED"
            if self.journal.exists()
            else "IDLE"
        )

        self.mode = None
        self.point = 0
        self.step_centi = 2
        self.draft = None
        self.epoch = printer.epoch

        self.trusted_mesh = None
        self.stale = False
        self.error = None

        self.corners = four_points(
            self.profile, include_center=True
        )

        self.mesh_points = mesh_points(self.profile)

    def _observe(self):
        watched = (
            self.state in self.ACTIVE
            or self.printer.active
            or self.trusted_mesh is not None
        )

        if self.state in {"ERROR", "RECOVERY_REQUIRED"}:
            return

        if watched and (
            not self.printer.ready()
            or self.printer.epoch != self.epoch
        ):
            self.state = (
                "RECOVERY_REQUIRED"
                if self.journal.exists()
                else "ERROR"
            )

            self.error = "External state change or connection loss"
            self.trusted_mesh = None
            self.revision += 1

    def _snapshot(self):
        p = self.printer

        return {
            "simulation": True,
            "live_enabled": False,
            "revision": self.revision,
            "session": self.session,
            "state": self.state,
            "mode": self.mode,
            "point": self.point,
            "step_mm": self.step_centi / 100,
            "position": list(p.position),
            "connected": p.connected,
            "ready": p.ready(),
            "homed": p.homed,
            "soft_endstops": p.soft_endstops,
            "printing": p.printing,
            "paused": p.paused,
            "mesh_active": p.active,
            "mesh_stale": self.stale,
            "mesh_trusted": self.trusted_mesh is not None,
            "mesh_values": deepcopy(p.mesh),
            "mesh_saved": p.mesh_saved,
            "draft_values": (
                list(self.draft.partial_snapshot())
                if self.draft is not None else []
            ),
            "mesh_total": len(self.mesh_points),
            "mesh_completed": (
                self.draft.completed
                if self.draft is not None else 0
            ),
            "mesh_complete": (
                self.draft.complete
                if self.draft is not None else False
            ),
            "mesh_all_zero": (
                self.draft.all_zero
                if self.draft is not None else False
            ),
            "actual_temperatures": list(p.actual),
            "target_temperatures": list(p.targets),
            "temperature_stable": p.stable(),
            "recovery_required": self.journal.exists(),
            "error": self.error,
        }

    def status(self):
        with self.lock:
            self._observe()
            return self._snapshot()

    def dispatch(self, action, revision, session, **params):
        with self.lock:
            self._observe()

            if type(revision) is not int:
                raise Rejected("Integer revision required")

            if revision != self.revision:
                raise Rejected("Stale revision")

            if session != self.session:
                raise Rejected("Session mismatch")

            if action not in self.ARGUMENTS:
                raise Rejected("Unknown action")

            if set(params) != self.ARGUMENTS[action]:
                raise Rejected("Unexpected action parameters")

            try:
                self._perform(action, params)

            except Rejected:
                raise

            except Exception as exc:
                self.state = (
                    "RECOVERY_REQUIRED"
                    if self.journal.exists()
                    else "ERROR"
                )

                self.error = str(exc)
                self.trusted_mesh = None
                self.revision += 1
                raise

            self.revision += 1
            return self._snapshot()

    def _expect(self, *states):
        if self.state not in states:
            raise Rejected(
                f"Action unavailable in {self.state}"
            )

    def _ready(self):
        self.printer.require_ready()

        if self.state in self.ACTIVE:
            require(
                self.printer.epoch == self.epoch,
                "Printer changed during session"
            )

    def _check_stable(self):
        if not self.printer.stable():
            raise Rejected("Wait for stable temperature")

    def _move_to_point(self):
        self._check_stable()

        self.state = "MOVING"

        if self.mode == "four":
            _, x, y = self.corners[self.point]
            z = self.profile[
                "firmware_reference_heights_mm"
            ]["four_point_measurement"]

        else:
            p = self.mesh_points[self.point]
            x, y = p.x, p.y

            z = self.profile[
                "firmware_reference_heights_mm"
            ]["mesh_start"]

        self.printer.goto(x, y, z)
        self.state = "ADJUSTING"

    def _start(self, mode):
        self._expect("IDLE", "FINISHED")

        self._check_stable()

        self.epoch = self.printer.epoch
        self.session = uuid4().hex

        self.mode = mode
        self.point = 0
        self.error = None
        self.state = "PREPARING"

        self.draft = (
            MeshDraft(self.profile)
            if mode == "mesh" else None
        )

        if mode == "four":
            # Mechanical adjustment invalidates previous geometry.
            self.stale = True
            self.trusted_mesh = None

        self.printer.home()
        self._move_to_point()

    def _four_navigation(self, action, params):
        self._expect("ADJUSTING")

        if self.mode != "four":
            raise Rejected("Not a four-point session")

        self._check_stable()

        if action == "next":
            self.point = (
                0 if self.point >= 3 else self.point + 1
            )

        elif action == "previous":
            self.point = (
                3 if self.point == 4 else (self.point - 1) % 4
            )

        elif action == "corner":
            names = [name for name, _, _ in self.corners]

            if params["name"] not in names:
                raise Rejected("Unknown corner")

            self.point = names.index(params["name"])

        self._move_to_point()

    def _finish_four(self):
        self._expect("ADJUSTING")

        if self.mode != "four":
            raise Rejected("Not a four-point session")

        self._check_stable()
        self.printer.lift()

        self.state = "FINISHED"

    def _mesh_adjust(self, direction):
        self._expect("ADJUSTING")

        if self.mode != "mesh":
            raise Rejected("Not a mesh session")

        if type(direction) is not int or direction not in (-1, 1):
            raise Rejected("Direction must be -1 or 1")

        self._check_stable()

        current = round(self.printer.position[2] * 100)
        target = current + direction * self.step_centi

        validate_measurement(target / 100)

        self.state = "MOVING"
        self.printer.move_z(target / 100)
        self.state = "ADJUSTING"

    def _confirm(self):
        self._expect("ADJUSTING")

        if self.mode != "mesh":
            raise Rejected("Not a mesh session")

        self._check_stable()

        point = self.mesh_points[self.point]
        x, y, z = self.printer.position

        require(
            abs(x - point.x) < 0.001
            and abs(y - point.y) < 0.001,
            "Unexpected measurement position"
        )

        value = validate_measurement(z)

        self.draft.record(point.i, point.j, value)

        if self.draft.complete:
            self.printer.lift()
            self.state = "MEASURED"
        else:
            self.point += 1
            self._move_to_point()

    def _expected_mesh(self):
        if self.draft is None or not self.draft.complete:
            raise Rejected("Mesh incomplete")

        values = [None] * 25

        for i, j, value in self.draft.snapshot():
            values[j * 5 + i] = validate_measurement(value)

        result = {
            "values": values,
            "offset": 0.0,
        }

        return validate_snapshot(result)

    def _write_snapshot(self, snapshot):
        validate_snapshot(snapshot)

        for j in range(5):
            for i in range(5):
                self.printer.write_point(
                    i, j,
                    snapshot["values"][j * 5 + i]
                )

        self.printer.write_offset(snapshot["offset"])

    def _save(self):
        self._expect("MEASURED")

        if self.journal.exists():
            raise SafetyError("Pending recovery journal")

        target = self._expected_mesh()

        self.printer.disable_mesh()

        previous = validate_snapshot(
            self.printer.read_mesh()
        )

        recovery = {
            "schema": 1,
            "profile": self.profile["id"],
            "stage": "RAM",
            "old": previous,
            "new": target,
        }

        # Persist before the first mesh-point mutation.
        self.journal.write(recovery)

        self.state = "TRANSFERRING"
        self.trusted_mesh = None

        self._write_snapshot(target)

        self.state = "VERIFYING"

        require(
            self.printer.read_mesh() == target,
            "Mesh readback mismatch"
        )

        self.state = "SAVING"

        # From here, an interrupted save is considered uncertain.
        recovery["stage"] = "EEPROM"
        self.journal.write(recovery)

        self.printer.save_eeprom()

        require(
            self.printer.eeprom == target,
            "Simulated EEPROM verification failed"
        )

        self.journal.clear()

        self.trusted_mesh = deepcopy(target)
        self.stale = False
        self.draft = None
        self.state = "FINISHED"

    def _activate(self):
        self._expect("IDLE", "FINISHED")

        if self.stale or self.trusted_mesh is None:
            raise Rejected("Mesh is not trusted")

        if self.printer.active:
            raise Rejected("Mesh already active")

        if not any(self.trusted_mesh["values"]):
            raise Rejected("All-zero mesh cannot be activated")

        require(
            self.printer.read_mesh() == self.trusted_mesh,
            "Mesh differs from verified measurement"
        )

        self.printer.activate_mesh()

    def _abort(self):
        self._expect("ADJUSTING", "MEASURED")

        # No XY movement during abort.
        if self.printer.homed and self.printer.stable():
            self.printer.lift()

        self.draft = None
        self.mode = None
        self.state = "FINISHED"

    def _recover(self):
        self._expect("RECOVERY_REQUIRED")

        if not self.journal.exists():
            raise SafetyError("Recovery journal missing")

        data = self.journal.read()

        require(data["schema"] == 1, "Unknown journal version")

        require(
            data["profile"] == self.profile["id"],
            "Recovery profile mismatch"
        )

        if data["stage"] == "EEPROM":
            raise Rejected(
                "EEPROM result uncertain; manual recovery required"
            )

        require(data["stage"] == "RAM", "Unknown recovery stage")

        previous = validate_snapshot(data["old"])

        self.printer.disable_mesh()
        self._write_snapshot(previous)

        require(
            self.printer.read_mesh() == previous,
            "Recovery verification failed"
        )

        self.journal.clear()

        self.trusted_mesh = None
        self.draft = None
        self.mode = None
        self.stale = True
        self.error = None
        self.epoch = self.printer.epoch
        self.state = "FINISHED"

    def _reset(self):
        self._expect("ERROR")

        if self.journal.exists():
            raise Rejected("Recovery required before reset")

        self.printer.disable_mesh()

        self.session = None
        self.mode = None
        self.draft = None
        self.trusted_mesh = None
        self.stale = True
        self.error = None
        self.epoch = self.printer.epoch
        self.state = "IDLE"

    def _perform(self, action, params):
        if action not in ("recover", "reset", "cool"):
            if self.state in {"ERROR", "RECOVERY_REQUIRED"}:
                raise Rejected("Resolve error before continuing")

        self._ready()

        if action == "start_four":
            self._start("four")

        elif action == "start_mesh":
            self._start("mesh")

        elif action in {"next", "previous", "repeat", "corner"}:
            self._four_navigation(action, params)

        elif action == "finish_four":
            self._finish_four()

        elif action == "step":
            self._expect("ADJUSTING")

            if self.mode != "mesh":
                raise Rejected("Not a mesh session")

            self.step_centi = step_to_centi(
                params["value"],
                self.profile["z_steps_per_mm"]
            )

        elif action == "adjust":
            self._mesh_adjust(params["direction"])

        elif action == "confirm":
            self._confirm()

        elif action == "save":
            self._save()

        elif action == "activate":
            self._activate()

        elif action == "deactivate":
            self._expect("IDLE", "FINISHED")
            self.printer.disable_mesh()

        elif action == "abort":
            self._abort()

        elif action in {"heat", "pla"}:
            self._expect("IDLE", "FINISHED")

            if action == "pla":
                values = self.profile["temperature_presets"]["PLA"]
                tool, bed = values["tool0"], values["bed"]
            else:
                tool, bed = params["tool"], params["bed"]

            tool, bed = validate_temperature(tool, bed)

            self.printer.set_temperature(tool, bed)

        elif action == "cool":
            if self.state in {"ADJUSTING", "MEASURED"}:
                self._abort()

            self.printer.set_temperature(0, 0)

        elif action == "settle_simulation":
            self._expect("IDLE", "FINISHED")
            self.printer.settle()

        elif action == "recover":
            self._recover()

        elif action == "reset":
            self._reset()
