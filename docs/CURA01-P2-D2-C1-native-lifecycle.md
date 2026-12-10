# CURA01-P2-D2-C1 - Native reader lifecycle

The guarded reader session combines a sealed G-code
snapshot, the existing simulated offset controller,
the ownership journal and the real OctoPrint reader.

Native MachineCom offset getter and setter implementations
are exercised on an in-memory object, not a connection.

Six integration checks cover:

- Start, pause, resume, completion and offset reset.
- Cancellation and offset reset.
- Failure and offset reset.
- Deferred terminal cleanup until printer idle.
- External offset conflicts without overwriting them.
- Rejected file identity and offset reset.

The previous eight native reader checks remain active.

The reader session validates offset ownership before
opening the snapshot and on native offset callbacks.

It retains the immutable descriptor until reader closure.

This is not a production printer factory. Job events and
idle state are supplied by the offline harness. Actual
native event mapping, dispatch ownership, coordination
with other plugins and production activation remain open.

No live printer or serial port is opened.
