"""Marked, sequential printer transactions.

This candidate transport is not registered in the deployed
plugin. Mutation is disabled for the actual printer profile.

No raw serial writes and no automatic retries.
"""

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock, RLock
from time import monotonic, sleep
from uuid import uuid4
import math
import re

from .motion_steps import MotionPlanner
from .transport import ERROR


class TransactionError(RuntimeError):
    pass


READ_ONLY = frozenset({
    "M114",
    "M115",
    "M119",
    "M211",
    "M420",
    "M503",
    "G29 S0",
    "M400",
})

PREFIX = "leveling:tx:"
MARKER_PREFIX = "LVTX_"
NUM = r"[+-]?\d{1,5}(?:\.\d{1,3})?"


class CommandPolicy:

    def __init__(
        self,
        profile,
        allow_mutation=False,
        allow_eeprom=False,
    ):
        self.profile = deepcopy(profile)
        self.planner = MotionPlanner(self.profile)

        self.allow_mutation = allow_mutation is True
        self.allow_eeprom = allow_eeprom is True

    def _range(self, value, low, high):
        return Decimal(str(low)) <= Decimal(value) <= Decimal(str(high))

    def permits(self, command):
        if not isinstance(command, str):
            return False

        if not command or len(command) > 80:
            return False

        if command in READ_ONLY:
            return True

        if not (
            self.allow_mutation
            and self.planner.approved()
        ):
            return False

        if command in {
            "G21", "G90", "G28",
            "M420 S0", "M420 S1",
        }:
            return True

        if command == "M500":
            return self.allow_eeprom

        match = re.fullmatch(
            r"G1 Z(" + NUM + r") F(60|120|300)",
            command
        )

        if match:
            return self._range(
                match.group(1),
                *self.profile["firmware_bounds_mm"]["z"]
            )

        match = re.fullmatch(
            r"G1 X(" + NUM + r") Y(" + NUM + r") F1800",
            command
        )

        if match:
            xy = tuple(
                float(value)
                for value in match.groups()
            )

            return xy in self.planner.allowed_xy

        match = re.fullmatch(
            r"(M104|M140) S(\d{1,3})",
            command
        )

        if match:
            maximum = (
                250 if match.group(1) == "M104" else 100
            )

            return self._range(
                match.group(2), 0, maximum
            )

        match = re.fullmatch(
            r"G29 S3 I([0-4]) J([0-4]) Z(" + NUM + r")",
            command
        )

        if match:
            return self._range(
                match.group(3), -2, 2
            )

        match = re.fullmatch(
            r"G29 S4 Z(" + NUM + r")",
            command
        )

        if match:
            return self._range(
                match.group(1), -2, 2
            )

        return False


@dataclass(frozen=True)
class CommandResult:
    command: str
    lines: tuple


