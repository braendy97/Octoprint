# CURA01-P2-D2-C3 - Native dispatch session

NativeDispatchSession connects the existing verified file
source, controller, ownership journal and native reader.

The original filename remains visible through getFilename,
while native file reads use a sealed descriptor path.

The session checks native selection, preflight identity,
runtime identity and offset ownership. It is single-use.
Resume requests are serialized until their native event.

Terminal cleanup retains ownership until the printer is idle.
The sealed descriptor is released before offset reset.

Seven additional acceptance checks invoke the installed
OctoPrint MachineCom.startPrint implementation on an
isolated communication double. No serial port is opened.

The material source and native event delivery are supplied
by the test harness.

Production registration remains disabled. The caller must
exclusively gate native dispatch, coordinate concurrent
offset writers and supply trusted session-specific events.

The test does not establish atomicity against unrelated
native callers or actual serial queue and callback timing.
