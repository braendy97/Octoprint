import unittest

from plugin.leveling.core import load_profile
from plugin.leveling.marked_transport import (
    CommandPolicy,
    MarkedTransport,
    TransactionError,
)
from plugin.leveling.machine_io import MachineIO
from plugin.leveling.motion_steps import MotionCoordinator
from plugin.leveling.safety import SafetyError


class FakeFirmware:

    def __init__(self, transport):
        self.transport = transport
        self.comm = object()
        self.sent = []
        self.ready = True
        self.position = (15.0, 15.0, 0.2)
        self.after_send = None
        self.missing_marker = False
        self.duplicate_position = False
        self.wrong_marker = False

    def sender(self, command, tags):
        decision = self.transport.on_sending(
            self.comm,
            "sending",
            command,
            None,
            command.split()[0],
            tags=tags,
        )

        if decision == []:
            return

        self.sent.append(command)

        if command.startswith("M118 E1 "):
            if not self.missing_marker:
                marker = command.split()[-1]

                if self.wrong_marker:
                    marker = "LVTX_END_WRONG"

                self.transport.on_received(
                    self.comm,
                    "echo: " + marker
                )

        elif command == "M114":
            x, y, z = self.position

            line = (
                f"X:{x:.2f} Y:{y:.2f} "
                f"Z:{z:.2f} E:0.00"
            )

            self.transport.on_received(
                self.comm, line
            )

            if self.duplicate_position:
                self.transport.on_received(
                    self.comm, line
                )

        elif command.startswith("G1 Z"):
            z = float(command.split()[1][1:])

            self.position = (
                *self.position[:2], z
            )

        elif command.startswith("G1 X"):
            _, x, y, _ = command.split()

            self.position = (
                float(x[1:]),
                float(y[1:]),
                self.position[2],
            )

        elif command == "G29 S0":
            lines = [
                "Mesh Bed Leveling OFF",
                "5x5 mesh. Z offset: 0.00000",
                "Measured points:",
                "0 1 2 3 4",
            ]

            for j in range(5):
                lines.append(
                    str(j) + " +0.01000" * 5
                )

            for line in lines:
                self.transport.on_received(
                    self.comm, line
                )

        elif command in {"M420", "M420 S0"}:
            self.transport.on_received(
                self.comm,
                "echo:Bed Leveling OFF"
            )

        elif command == "M420 S1":
            self.transport.on_received(
                self.comm,
                "echo:Bed Leveling ON"
            )

        elif command == "M115":
            self.transport.on_received(
                self.comm,
                "FIRMWARE_NAME:Marlin 2.1.2.7"
            )

        self.transport.on_received(
            self.comm, "ok"
        )

        # Deliver firmware responses before the sent hook.
        self.transport.on_sent(
            self.comm,
            "sent",
            command,
            None,
            command.split()[0],
            tags=tags
        )

        if self.after_send:
            self.after_send(command)

    def guard(self):
        return self.ready


