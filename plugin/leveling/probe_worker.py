"""Staged read-only probe execution with injected dependencies.

This module is not registered with the running plugin.
No real printer object is constructed here.
"""

from threading import Event, Lock
from time import monotonic
import re

from .probe_bridge import ProbeBridge, ProbeError


ALLOWED_PROBE = re.compile(
    r"(?:M114|M118 E1 LVPROBE_(?:BEGIN|END)_[a-f0-9]{32})"
)


class ProbeWorker:

    def __init__(
        self,
        bridge,
        sender,
        ready,
        connection_epoch,
        poll_seconds=0.01,
        clock=monotonic,
    ):
        if not isinstance(bridge, ProbeBridge):
            raise TypeError("Expected ProbeBridge")

        if not all(
            callable(item)
            for item in (sender, ready, connection_epoch, clock)
        ):
            raise TypeError("Callable dependencies required")

        if not 0 < poll_seconds <= 0.1:
            raise ValueError("Invalid polling interval")

        self.bridge = bridge
        self.sender = sender
        self.ready = ready
        self.connection_epoch = connection_epoch
        self.poll_seconds = poll_seconds
        self.clock = clock

        self.running = Lock()
        self.cancelled = Event()

    def cancel(self):
        self.cancelled.set()
        self.bridge.invalidate("Probe cancelled")

    def _guard(self, epoch):
        if self.cancelled.is_set():
            raise ProbeError("Probe cancelled")

        if not self.ready():
            raise ProbeError("Printer not idle and ready")

        if self.connection_epoch() != epoch:
            raise ProbeError("Connection generation changed")

    def run(self, timeout=30):
        if not self.running.acquire(blocking=False):
            raise ProbeError("Worker already running")

        probe = None

        try:
            self.cancelled.clear()

            epoch = self.connection_epoch()
            self._guard(epoch)

            probe = self.bridge.arm(
                timeout=timeout,
                clock=self.clock
            )

            while True:
                self._guard(epoch)

                state = probe.snapshot()

                if state["state"] == "ERROR":
                    raise ProbeError(
                        state["error"] or "Probe failed"
                    )

                if state["state"] == "COMPLETE":
                    self._guard(epoch)

                    if (
                        state["completed_stages"] != 3
                        or state["position"] is None
                    ):
                        raise ProbeError(
                            "Incomplete probe result"
                        )

                    return state

                stage = probe.take_next()

                if stage is not None:
                    command, tags = stage

                    if not ALLOWED_PROBE.fullmatch(command):
                        raise ProbeError(
                            "Unexpected probe command"
                        )

                    self._guard(epoch)

                    if probe.snapshot()["state"] != "WAITING":
                        raise ProbeError("Probe invalidated")

                    # Never hold a bridge or probe lock while
                    # calling the injected sender.
                    #
                    # A live sender must perform its own
                    # scheduling and cancellation checks.
                    self.sender(command, set(tags))

                self.cancelled.wait(self.poll_seconds)

        except Exception as exc:
            if probe is not None:
                probe.invalidate(
                    "Probe worker stopped: " +
                    type(exc).__name__
                )

            if isinstance(exc, ProbeError):
                raise

            raise ProbeError(
                "Probe worker failed: " +
                type(exc).__name__
            ) from exc

        finally:
            self.running.release()
