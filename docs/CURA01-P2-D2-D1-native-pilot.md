# CURA01-P2-D2-D1 - Single-job native pilot

The pilot printer is a deliberately restricted integration
candidate for the first supervised physical print.

Approval binds the original local G-code path, SHA256 and
spool database identity. It permits one dispatch attempt
per pilot printer instance.

The subclass routes native start and resume through the
previously tested dispatch session and maps native callbacks.

Other file selections, duplicate starts and public offset
writes during owned execution are blocked.

Existing pause and cancellation implementations remain
inherited from OctoPrint.

This module is not registered at import. Existing normal
printing and Heat-Tower behavior are unchanged.

The actual factory registration, installation, settings
binding and on-device verification remain mandatory before
physical operation.

The pilot requires exclusive operator use: no concurrent
SpoolManager changes, printer-side SD start, direct private
connection calls or unrelated leveling operations.

Disconnect, uncertain callbacks and ownership conflicts
must not automatically clear the journal or retry a print.

The pilot is a temporary acceptance configuration, not
the final unrestricted production feature.
