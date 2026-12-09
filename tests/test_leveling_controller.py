import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from plugin.leveling.controller import LevelingController
from plugin.leveling.core import load_profile
from plugin.leveling.firmware import FirmwarePlanner
from plugin.leveling.safety import Rejected, SafetyError
from plugin.leveling.simulator import SimPrinter


class ControllerTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.path = Path(self.temp.name) / "mesh-journal.json"
        self.profile = load_profile()

        self.printer = SimPrinter(self.profile)

        self.controller = LevelingController(
            self.printer,
            self.path,
            self.profile
        )

    def do(self, action, **params):
        status = self.controller.status()

        return self.controller.dispatch(
            action,
            status["revision"],
            status["session"],
            **params
        )

    def complete_mesh(self):
        self.do("start_mesh")

        for _ in range(25):
            self.do("confirm")

    def saved_mesh(self):
        self.complete_mesh()
        self.do("save")

    # LV01-C: sessions and four-point operation.

    def test_initial_state(self):
        status = self.controller.status()

        self.assertEqual(status["state"], "IDLE")
        self.assertFalse(status["live_enabled"])
        self.assertEqual(self.printer.commands, [])

    def test_arbitrary_adapter_rejected(self):
        with self.assertRaises(SafetyError):
            LevelingController(object(), self.path)

    def test_profile_mismatch(self):
        profile = copy.deepcopy(self.profile)
        profile["id"] = "wrong-profile"

        with self.assertRaises(SafetyError):
            LevelingController(
                self.printer, self.path, profile
            )

    def test_start_four(self):
        status = self.do("start_four")

        self.assertEqual(status["state"], "ADJUSTING")
        self.assertEqual(status["mode"], "four")
        self.assertEqual(status["position"], [15, 15, 0])
        self.assertTrue(status["homed"])

    def test_four_navigation(self):
        self.do("start_four")

        expected = (
            [295, 15, 0],
            [295, 295, 0],
            [15, 295, 0],
            [15, 15, 0],
        )

        for position in expected:
            self.assertEqual(
                self.do("next")["position"],
                position
            )

    def test_four_previous(self):
        self.do("start_four")

        self.assertEqual(
            self.do("previous")["position"],
            [15, 295, 0]
        )

    def test_direct_corner(self):
        self.do("start_four")

        self.assertEqual(
            self.do("corner", name="C")["position"],
            [295, 295, 0]
        )

    def test_center(self):
        self.do("start_four")

        self.assertEqual(
            self.do("corner", name="M")["position"],
            [155, 155, 0]
        )

    def test_repeat(self):
        self.do("start_four")
        first = self.do("corner", name="D")
        second = self.do("repeat")

        self.assertEqual(
            first["position"], second["position"]
        )

    def test_invalid_corner(self):
        self.do("start_four")
        before = len(self.printer.commands)

        with self.assertRaises(Rejected):
            self.do("corner", name="X")

        self.assertEqual(len(self.printer.commands), before)

    def test_finish_four_without_mesh(self):
        self.do("start_four")
        status = self.do("finish_four")

        self.assertEqual(status["state"], "FINISHED")
        self.assertEqual(status["position"][2], 10)
        self.assertFalse(status["mesh_active"])
        self.assertNotIn("M420 S1", self.printer.commands)

    def test_move_lifts_before_xy(self):
        self.do("start_four")

        commands = self.printer.commands

        lift = commands.index("G1 Z5 F300")
        xy = commands.index("G1 X15 Y15 F1800")
        lower = commands.index("G1 Z0 F120")

        self.assertLess(lift, xy)
        self.assertLess(xy, lower)
        self.assertEqual(commands[lift + 1], "M400")

    def test_existing_clearance_not_reduced(self):
        planner = FirmwarePlanner(self.profile)
        commands = planner.goto(
            (15, 15, 10), 295, 15, 0
        )

        self.assertIn("G1 Z10 F300", commands)
        self.assertNotIn("G1 Z5 F300", commands)

    def test_firmware_bounds(self):
        planner = FirmwarePlanner(self.profile)

        with self.assertRaises(SafetyError):
            planner.goto((15, 15, 0), 311, 15, 0)

    def test_parallel_start(self):
        self.do("start_four")

        with self.assertRaises(Rejected):
            self.do("start_mesh")

    def test_stale_revision(self):
        initial = self.controller.status()
        self.do("start_four")
        before = len(self.printer.commands)

        with self.assertRaises(Rejected):
            self.controller.dispatch(
                "start_four",
                initial["revision"],
                initial["session"]
            )

        self.assertEqual(len(self.printer.commands), before)

    def test_wrong_session(self):
        status = self.do("start_four")

        with self.assertRaises(Rejected):
            self.controller.dispatch(
                "next",
                status["revision"],
                "wrong-session"
            )

    def test_concurrent_duplicate(self):
        status = self.do("start_four")

        def request():
            try:
                self.controller.dispatch(
                    "next",
                    status["revision"],
                    status["session"]
                )
                return True

            except Rejected:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(
                lambda _: request(), range(2)
            ))

        self.assertEqual(sum(result), 1)
        self.assertEqual(
            self.controller.status()["point"], 1
        )

    def test_unknown_action(self):
        with self.assertRaises(Rejected):
            self.do("raw_gcode")

    def test_extra_parameters(self):
        with self.assertRaises(Rejected):
            self.do("start_four", unexpected=True)

    # LV01-D: mesh measurement and transactions.

    def test_mesh_start(self):
        status = self.do("start_mesh")

        self.assertEqual(status["mesh_total"], 25)
        self.assertEqual(status["position"], [10, 10, 0.2])
        self.assertFalse(status["mesh_active"])

    def test_z_steps(self):
        self.do("start_mesh")

        for step, expected in (
            ("0.01", 0.21),
            ("0.02", 0.23),
            ("0.10", 0.33),
        ):
            self.do("step", value=step)

            self.assertAlmostEqual(
                self.do("adjust", direction=1)["position"][2],
                expected
            )

    def test_invalid_step(self):
        self.do("start_mesh")

        for value in (0, 0.03, True, float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(Rejected):
                    self.do("step", value=value)

    def test_invalid_direction(self):
        self.do("start_mesh")

        for direction in (0, 2, True, "1"):
            with self.subTest(direction=direction):
                with self.assertRaises(Rejected):
                    self.do("adjust", direction=direction)

    def test_step_retained(self):
        self.do("start_mesh")
        self.do("step", value="0.01")

        status = self.do("confirm")

        self.assertEqual(status["step_mm"], 0.01)
        self.assertEqual(status["mesh_completed"], 1)
        self.assertEqual(status["position"], [82.5, 10, 0.2])

    def test_z_lower_limit(self):
        self.do("start_mesh")
        self.do("step", value="0.10")

        self.do("adjust", direction=-1)
        self.do("adjust", direction=-1)

        with self.assertRaises(Rejected):
            self.do("adjust", direction=-1)

        self.assertEqual(self.printer.position[2], 0)

    def test_z_upper_measurement_limit(self):
        self.do("start_mesh")
        self.do("step", value="0.10")

        for _ in range(18):
            self.do("adjust", direction=1)

        with self.assertRaises(Rejected):
            self.do("adjust", direction=1)

    def test_partial_save_rejected(self):
        self.do("start_mesh")
        self.do("confirm")

        with self.assertRaises(Rejected):
            self.do("save")

        self.assertNotIn("M500", self.printer.commands)

    def test_complete_mesh(self):
        self.complete_mesh()
        status = self.controller.status()

        self.assertEqual(status["state"], "MEASURED")
        self.assertEqual(status["mesh_completed"], 25)
        self.assertTrue(status["mesh_complete"])
        self.assertFalse(status["mesh_active"])

    def test_no_native_mesh_start(self):
        self.complete_mesh()

        self.assertFalse(
            any(c.startswith("G29 S1")
                for c in self.printer.commands)
        )

        self.assertFalse(
            any(c.startswith("G29 S2")
                for c in self.printer.commands)
        )

    def test_no_soft_endstop_disable(self):
        self.complete_mesh()
        self.do("save")

        self.assertTrue(self.printer.soft_endstops)
        self.assertNotIn("M211 S0", self.printer.commands)

    def test_unsaved_mesh_blocks_new_session(self):
        self.complete_mesh()

        with self.assertRaises(Rejected):
            self.do("start_four")

    def test_save_25_values(self):
        self.complete_mesh()
        self.do("save")

        writes = [
            command for command in self.printer.commands
            if command.startswith("G29 S3 ")
        ]

        self.assertEqual(len(writes), 25)
        self.assertEqual(
            self.printer.mesh["values"], [0.2] * 25
        )
        self.assertEqual(
            self.printer.mesh, self.printer.eeprom
        )
        self.assertFalse(self.path.exists())

    def test_save_explicit_only(self):
        self.complete_mesh()

        self.assertNotIn("M500", self.printer.commands)

        self.do("save")

        self.assertEqual(
            self.printer.commands.count("M500"), 1
        )

    def test_save_does_not_activate(self):
        self.saved_mesh()

        self.assertFalse(self.printer.active)
        self.assertNotIn("M420 S1", self.printer.commands)

    def test_activation(self):
        self.saved_mesh()
        self.do("activate")

        self.assertTrue(self.printer.active)

        self.do("deactivate")
        self.assertFalse(self.printer.active)

    def test_empty_mesh_activation(self):
        with self.assertRaises(Rejected):
            self.do("activate")

    def test_zero_mesh(self):
        self.do("start_mesh")
        self.do("step", value="0.10")

        for _ in range(25):
            self.do("adjust", direction=-1)
            self.do("adjust", direction=-1)
            self.do("confirm")

        self.assertTrue(
            self.controller.status()["mesh_all_zero"]
        )

        self.do("save")

        with self.assertRaises(Rejected):
            self.do("activate")

    def test_four_invalidates_saved_mesh(self):
        self.saved_mesh()
        self.do("activate")
        self.do("start_four")
        self.do("finish_four")

        self.assertTrue(
            self.controller.status()["mesh_stale"]
        )

        with self.assertRaises(Rejected):
            self.do("activate")

    def test_abort_preserves_saved_mesh(self):
        self.saved_mesh()

        previous = copy.deepcopy(self.printer.mesh)

        self.do("start_mesh")
        self.do("confirm")
        self.do("abort")

        self.assertEqual(previous, self.printer.mesh)
        self.assertFalse(self.path.exists())

    def test_abort_unsaved_complete_mesh(self):
        self.complete_mesh()
        self.do("abort")

        self.assertFalse(
            self.controller.status()["mesh_complete"]
        )

        self.assertNotIn("M500", self.printer.commands)

    def test_failed_transfer_preserves_journal(self):
        self.complete_mesh()

        self.printer.fail_on = "G29 S3 I1 J0"

        with self.assertRaises(RuntimeError):
            self.do("save")

        status = self.controller.status()

        self.assertEqual(
            status["state"], "RECOVERY_REQUIRED"
        )

        self.assertTrue(self.path.exists())
        self.assertFalse(self.printer.active)
        self.assertNotIn("M500", self.printer.commands)

    def test_partial_transfer_recovery(self):
        self.saved_mesh()

        previous = copy.deepcopy(self.printer.mesh)

        self.do("start_mesh")
        self.do("adjust", direction=1)

        for _ in range(25):
            self.do("confirm")

        self.printer.fail_on = "G29 S3 I1 J0"

        with self.assertRaises(RuntimeError):
            self.do("save")

        self.assertNotEqual(
            self.printer.mesh, previous
        )

        self.printer.external_change(connected=True)

        self.do("recover")

        self.assertEqual(self.printer.mesh, previous)
        self.assertFalse(self.printer.active)
        self.assertFalse(self.path.exists())

    def test_restart_with_journal(self):
        self.complete_mesh()
        self.printer.fail_on = "G29 S3 I1 J0"

        with self.assertRaises(RuntimeError):
            self.do("save")

        before = len(self.printer.commands)

        restarted = LevelingController(
            self.printer,
            self.path,
            self.profile
        )

        self.assertEqual(
            restarted.status()["state"],
            "RECOVERY_REQUIRED"
        )

        self.assertEqual(
            len(self.printer.commands), before
        )

    def test_eeprom_uncertainty_requires_manual_recovery(self):
        self.complete_mesh()

        self.printer.fail_on = "M500"

        with self.assertRaises(RuntimeError):
            self.do("save")

        self.printer.external_change(connected=True)

        with self.assertRaises(Rejected):
            self.do("recover")

        self.assertTrue(self.path.exists())

        self.assertEqual(
            self.controller.status()["state"],
            "RECOVERY_REQUIRED"
        )

    # LV01-E: safety and temperature.

    def test_disconnected_start(self):
        self.printer.connected = False

        with self.assertRaises(SafetyError):
            self.do("start_mesh")

        self.assertEqual(self.printer.commands, [])

    def test_printing_start_blocked(self):
        self.printer.printing = True

        with self.assertRaises(SafetyError):
            self.do("start_four")

        self.assertEqual(self.printer.commands, [])

    def test_paused_start_blocked(self):
        self.printer.paused = True

        with self.assertRaises(SafetyError):
            self.do("start_mesh")

        self.assertEqual(self.printer.commands, [])

    def test_disabled_soft_endstops_blocked(self):
        self.printer.soft_endstops = False

        with self.assertRaises(SafetyError):
            self.do("start_mesh")

    def test_relative_positioning_blocked(self):
        self.printer.absolute = False

        with self.assertRaises(SafetyError):
            self.do("start_mesh")

    def test_inch_mode_blocked(self):
        self.printer.units_mm = False

        with self.assertRaises(SafetyError):
            self.do("start_mesh")

    def test_unknown_offsets_blocked(self):
        self.printer.offsets_zero = False

        with self.assertRaises(SafetyError):
            self.do("start_mesh")

    def test_disconnect_during_session(self):
        self.do("start_mesh")
        before = len(self.printer.commands)

        self.printer.external_change(connected=False)

        self.assertEqual(
            self.controller.status()["state"], "ERROR"
        )

        self.assertEqual(len(self.printer.commands), before)

    def test_external_movement(self):
        self.do("start_four")

        self.printer.external_change(
            position=(100, 100, 10)
        )

        self.assertEqual(
            self.controller.status()["state"], "ERROR"
        )

    def test_no_automatic_resume(self):
        self.do("start_mesh")

        self.printer.external_change(connected=False)
        self.controller.status()

        self.printer.external_change(connected=True)
        before = len(self.printer.commands)

        self.assertEqual(
            self.controller.status()["state"], "ERROR"
        )

        self.assertEqual(len(self.printer.commands), before)

        self.do("reset")
        self.assertEqual(
            self.controller.status()["state"], "IDLE"
        )

    def test_pla_preset(self):
        status = self.do("pla")

        self.assertEqual(
            status["target_temperatures"], [190, 60]
        )

        self.assertIn("M104 S190", self.printer.commands)
        self.assertIn("M140 S60", self.printer.commands)

    def test_custom_temperatures(self):
        status = self.do("heat", tool=200, bed=65)

        self.assertEqual(
            status["target_temperatures"], [200, 65]
        )

    def test_invalid_temperature(self):
        for tool, bed in (
            (-1, 60), (251, 60), (190, 101),
            (True, 60), (190.5, 60),
        ):
            with self.subTest(tool=tool, bed=bed):
                with self.assertRaises(Rejected):
                    self.do("heat", tool=tool, bed=bed)

        self.assertEqual(self.printer.commands, [])

    def test_wait_for_temperature(self):
        self.do("pla")

        with self.assertRaises(Rejected):
            self.do("start_mesh")

        self.printer.settle()

        self.assertEqual(
            self.do("start_mesh")["state"], "ADJUSTING"
        )

    def test_heating_during_measurement_blocked(self):
        self.do("start_mesh")

        with self.assertRaises(Rejected):
            self.do("heat", tool=190, bed=60)

    def test_cooling(self):
        self.do("pla")
        self.do("cool")

        self.assertEqual(self.printer.targets, (0, 0))
        self.assertIn("M104 S0", self.printer.commands)
        self.assertIn("M140 S0", self.printer.commands)

    def test_cooling_ends_measurement(self):
        self.do("pla")
        self.printer.settle()
        self.do("start_mesh")
        self.do("confirm")

        status = self.do("cool")

        self.assertEqual(status["state"], "FINISHED")
        self.assertEqual(status["mesh_completed"], 0)
        self.assertEqual(status["target_temperatures"], [0, 0])


if __name__ == "__main__":
    unittest.main()
