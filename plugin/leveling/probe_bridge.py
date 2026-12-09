"""Passive serial-hook bridge for a staged read-only probe.

No hardware command sender is implemented in this module.
Hooks never suppress, replace or generate printer traffic.
"""

from threading import RLock
from time import monotonic
from uuid import uuid4

from .transport import ERROR, parse_position


class ProbeError(RuntimeError):
    pass


class ReadOnlyProbe:

    def __init__(self, timeout=30, clock=monotonic):
        if type(timeout) not in (int, float):
            raise ValueError("Invalid timeout")

        if not 0 < timeout <= 120:
            raise ValueError("Invalid timeout")

        self.lock = RLock()
        self.clock = clock
        self.deadline = clock() + timeout

        self.nonce = uuid4().hex

        self.begin = "LVPROBE_BEGIN_" + self.nonce
        self.end = "LVPROBE_END_" + self.nonce

        self.commands = (
            "M118 E1 " + self.begin,
            "M114",
            "M118 E1 " + self.end,
        )

        self.index = 0
        self.issued = False
        self.sending = False
        self.sent = False
        self.response = False

        self.comm = None
        self.position = None
        self.state = "WAITING"
        self.error = None

    def _fail(self, reason):
        if self.state == "WAITING":
            self.state = "ERROR"
            self.error = reason

    def invalidate(self, reason="Connection or state changed"):
        with self.lock:
            self._fail(reason)

    def _check(self):
        if (
            self.state == "WAITING"
            and self.clock() >= self.deadline
        ):
            self._fail("Probe timeout")

        return self.state == "WAITING"

    def _tag(self):
        return "leveling:probe:" + self.nonce + ":" + str(self.index)

    def take_next(self):
        """Reserve one command for a future external worker.

        Merely returns data. Does not send anything.
        No further command is issued until the preceding
        sent hook and matching response are both observed.
        """
        with self.lock:
            if not self._check():
                return None

            if self.issued:
                return None

            self.issued = True

            return self.commands[self.index], frozenset({
                self._tag()
            })

    def _advance(self):
        if not (self.sent and self.response):
            return

        self.index += 1
        self.issued = False
        self.sending = False
        self.sent = False
        self.response = False

        if self.index == len(self.commands):
            self.state = "COMPLETE"

    def observe_command(self, comm, phase, command, tags):
        with self.lock:
            if not self._check():
                return

            tags = set(tags or ())
            own = {
                tag for tag in tags
                if isinstance(tag, str)
                and tag.startswith("leveling:")
            }

            # Permit unrelated periodic temperature polling.
            if not own and command.strip() == "M105":
                return

            if not self.issued:
                self._fail("Unexpected command outside reserved stage")
                return

            if own != {self._tag()}:
                self._fail("Unexpected external command or tag")
                return

            if command.strip() != self.commands[self.index]:
                self._fail("Unexpected command rewrite")
                return

            if self.comm is None:
                if phase != "sending":
                    self._fail("Missing sending observation")
                    return

                self.comm = comm

            elif self.comm is not comm:
                self._fail("Serial connection identity changed")
                return

            if phase == "sending":
                if self.sending or self.sent:
                    self._fail("Duplicate sending observation")
                    return

                self.sending = True

            elif phase == "sent":
                if not self.sending or self.sent:
                    self._fail("Unexpected sent observation")
                    return

                self.sent = True
                self._advance()

    def observe_response(self, comm, line):
        with self.lock:
            if not self._check():
                return

            if self.comm is not None and comm is not self.comm:
                self._fail("Serial connection identity changed")
                return

            if not isinstance(line, str):
                self._fail("Unexpected response type")
                return

            text = line.strip()

            if ERROR.search(text):
                self._fail("Firmware error during probe")
                return

            if not self.issued or not self.sending:
                return

            if self.index in (0, 2):
                wanted = self.begin if self.index == 0 else self.end

                if text.startswith("echo:"):
                    marker = text[len("echo:"):].strip()

                    if marker == wanted:
                        if self.response:
                            self._fail("Duplicate transaction marker")
                            return

                        self.response = True

                    elif marker.startswith("LVPROBE_"):
                        self._fail("Unexpected transaction marker")
                        return

            elif self.index == 1:
                position = parse_position(text)

                if position is not None:
                    if self.response:
                        self._fail("Duplicate position response")
                        return

                    self.position = position
                    self.response = True

            self._advance()

    def snapshot(self):
        with self.lock:
            self._check()

            return {
                "state": self.state,
                "completed_stages": self.index,
                "total_stages": len(self.commands),
                "position": self.position,
                "error": self.error,
            }


class ProbeBridge:
    """OctoPrint-compatible, non-mutating hooks.

    No probe is armed by default. Arming and consuming
    a probe are currently limited to offline tests.
    """

    def __init__(self):
        self.lock = RLock()
        self.probe = None

    def arm(self, timeout=30, clock=monotonic):
        with self.lock:
            if (
                self.probe is not None
                and self.probe.snapshot()["state"] == "WAITING"
            ):
                raise ProbeError("Probe already active")

            self.probe = ReadOnlyProbe(timeout, clock)

            return self.probe

    def invalidate(self, reason="Connection or state changed"):
        with self.lock:
            if self.probe is not None:
                self.probe.invalidate(reason)

    def _command(self, comm, phase, command, tags):
        with self.lock:
            probe = self.probe

        if probe is None:
            return

        try:
            probe.observe_command(
                comm, phase, command, tags
            )

        except Exception:
            probe.invalidate("Command observer failure")

    def on_sending(
        self, comm, phase, command,
        command_type, gcode, subcode=None,
        tags=None, **kwargs
    ):
        self._command(comm, phase, command, tags)

        # None means keep the outgoing command unchanged.
        return None

    def on_sent(
        self, comm, phase, command,
        command_type, gcode, subcode=None,
        tags=None, **kwargs
    ):
        self._command(comm, phase, command, tags)

        return None

    def on_received(self, comm, line, **kwargs):
        with self.lock:
            probe = self.probe

        if probe is not None:
            try:
                probe.observe_response(comm, line)

            except Exception:
                probe.invalidate("Response observer failure")

        # Never return None: OctoPrint would discard the line.
        return line

    def hooks(self):
        return {
            "octoprint.comm.protocol.gcode.sending":
                self.on_sending,
            "octoprint.comm.protocol.gcode.sent":
                self.on_sent,
            "octoprint.comm.protocol.gcode.received":
                self.on_received,
        }