class MarkedTransportTests(unittest.TestCase):

    def setUp(self):
        self.profile = load_profile()

        self.policy = CommandPolicy(self.profile)
        self.transport = MarkedTransport(self.policy)

        self.firmware = FakeFirmware(self.transport)

        self.io = MachineIO(
            self.transport,
            self.firmware.comm,
            self.firmware.sender,
            self.firmware.guard,
        )

    def approved_fixture(self):
        profile = load_profile()

        for key in profile["physical_acceptance"]:
            profile["physical_acceptance"][key] = True

        policy = CommandPolicy(
            profile,
            allow_mutation=True
        )

        transport = MarkedTransport(policy)
        firmware = FakeFirmware(transport)

        machine = MachineIO(
            transport,
            firmware.comm,
            firmware.sender,
            firmware.guard,
        )

        return profile, transport, firmware, machine

    def run_commands(self, commands, timeout=0.1):
        return self.transport.run(
            commands,
            self.firmware.comm,
            self.firmware.sender,
            self.firmware.guard,
            timeout=timeout,
        )

    def test_position(self):
        self.assertEqual(
            self.io.read_position(),
            (15, 15, 0.2)
        )

        self.assertEqual(len(self.firmware.sent), 3)
        self.assertEqual(self.firmware.sent[1], "M114")

    def test_multiple_read_commands(self):
        result = self.run_commands(
            ("M114", "M420")
        )

        self.assertEqual(len(result), 2)
        self.assertEqual(len(self.firmware.sent), 6)

        self.assertEqual(result[0].command, "M114")
        self.assertEqual(result[1].command, "M420")

    def test_actual_firmware_identity_parser(self):
        self.assertIn(
            "Marlin 2.1.2.7",
            self.io.firmware_info()
        )

    def test_mesh_report(self):
        mesh = self.io.read_mesh()

        self.assertTrue(mesh.present)
        self.assertFalse(mesh.active)
        self.assertEqual(len(mesh.values), 25)

    def test_leveling_status(self):
        self.assertFalse(
            self.io.leveling_active()
        )

    def test_duplicate_position_rejected(self):
        self.firmware.duplicate_position = True

        with self.assertRaises(TransactionError):
            self.io.read_position()

    def test_mutation_rejected_by_default(self):
        with self.assertRaises(TransactionError):
            self.run_commands(("G28",))

        self.assertEqual(self.firmware.sent, [])

    def test_unapproved_profile_rejects_mutation(self):
        policy = CommandPolicy(
            self.profile,
            allow_mutation=True,
            allow_eeprom=True
        )

        self.assertFalse(policy.permits("G28"))
        self.assertFalse(policy.permits("M500"))

    def test_entire_batch_validated_before_transmission(self):
        with self.assertRaises(TransactionError):
            self.run_commands(
                ("M114", "G28")
            )

        self.assertEqual(self.firmware.sent, [])

    def test_injected_command_rejected(self):
        for command in (
            "M114\nG28",
            "M114;G28",
            "M118 E1 LVTX_BEGIN_FAKE",
            "M112",
            "M500",
            "G92 Z0",
            "M211 S0",
        ):
            with self.subTest(command=command):
                self.assertFalse(
                    self.policy.permits(command)
                )

    def test_invalid_guard(self):
        self.firmware.ready = False

        with self.assertRaises(TransactionError):
            self.run_commands(("M114",))

        self.assertEqual(self.firmware.sent, [])

    def test_guard_loss_stops_next_stage(self):
        def stop(command):
            self.firmware.ready = False

        self.firmware.after_send = stop

        with self.assertRaises(TransactionError):
            self.run_commands(("M114",))

        self.assertEqual(len(self.firmware.sent), 1)

    def test_missing_marker_timeout(self):
        self.firmware.missing_marker = True

        with self.assertRaises(TransactionError):
            self.run_commands(
                ("M114",),
                timeout=0.03
            )

        self.assertEqual(len(self.firmware.sent), 1)

    def test_wrong_marker(self):
        self.firmware.wrong_marker = True

        with self.assertRaises(TransactionError):
            self.run_commands(("M114",))

        self.assertEqual(len(self.firmware.sent), 1)

    def test_external_command_invalidates(self):
        def external(command):
            result = self.transport.on_sending(
                self.firmware.comm,
                "sending",
                "G28",
                None,
                "G28",
                tags={"source:other"}
            )

            self.assertIsNone(result)

        self.firmware.after_send = external

        with self.assertRaises(TransactionError):
            self.run_commands(("M114",))

        self.assertEqual(len(self.firmware.sent), 1)

    def test_background_temperature_poll(self):
        def poll(command):
            for hook in (
                self.transport.on_sending,
                self.transport.on_sent
            ):
                hook(
                    self.firmware.comm,
                    "sending",
                    "M105",
                    None,
                    "M105",
                    tags={"source:poll"}
                )

        self.firmware.after_send = poll

        self.assertEqual(
            self.io.read_position(),
            (15, 15, 0.2)
        )

    def test_firmware_error_invalidates(self):
        def error(command):
            self.transport.on_received(
                self.firmware.comm,
                "Error:Printer halted"
            )

        self.firmware.after_send = error

        with self.assertRaises(TransactionError):
            self.run_commands(("M114",))

    def test_stale_own_command_suppressed(self):
        result = self.transport.on_sending(
            self.firmware.comm,
            "sending",
            "G28",
            None,
            "G28",
            tags={"leveling:tx:expired"}
        )

        self.assertEqual(result, [])

    def test_unrelated_idle_command_passthrough(self):
        self.assertIsNone(
            self.transport.on_sending(
                self.firmware.comm,
                "sending",
                "G28",
                None,
                "G28",
                tags={"source:api"}
            )
        )

    def test_parallel_transaction_rejected(self):
        self.transport.run_lock.acquire()

        try:
            with self.assertRaises(TransactionError):
                self.run_commands(("M114",))

        finally:
            self.transport.run_lock.release()

    def test_new_transaction_after_completion(self):
        self.io.read_position()
        self.io.read_position()

        self.assertNotEqual(
            self.firmware.sent[0],
            self.firmware.sent[3]
        )

    def test_approved_fixture_motion(self):
        profile, transport, firmware, machine = (
            self.approved_fixture()
        )

        coordinator = MotionCoordinator(
            profile,
            firmware.guard,
            machine.read_position,
            machine.exchange_motion,
        )

        self.assertEqual(
            coordinator.goto((295, 15, 0.2)),
            (295, 15, 0.2)
        )

        commands = [
            cmd for cmd in firmware.sent
            if not cmd.startswith("M118")
        ]

        lift = commands.index("G1 Z5 F300")
        xy = commands.index("G1 X295 Y15 F1800")
        lower = commands.index("G1 Z0.2 F120")

        self.assertLess(lift, xy)
        self.assertLess(xy, lower)

        self.assertIn(
            "M114", commands[lift + 1:xy]
        )

        self.assertIn(
            "M114", commands[xy + 1:lower]
        )

    def test_motion_outside_limits_rejected(self):
        _, transport, _, _ = self.approved_fixture()

        for command in (
            "G1 Z-0.01 F60",
            "G1 Z306 F300",
            "G1 X999 Y15 F1800",
            "G1 X99 Y99 F1800",
            "G1 Z5 F999",
            "G91",
        ):
            self.assertFalse(
                transport.policy.permits(command)
            )

    def test_mesh_mutation_policy(self):
        _, transport, _, _ = self.approved_fixture()

        self.assertTrue(
            transport.policy.permits(
                "G29 S3 I4 J4 Z0.12"
            )
        )

        self.assertFalse(
            transport.policy.permits(
                "G29 S3 I5 J4 Z0.12"
            )
        )

        self.assertFalse(
            transport.policy.permits(
                "G29 S4 Z20"
            )
        )

    def test_eeprom_separate_permission(self):
        profile, transport, _, _ = (
            self.approved_fixture()
        )

        self.assertFalse(
            transport.policy.permits("M500")
        )

        self.assertTrue(
            CommandPolicy(
                profile,
                allow_mutation=True,
                allow_eeprom=True
            ).permits("M500")
        )

    def test_actual_profile_coordinator_blocked(self):
        coordinator = MotionCoordinator(
            self.profile,
            self.firmware.guard,
            self.io.read_position,
            self.io.exchange_motion
        )

        with self.assertRaises(SafetyError):
            coordinator.goto((295, 15, 0.2))

        self.assertEqual(self.firmware.sent, [])

    def test_temperature_limits(self):
        _, transport, _, _ = self.approved_fixture()

        self.assertTrue(
            transport.policy.permits("M104 S190")
        )

        self.assertTrue(
            transport.policy.permits("M140 S60")
        )

        self.assertFalse(
            transport.policy.permits("M104 S999")
        )

        self.assertFalse(
            transport.policy.permits("M140 S101")
        )


if __name__ == "__main__":
    unittest.main()