class MarkedTransport:
    """One active transaction batch per instance.

    The sender is injected, normally through the public
    OctoPrint printer.commands API.

    For a live adapter, the guard must verify the exact
    connection, machine state, operation lease and approval.

    This module alone cannot guarantee exclusive control
    over touchscreen or emergency firmware operations.
    """

    def __init__(self, policy):
        if not isinstance(policy, CommandPolicy):
            raise TypeError("Command policy required")

        self.policy = policy
        self.lock = RLock()
        self.run_lock = Lock()

        self.active = False
        self.comm = None
        self.failure = None

        self.command = None
        self.tag = None
        self.marker = None

        self.sending = False
        self.sent = False
        self.matched = False
        self.collecting = False
        self.lines = []

    def cancel(self, reason="Transaction cancelled"):
        with self.lock:
            if self.active and self.failure is None:
                self.failure = str(reason)

    def _owns(self, tags):
        return {
            tag for tag in (tags or ())
            if isinstance(tag, str)
            and tag.startswith(PREFIX)
        }

    def _observe_outgoing(
        self, comm, phase, command, tags
    ):
        own = self._owns(tags)

        with self.lock:
            if not self.active:
                # Reject stale commands still in the queue.
                if own and phase == "sending":
                    return []

                return None

            if not own:
                if command.strip() != "M105":
                    self.cancel(
                        "External command during transaction"
                    )

                # Do not suppress external commands.
                return None

            valid = (
                self.failure is None
                and comm is self.comm
                and own == {self.tag}
                and command.strip() == self.command
            )

            if not valid:
                self.cancel(
                    "Unexpected transaction command"
                )

                return [] if phase == "sending" else None

            if phase == "sending":
                if self.sending or self.sent:
                    self.cancel(
                        "Duplicate sending observation"
                    )
                    return []

                self.sending = True

            elif phase == "sent":
                if not self.sending or self.sent:
                    self.cancel(
                        "Unexpected sent observation"
                    )
                    return None

                self.sent = True

            return None

    def on_sending(
        self, comm, phase, command,
        command_type, gcode, subcode=None,
        tags=None, **kwargs
    ):
        try:
            return self._observe_outgoing(
                comm, "sending", command, tags
            )

        except Exception:
            self.cancel("Sending observer error")

            return [] if self._owns(tags) else None

    def on_sent(
        self, comm, phase, command,
        command_type, gcode, subcode=None,
        tags=None, **kwargs
    ):
        try:
            self._observe_outgoing(
                comm, "sent", command, tags
            )

        except Exception:
            self.cancel("Sent observer error")

        return None

    def on_received(self, comm, line, **kwargs):
        with self.lock:
            if not self.active or self.failure is not None:
                return line

            if comm is not self.comm:
                self.cancel("Serial connection changed")
                return line

            if not isinstance(line, str):
                self.cancel("Invalid firmware response")
                return line

            text = line.strip()

            if ERROR.search(text):
                self.cancel("Firmware error")
                return line

            marker = (
                text[5:].strip()
                if text.startswith("echo:")
                else None
            )

            if (
                marker is not None
                and marker.startswith(MARKER_PREFIX)
            ):
                if (
                    not self.sending
                    or self.marker is None
                    or self.marker != marker
                    or self.matched
                ):
                    self.cancel(
                        "Unexpected transaction marker"
                    )

                    return line

                self.matched = True

                if marker.startswith("LVTX_END_"):
                    self.collecting = False

                return line

            if self.collecting:
                if len(text) > 2048 or len(self.lines) >= 512:
                    self.cancel("Response size limit exceeded")

                else:
                    self.lines.append(text)

        # Preserve firmware traffic for OctoPrint.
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

    def _check(self, guard, deadline):
        if monotonic() >= deadline:
            self.cancel("Transaction timeout")

        if guard() is not True:
            self.cancel("Operation guard rejected transaction")

        with self.lock:
            if self.failure is not None:
                raise TransactionError(self.failure)

    def _stage(
        self, command, tag, marker,
        collect, sender, guard, deadline
    ):
        self._check(guard, deadline)

        with self.lock:
            if self.failure is not None:
                raise TransactionError(self.failure)

            self.command = command
            self.tag = tag
            self.marker = marker

            self.sending = False
            self.sent = False
            self.matched = False

            if collect:
                self.collecting = True

        self._check(guard, deadline)

        # Do not hold hook locks while dispatching.
        sender(command, {tag})

        while True:
            self._check(guard, deadline)

            with self.lock:
                done = (
                    self.sent
                    and (
                        marker is None
                        or self.matched
                    )
                )

                if done:
                    return

            sleep(0.005)

    def run(
        self,
        commands,
        comm,
        sender,
        guard,
        timeout=120,
    ):
        if isinstance(commands, (str, bytes)):
            raise TransactionError(
                "Command sequence required"
            )

        commands = tuple(commands)

        if (
            not commands
            or len(commands) > 40
            or not all(
                self.policy.permits(command)
                for command in commands
            )
        ):
            raise TransactionError(
                "Command sequence is not permitted"
            )

        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= 600
        ):
            raise TransactionError("Invalid timeout")

        if comm is None:
            raise TransactionError("No serial connection")

        if not callable(sender) or not callable(guard):
            raise TransactionError("Missing dependencies")

        if not self.run_lock.acquire(blocking=False):
            raise TransactionError(
                "Another transaction is active"
            )

        try:
            with self.lock:
                self.active = True
                self.comm = comm
                self.failure = None
                self.collecting = False

            deadline = monotonic() + timeout
            nonce = uuid4().hex
            results = []

            for index, command in enumerate(commands):
                start = f"LVTX_BEGIN_{nonce}_{index}"
                end = f"LVTX_END_{nonce}_{index}"
                tag = f"{PREFIX}{nonce}:{index}:"

                with self.lock:
                    self.lines = []

                self._stage(
                    "M118 E1 " + start,
                    tag + "begin",
                    start,
                    False,
                    sender,
                    guard,
                    deadline,
                )

                self._stage(
                    command,
                    tag + "command",
                    None,
                    True,
                    sender,
                    guard,
                    deadline,
                )

                self._stage(
                    "M118 E1 " + end,
                    tag + "end",
                    end,
                    False,
                    sender,
                    guard,
                    deadline,
                )

                with self.lock:
                    results.append(
                        CommandResult(
                            command,
                            tuple(self.lines)
                        )
                    )

            self._check(guard, deadline)

            return tuple(results)

        except TransactionError:
            raise

        except Exception as exc:
            self.cancel("Transaction execution failed")

            raise TransactionError(
                "Transaction execution failed"
            ) from exc

        finally:
            with self.lock:
                self.active = False
                self.comm = None
                self.command = None
                self.tag = None
                self.marker = None
                self.collecting = False
                self.lines = []

            self.run_lock.release()
