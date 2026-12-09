import unittest

from plugin.leveling.transport import (
    Exchange,
    TransportError,
    parse_position,
)


class TransportTests(unittest.TestCase):

    def setUp(self):
        self.time = 0

        self.exchange = Exchange(
            ("G90", "G1 Z5 F300", "M400",
             "G1 X15 Y15 F1800", "G1 Z0 F120", "M114"),
            (15, 15, 0),
            clock=lambda: self.time,
        )

    def send_next(self):
        ex = self.exchange

        index = ex.sent_count

        cmd, tags = ex.tagged_plan()[index]

        ex.sent(cmd, tags)

        return cmd

    def begin(self):
        self.send_next()

        self.exchange.receive(
            "echo:" + self.exchange.begin
        )

    def through_position_request(self):
        self.begin()

        while self.send_next() != "M114":
            pass

    def position(self, line="X:15.00 Y:15.00 Z:0.00 E:0.00"):
        self.exchange.receive(line)

    def test_correct_complete_exchange(self):
        self.through_position_request()
        self.position()

        self.assertEqual(self.exchange.state, "WAITING")

        self.send_next()

        self.exchange.receive(
            "echo:" + self.exchange.end
        )

        self.assertEqual(self.exchange.state, "COMPLETE")

    def test_generic_ok_not_completion(self):
        self.begin()

        for _ in range(10):
            self.exchange.receive("ok")

        self.assertEqual(self.exchange.state, "WAITING")

    def test_position_parser(self):
        self.assertEqual(
            parse_position(
                "X:15.00 Y:15.00 Z:0.01 E:0.00 "
                "Count X:1200 Y:1200 Z:8"
            ),
            (15.0, 15.0, 0.01)
        )

    def test_step_difference_detected(self):
        self.through_position_request()

        with self.assertRaises(TransportError):
            self.position("X:15 Y:15 Z:0.01 E:0")

    def test_wrong_position(self):
        self.through_position_request()

        with self.assertRaises(TransportError):
            self.position("X:100 Y:15 Z:0 E:0")

        self.assertEqual(self.exchange.state, "ERROR")

    def test_position_before_request_ignored(self):
        self.begin()
        self.position()

        self.assertIsNone(self.exchange.position)

    def test_missing_position(self):
        self.through_position_request()

        with self.assertRaises(TransportError):
            self.send_next()

    def test_duplicate_position(self):
        self.through_position_request()
        self.position()

        with self.assertRaises(TransportError):
            self.position()

    def test_wrong_marker_not_completion(self):
        self.through_position_request()
        self.position()
        self.send_next()

        self.exchange.receive("echo:LVEND_WRONG")

        self.assertEqual(self.exchange.state, "WAITING")

    def test_early_end_marker(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.receive(
                "echo:" + self.exchange.end
            )

    def test_missing_begin_marker(self):
        self.send_next()

        with self.assertRaises(TransportError):
            self.send_next()

    def test_wrong_tag(self):
        with self.assertRaises(TransportError):
            self.exchange.sent(
                self.exchange.commands[0],
                {"leveling:foreign:0"}
            )

    def test_rewritten_command(self):
        with self.assertRaises(TransportError):
            self.exchange.sent(
                "G28",
                {self.exchange.tag(0)}
            )

    def test_external_movement(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.sent(
                "G1 X100", {"source:api"}
            )

    def test_temperature_query_permitted(self):
        self.begin()

        self.exchange.sent("M105", {"source:plugin"})
        self.exchange.receive("ok T:20 /0 B:20 /0")

        self.assertEqual(self.exchange.state, "WAITING")

    def test_timeout(self):
        self.time = 121

        with self.assertRaises(TransportError):
            self.exchange.check_timeout()

    def test_disconnect(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.disconnected()

        self.assertEqual(self.exchange.state, "ERROR")

    def test_print_state_change(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.printer_state_changed()

    def test_resend(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.receive("Resend: 123")

    def test_firmware_error(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.receive("Error:Printer halted")

    def test_invalid_mesh(self):
        self.begin()

        with self.assertRaises(TransportError):
            self.exchange.receive("echo:Invalid mesh")

    def test_busy_not_completion(self):
        self.begin()
        self.exchange.receive("echo:busy: processing")

        self.assertEqual(self.exchange.state, "WAITING")

    def test_rejected_unapproved_command(self):
        for command in (
            "M500",
            "M211 S0",
            "M104 S190",
            "G90\nG28",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    Exchange((command,), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
