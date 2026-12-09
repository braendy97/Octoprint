import unittest
from threading import Event
from types import SimpleNamespace

from plugin.leveling.probe_bridge import ProbeBridge, ProbeError
from plugin.leveling.probe_runtime import ProbeRuntime


class FakePrinter:

    def __init__(self, bridge):
        self.bridge = bridge
        self._connection = SimpleNamespace(
            _comm=object()
        )

        self.state = "OPERATIONAL"
        self.targets = (0, 0)
        self.sent = []
        self.after_send = None
        self.respond = True

    def get_state_id(self):
        return self.state

    def is_operational(self):
        return self.state == "OPERATIONAL"

    def is_ready(self):
        return self.is_operational()

    def is_printing(self):
        return self.state == "PRINTING"

    def is_paused(self):
        return self.state == "PAUSED"

    def is_pausing(self):
        return False

    def is_resuming(self):
        return False

    def is_cancelling(self):
        return False

    def is_finishing(self):
        return False

    def is_error(self):
        return False

    def get_current_temperatures(self):
        return {
            "tool0": {
                "target": self.targets[0],
            },
            "bed": {
                "target": self.targets[1],
            },
        }

    def commands(self, command, tags, force=False):
        if force:
            raise AssertionError("Unexpected force flag")

        self.sent.append(command)

        comm = self._connection._comm
        gcode = command.split()[0]

        self.bridge.on_sending(
            comm, "sending", command,
            None, gcode, tags=tags
        )

        if self.respond:
            if command == "M114":
                response = "X:15.00 Y:20.00 Z:5.00 E:0.00"
            else:
                response = "echo:" + command.split()[-1]

            self.bridge.on_received(
                comm, response
            )

        self.bridge.on_sent(
            comm, "sent", command,
            None, gcode, tags=tags
        )

        if self.after_send:
            self.after_send()


class RuntimeTests(unittest.TestCase):

    def setUp(self):
        self.bridge = ProbeBridge()
        self.printer = FakePrinter(self.bridge)

        self.runtime = ProbeRuntime(
            lambda: self.printer,
            self.bridge,
            timeout=0.25,
        )

        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.runtime.shutdown()

        if self.runtime.thread is not None:
            self.runtime.thread.join(2)

    def finish(self):
        self.runtime.thread.join(2)

        self.assertFalse(
            self.runtime.thread.is_alive()
        )

        return self.runtime.snapshot()

    def test_idle_no_automatic_start(self):
        self.assertEqual(
            self.runtime.snapshot()["state"], "IDLE"
        )
        self.assertEqual(self.printer.sent, [])

    def test_read_only_probe(self):
        self.runtime.start()
        result = self.finish()

        self.assertEqual(
            result["state"], "COMPLETE"
        )

        self.assertEqual(
            result["position"], [15, 20, 5]
        )

        self.assertEqual(len(self.printer.sent), 3)
        self.assertEqual(self.printer.sent[1], "M114")

    def test_offline_blocked(self):
        self.printer.state = "CLOSED"

        with self.assertRaises(ProbeError):
            self.runtime.start()

        self.assertEqual(self.printer.sent, [])

    def test_printing_blocked(self):
        self.printer.state = "PRINTING"

        with self.assertRaises(ProbeError):
            self.runtime.start()

    def test_heating_blocked(self):
        self.printer.targets = (190, 60)

        with self.assertRaises(ProbeError):
            self.runtime.start()

        self.assertEqual(self.printer.sent, [])

    def test_missing_temperature_blocked(self):
        self.printer.targets = (None, 0)

        with self.assertRaises(ProbeError):
            self.runtime.start()

    def test_disconnect_event_cancels(self):
        self.printer.after_send = lambda: (
            self.runtime.on_event("Disconnected")
        )

        self.runtime.start()

        self.assertEqual(
            self.finish()["state"], "CANCELLED"
        )

        self.assertEqual(len(self.printer.sent), 1)

    def test_connection_identity_change(self):
        def replace_comm():
            self.printer._connection._comm = object()

        self.printer.after_send = replace_comm

        self.runtime.start()

        self.assertEqual(
            self.finish()["state"], "ERROR"
        )

        self.assertEqual(len(self.printer.sent), 1)

    def test_timeout_without_response(self):
        self.printer.respond = False
        self.runtime.start()

        self.assertEqual(
            self.finish()["state"], "ERROR"
        )

        self.assertEqual(len(self.printer.sent), 1)

    def test_parallel_start_rejected(self):
        entered = Event()
        release = Event()

        def wait():
            entered.set()
            release.wait(1)

        self.printer.after_send = wait
        self.runtime.start()

        try:
            self.assertTrue(entered.wait(1))

            with self.assertRaises(ProbeError):
                self.runtime.start()

            self.runtime.cancel()

        finally:
            release.set()

        self.assertEqual(
            self.finish()["state"], "CANCELLED"
        )

    def test_shutdown_prevents_start(self):
        self.runtime.shutdown()

        with self.assertRaises(ProbeError):
            self.runtime.start()

    def test_snapshot_is_independent(self):
        value = self.runtime.snapshot()
        value["state"] = "COMPLETE"

        self.assertEqual(
            self.runtime.snapshot()["state"], "IDLE"
        )


if __name__ == "__main__":
    unittest.main()
