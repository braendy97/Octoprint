import unittest

from plugin.leveling.probe_bridge import (
    ProbeBridge,
    ProbeError,
)
from plugin.leveling.probe_worker import ProbeWorker


class WorkerTests(unittest.TestCase):

    def setUp(self):
        self.bridge = ProbeBridge()
        self.comm = object()
        self.ready = True
        self.epoch = 1
        self.sent = []
        self.after_send = None

        self.worker = ProbeWorker(
            self.bridge,
            self.sender,
            lambda: self.ready,
            lambda: self.epoch,
            poll_seconds=0.001
        )

    def sender(self, command, tags):
        self.sent.append(command)

        gcode = command.split()[0]

        self.bridge.on_sending(
            self.comm, "sending",
            command, None, gcode, tags=tags
        )

        if command == "M114":
            response = "X:15.00 Y:20.00 Z:5.00 E:0.00"
        else:
            response = "echo:" + command.split()[-1]

        # Intentionally deliver response before sent hook.
        self.bridge.on_received(
            self.comm, response
        )

        self.bridge.on_sent(
            self.comm, "sent",
            command, None, gcode, tags=tags
        )

        if self.after_send:
            self.after_send()

    def test_complete_worker(self):
        result = self.worker.run()

        self.assertEqual(result["state"], "COMPLETE")
        self.assertEqual(result["position"], (15, 20, 5))
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.sent[1], "M114")

    def test_disconnected_precheck(self):
        self.ready = False

        with self.assertRaises(ProbeError):
            self.worker.run()

        self.assertEqual(self.sent, [])

    def test_cancel_stops_next_command(self):
        self.after_send = self.worker.cancel

        with self.assertRaises(ProbeError):
            self.worker.run()

        self.assertEqual(len(self.sent), 1)

    def test_readiness_loss(self):
        def lose():
            self.ready = False

        self.after_send = lose

        with self.assertRaises(ProbeError):
            self.worker.run()

        self.assertEqual(len(self.sent), 1)

    def test_connection_generation_change(self):
        def change():
            self.epoch += 1

        self.after_send = change

        with self.assertRaises(ProbeError):
            self.worker.run()

        self.assertEqual(len(self.sent), 1)

    def test_sender_failure(self):
        def broken(command, tags):
            raise OSError("Mock sender failure")

        self.worker.sender = broken

        with self.assertRaises(ProbeError):
            self.worker.run()

        self.assertEqual(
            self.bridge.probe.snapshot()["state"],
            "ERROR"
        )

    def test_no_response_timeout(self):
        self.worker.sender = lambda cmd, tags: (
            self.sent.append(cmd)
        )

        with self.assertRaises(ProbeError):
            self.worker.run(timeout=0.015)

        self.assertEqual(len(self.sent), 1)

    def test_parallel_worker_rejected(self):
        self.assertTrue(
            self.worker.running.acquire(blocking=False)
        )

        try:
            with self.assertRaises(ProbeError):
                self.worker.run()

            self.assertEqual(self.sent, [])

        finally:
            self.worker.running.release()

    def test_worker_reusable_after_completion(self):
        self.worker.run()
        self.worker.run()

        self.assertEqual(len(self.sent), 6)

        self.assertNotEqual(
            self.sent[0], self.sent[3]
        )

    def test_no_automatic_restart_after_error(self):
        self.after_send = self.worker.cancel

        with self.assertRaises(ProbeError):
            self.worker.run()

        self.assertEqual(len(self.sent), 1)

        self.assertFalse(self.worker.running.locked())


if __name__ == "__main__":
    unittest.main()
