"""Offline transcript verifier for a candidate serial protocol.

No serial connection, printer API or command sender is implemented.
Physical motion is not proven by a reported logical position.
"""

import math
import re
from time import monotonic
from uuid import uuid4


class TransportError(RuntimeError):
    pass


NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"

POSITION = re.compile(
    r"^(?:ok\s+)?"
    r"X:\s*(" + NUMBER + r")\s+"
    r"Y:\s*(" + NUMBER + r")\s+"
    r"Z:\s*(" + NUMBER + r")"
    r"(?=\s|$)",
    re.IGNORECASE,
)

ERROR = re.compile(
    r"(?:"
    r"^error\b|"
    r"^!!|"
    r"^resend\b|"
    r"^rs\s|"
    r"^start$|"
    r"unknown command|"
    r"invalid mesh|"
    r"failed to enable|"
    r"printer halted|"
    r"thermal runaway|"
    r"heating failed"
    r")",
    re.IGNORECASE,
)

ALLOWED = re.compile(
    r"(?:"
    r"G21|G90|G28|M420 S0|M400|"
    r"G1(?: [XYZF]" + NUMBER + r")+"
    r")"
)


def parse_position(line):
    match = POSITION.match(line.strip())

    if not match:
        return None

    result = tuple(float(value) for value in match.groups())

    if not all(math.isfinite(value) for value in result):
        return None

    return result


class Exchange:
    """Verify one bounded candidate movement transcript."""

    def __init__(
        self, commands, expected,
        timeout=120, clock=monotonic,
    ):
        commands = tuple(commands)

        if commands and commands[-1] == "M114":
            commands = commands[:-1]

        if not commands or not all(
            isinstance(cmd, str) and ALLOWED.fullmatch(cmd)
            for cmd in commands
        ):
            raise ValueError("Unsupported movement plan")

        if len(expected) != 3 or not all(
            type(value) in (float, int)
            and math.isfinite(value)
            for value in expected
        ):
            raise ValueError("Invalid expected position")

        if (
            type(timeout) not in (float, int)
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("Invalid timeout")

        self.nonce = uuid4().hex

        self.begin = "LVBEGIN_" + self.nonce
        self.end = "LVEND_" + self.nonce

        self.commands = (
            "M118 E1 " + self.begin,
            *commands,
            "M400",
            "M114",
            "M118 E1 " + self.end,
        )

        self.expected = tuple(expected)
        self.clock = clock
        self.deadline = clock() + timeout

        self.sent_count = 0
        self.begun = False
        self.position = None
        self.position_requested = False
        self.barrier_sent = False

        self.state = "WAITING"
        self.error = None

    def tag(self, index):
        return f"leveling:{self.nonce}:{index}"

    def tagged_plan(self):
        return tuple(
            (command, frozenset({self.tag(index)}))
            for index, command in enumerate(self.commands)
        )

    def fail(self, reason):
        self.state = "ERROR"
        self.error = reason
        raise TransportError(reason)

    def check_timeout(self):
        if (
            self.state == "WAITING"
            and self.clock() >= self.deadline
        ):
            self.fail("Firmware response timeout")

        return self.state

    def sent(self, command, tags):
        self.check_timeout()

        if self.state != "WAITING":
            return

        tags = set(tags or ())
        own = {
            tag for tag in tags
            if tag.startswith("leveling:")
        }

        if not own:
            # Periodic temperature query is non-mutating.
            if command.strip() == "M105":
                return

            self.fail("External command during movement")

        index = self.sent_count

        if index >= len(self.commands):
            self.fail("Unexpected additional command")

        if own != {self.tag(index)}:
            self.fail("Command tag or sequence mismatch")

        if command.strip() != self.commands[index]:
            self.fail("Command rewritten or changed")

        if index > 0 and not self.begun:
            self.fail("Missing transaction start marker")

        if command == "M400":
            self.barrier_sent = True

        if command == "M114":
            if not self.barrier_sent:
                self.fail("Position requested before barrier")

            self.position_requested = True

        if index == len(self.commands) - 1:
            if self.position is None:
                self.fail("Missing position before end marker")

        self.sent_count += 1

    def receive(self, line):
        self.check_timeout()

        if self.state != "WAITING":
            return

        text = line.strip()

        if ERROR.search(text):
            self.fail("Firmware reported an error")

        if text == "echo:" + self.begin:
            if self.sent_count != 1 or self.begun:
                self.fail("Unexpected start marker")

            self.begun = True
            return

        if text == "echo:" + self.end:
            if not self.begun:
                self.fail("End marker without start")

            if self.sent_count != len(self.commands):
                self.fail("End marker before command sequence completed")

            if self.position is None:
                self.fail("End marker without position")

            self.state = "COMPLETE"
            return

        if (
            self.begun
            and self.position_requested
        ):
            position = parse_position(text)

            if position is not None:
                if self.position is not None:
                    self.fail("Ambiguous duplicate position response")

                # Candidate tolerance only; verify reported precision
                # on actual firmware before hardware use.
                if any(
                    abs(actual - wanted) > 0.004
                    for actual, wanted in zip(
                        position, self.expected
                    )
                ):
                    self.fail("Reported position mismatch")

                self.position = position

    def disconnected(self):
        if self.state == "WAITING":
            self.fail("Connection lost")

    def printer_state_changed(self):
        if self.state == "WAITING":
            self.fail("Printer state changed")
