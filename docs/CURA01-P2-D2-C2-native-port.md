# CURA01-P2-D2-C2 - Native offset port

The controller now supports explicit native mode.

Simulation remains the default and the simulation factory
still rejects native ports.

The native adapter binds to a specific OctoPrint printer
connection and invalidates itself after detecting replacement.

It checks native offset capability, operational state,
external offset writers and idle state before offset writes.

Only finite tool0 offsets may be written. Native readback
is required and the published offset state is synchronized.

The existing ownership journal and controller lifecycle
remain responsible for apply, verification and reset.

Thirteen additional tests exercise the adapter using
offline connection doubles.

No production factory is registered. Runtime serialization,
actual connection lifecycle, settings binding, event mapping
and dispatch integration are still required.

Connection observations are not an atomic guarantee against
all concurrent changes. The final runtime must coordinate
native dispatch and offset ownership.
