"""Explicit, read-only OctoPrint probe runtime.

No movement, heating, homing, mesh mutation or EEPROM
command can be emitted by this runtime.

The worker never starts automatically.
"""

from copy import deepcopy
from threading import Event, RLock, Thread
import math

from .probe_bridge import ProbeBridge, ProbeError
from .probe_worker import ProbeWorker, ALLOWED_PROBE


INVALIDATING_EVENTS = frozenset({
    "Connecting",
    "Connected",
    "Disconnecting",
    "Disconnected",
    "PrinterReset",
    "PrinterStateChanged",
    "PrintStarted",
    "PrintPaused",
    "PrintResumed",
    "PrintCancelling",
    "PrintCancelled",
    "PrintDone",
    "PrintFailed",
    "Error",
    "EStop",
})


class ProbeRuntime:

    def __init__(self, printer_getter, bridge, timeout=30):
        if not callable(printer_getter):
            raise TypeError("Printer getter required")

        if not isinstance(bridge, ProbeBridge):
            raise TypeError("Probe bridge required")

        if not 0 < timeout <= 120:
            raise ValueError("Invalid probe timeout")

        self.printer_getter = printer_getter
        self.bridge = bridge
        self.timeout = timeout
        self.lock = RLock()

        self.thread = None
        self.stop_event = None
        self.worker = None
        self.closed = False

        self.result = {
            "state": "IDLE",
            "position": None,
            "error": None,
        }

    def _identity(self):
        printer = self.printer_getter()

        if printer is None:
            return None

        connection = getattr(printer, "_connection", None)
        comm = getattr(connection, "_comm", None)

        if connection is None or comm is None:
            return None

        return printer, connection, comm

    def _same_identity(self, expected):
        actual = self._identity()

        return (
            actual is not None
            and expected is not None
            and all(a is b for a, b in zip(actual, expected))
        )

    def _ready(self, expected):
        if not self._same_identity(expected):
            return False

        printer = expected[0]

        if printer.get_state_id() != "OPERATIONAL":
            return False

        if (
            not printer.is_operational()
            or not printer.is_ready()
        ):
            return False

        for method in (
            "is_printing",
            "is_paused",
            "is_pausing",
            "is_resuming",
            "is_cancelling",
            "is_finishing",
            "is_error",
        ):
            check = getattr(printer, method, None)

            if not callable(check) or check():
                return False

        temperatures = (
            printer.get_current_temperatures() or {}
        )

        # Cold, idle diagnostic only.
        for name in ("tool0", "bed"):
            value = (
                temperatures.get(name, {})
                .get("target")
            )

            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or value != 0
            ):
                return False

        return self._same_identity(expected)

    def start(self):
        with self.lock:
            if self.closed:
                raise ProbeError("Runtime shut down")

            if self.thread and self.thread.is_alive():
                raise ProbeError("Diagnostic already running")

            identity = self._identity()

            if not self._ready(identity):
                raise ProbeError(
                    "Cold idle connected printer required"
                )

            stop = Event()

            def ready():
                return (
                    not stop.is_set()
                    and self._ready(identity)
                )

            def epoch():
                actual = self._identity()

                if actual is None:
                    return None

                return tuple(id(item) for item in actual)

            def sender(command, tags):
                if not ALLOWED_PROBE.fullmatch(command):
                    raise ProbeError(
                        "Non-diagnostic command rejected"
                    )

                if not ready():
                    raise ProbeError(
                        "Printer changed before dispatch"
                    )

                # Public OctoPrint printer API.
                # No force flag and no direct serial writes.
                identity[0].commands(
                    command,
                    tags=set(tags),
                    force=False,
                )

            worker = ProbeWorker(
                self.bridge,
                sender,
                ready,
                epoch,
            )

            self.worker = worker
            self.stop_event = stop

            self.result = {
                "state": "RUNNING",
                "position": None,
                "error": None,
            }

            def run():
                try:
                    value = worker.run(
                        timeout=self.timeout
                    )

                    if not ready():
                        raise ProbeError(
                            "Printer changed after diagnostic"
                        )

                    result = {
                        "state": "COMPLETE",
                        "position": list(value["position"]),
                        "error": None,
                    }

                except Exception:
                    result = {
                        "state": (
                            "CANCELLED"
                            if stop.is_set()
                            else "ERROR"
                        ),
                        "position": None,
                        "error": (
                            "Diagnostic cancelled"
                            if stop.is_set()
                            else "Diagnostic failed"
                        ),
                    }

                with self.lock:
                    if stop.is_set():
                        result = {
                            "state": "CANCELLED",
                            "position": None,
                            "error": "Diagnostic cancelled",
                        }

                    self.result = result

            self.thread = Thread(
                target=run,
                name="leveling-read-only-probe",
                daemon=True,
            )

            try:
                self.thread.start()

            except Exception:
                self.result = {
                    "state": "ERROR",
                    "position": None,
                    "error": "Worker start failed",
                }
                raise

            return deepcopy(self.result)

    def cancel(self):
        with self.lock:
            if self.result["state"] != "RUNNING":
                return False

            self.stop_event.set()
            self.worker.cancel()

            return True

    def on_event(self, event):
        if event in INVALIDATING_EVENTS:
            self.cancel()

    def shutdown(self):
        with self.lock:
            self.closed = True
            self.cancel()

    def snapshot(self):
        with self.lock:
            return deepcopy(self.result)
