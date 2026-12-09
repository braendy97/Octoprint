import unittest

from plugin.leveling.probe_bridge import (
    ProbeBridge,
    ProbeError,
    ReadOnlyProbe,
)


class ProbeTests(unittest.TestCase):

    def setUp(self):
        self.now = 0
        self.bridge = ProbeBridge()
        self.comm = object()

        self.probe = self.bridge.arm(
            clock=lambda: self.now
        )

    def sending(self, command, tags, comm=None):
        return self.bridge.on_sending(
            self.comm if comm is None else comm,
            "sending", command, None, command.split()[0],
            tags=tags
        )

    def sent(self, command, tags, comm=None):
        return self.bridge.on_sent(
            self.comm if comm is None else comm,
            "sent", command, None, command.split()[0],
            tags=tags
        )

    def receive(self, line, comm=None):
        return self.bridge.on_received(
            self.comm if comm is None else comm,
            line
        )

    def stage(self, response, early=False):
        command, tags = self.probe.take_next()

        self.assertIsNone(self.probe.take_next())
        self.assertIsNone(self.sending(command, tags))

        if early:
            self.assertEqual(self.receive(response), response)
            self.assertIsNone(self.probe.take_next())
            self.sent(command, tags)
        else:
            self.sent(command, tags)
            self.assertIsNone(self.probe.take_next())
            self.receive(response)

    def begin(self):
        self.stage("echo:" + self.probe.begin)

    def test_normal_probe(self):
        self.begin()

        self.stage("X:15.00 Y:20.00 Z:5.00 E:0.00")
        self.stage("echo:" + self.probe.end)

        result = self.probe.snapshot()

        self.assertEqual(result["state"], "COMPLETE")
        self.assertEqual(result["position"], (15, 20, 5))
        self.assertEqual(result["completed_stages"], 3)
        self.assertIsNone(self.probe.take_next())

    def test_response_before_sent_hook(self):
        self.stage("echo: " + self.probe.begin, early=True)

        self.stage(
            "X:1 Y:2 Z:0.01 E:0",
            early=True
        )

        self.stage("echo:" + self.probe.end, early=True)

        self.assertEqual(
            self.probe.snapshot()["state"], "COMPLETE"
        )

    def test_only_read_only_probe_commands(self):
        self.assertEqual(
            self.probe.commands,
            (
                "M118 E1 " + self.probe.begin,
                "M114",
                "M118 E1 " + self.probe.end
            )
        )

    def test_no_parallel_probe(self):
        with self.assertRaises(ProbeError):
            self.bridge.arm()

    def test_idle_hooks_are_passive(self):
        bridge = ProbeBridge()

        self.assertIsNone(
            bridge.on_sending(
                self.comm, "sending",
                "G28", None, "G28"
            )
        )

        self.assertIsNone(
            bridge.on_sent(
                self.comm, "sent",
                "G28", None, "G28"
            )
        )

        self.assertEqual(
            bridge.on_received(self.comm, "ok"), "ok"
        )

        self.assertIsNone(bridge.probe)

    def test_generic_ok_does_not_advance(self):
        command, tags = self.probe.take_next()
        self.sending(command, tags)
        self.sent(command, tags)

        self.receive("ok")
        self.receive("echo:busy: processing")

        self.assertIsNone(self.probe.take_next())

        self.assertEqual(
            self.probe.snapshot()["completed_stages"], 0
        )

    def test_background_temperature_poll(self):
        self.sending("M105", {"source:plugin"})
        self.sent("M105", {"source:plugin"})
        self.receive("ok T:15 /0 B:15 /0")

        self.begin()

        self.assertEqual(
            self.probe.snapshot()["completed_stages"], 1
        )

    def test_external_command_invalidates_without_suppression(self):
        result = self.sending(
            "G28", {"source:api"}
        )

        self.assertIsNone(result)

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

        self.assertIsNone(self.probe.take_next())

    def test_wrong_tag(self):
        command, tags = self.probe.take_next()

        self.sending(command, {"leveling:wrong"})

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_rewritten_command(self):
        command, tags = self.probe.take_next()
        self.sending("G28", tags)

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_connection_identity_change(self):
        self.begin()

        command, tags = self.probe.take_next()
        self.sending(command, tags, comm=object())

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_received_connection_identity_change(self):
        self.begin()

        self.receive("ok", comm=object())

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_timeout(self):
        self.now = 31

        self.assertIsNone(self.probe.take_next())

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_wrong_marker(self):
        command, tags = self.probe.take_next()

        self.sending(command, tags)
        self.sent(command, tags)
        self.receive("echo:LVPROBE_END_WRONG")

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_duplicate_response_before_sent(self):
        command, tags = self.probe.take_next()

        self.sending(command, tags)

        self.receive("echo:" + self.probe.begin)
        self.receive("echo:" + self.probe.begin)

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_firmware_error(self):
        line = "Error:Printer halted"

        self.assertEqual(self.receive(line), line)

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_explicit_invalidation(self):
        self.begin()
        self.bridge.invalidate()

        self.assertIsNone(self.probe.take_next())

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_no_sent_without_sending(self):
        command, tags = self.probe.take_next()

        self.sent(command, tags)

        self.assertEqual(
            self.probe.snapshot()["state"], "ERROR"
        )

    def test_registered_hook_names(self):
        self.assertEqual(
            set(self.bridge.hooks()),
            {
                "octoprint.comm.protocol.gcode.sending",
                "octoprint.comm.protocol.gcode.sent",
                "octoprint.comm.protocol.gcode.received",
            }
        )

    def test_timeout_bounds(self):
        for timeout in (0, -1, 121, float("nan")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    ReadOnlyProbe(timeout)


if __name__ == "__main__":
    unittest.main()
