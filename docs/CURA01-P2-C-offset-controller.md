# CURA01-P2-C - Serialized offset controller

The controller connects the existing offset lifecycle
and persistent journal through a simulated printer port.

## Guarantees tested offline

- One controller serializes its operations with an RLock.
- APPLY_PENDING is persisted before offset application.
- Baseline is rechecked after persisting intent.
- Offset application requires readback confirmation.
- Fresh preflight identity and offset values are compared.
- RESET_PENDING is persisted before resetting an offset.
- Reset requires idle state and matching observed offsets.
- Journal failures block further controller operations.
- Unknown ownership requires explicit recovery.
- Existing Heat-Tower code remains unchanged.
- No bed offset writes are issued.
- Physical printing is never authorized.

## Runtime limitations

The simulation_only marker is a development restriction,
not a security boundary.

The controller lock does not serialize external plugins,
other controller instances or native printer operations.

A trusted runtime adapter must establish exclusive offset
ownership and a reliable start interception boundary.

Fresh preflight must be generated from trusted current
file and spool data. Caller-provided results alone are
not proof of authorization.

The fresh preflight integration must account for the
already-owned nonzero offset without ignoring conflicts.

Terminal events before idle state defer offset cleanup.
The runtime must invoke process_deferred_terminal when
idle state is observed. A restart during deferred cleanup
requires recovery because the journal remains non-idle.

check_resume validates offsets before native resume.
The runtime must invoke it at the actual resume boundary.

owned_offset_baseline provides a virtual zero baseline
for trusted fresh preflight while an exact owned offset
is armed. It does not modify native offsets or establish
exclusive ownership against external plugins.

No automatic recovery clearance is implemented.

No OctoPrint hook registration, live printer calls,
deployment, restart or database changes are included.
