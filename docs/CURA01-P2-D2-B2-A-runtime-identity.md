# CURA01-P2-D2-B2-A - Runtime identity

## Offline scope

The full prestart identity remains unchanged.
It includes inventory and is retained in the controller journal.

The optional runtime binding is captured immediately before
simulated native dispatch and is tied to the original
approved prestart identity.

Runtime verification excludes only the four changing
consumption counters: used and remaining weight and length.

Material, roll identity, file path, file SHA256, calibration,
registration, total inventory, spool validity, and reported
issues remain checked. External offset writers must remain
disabled.

## Resume

The current runtime fingerprint must match the captured
fingerprint. The original controller job identity is then
used to verify the existing journal and owned offsets.

Normal inventory consumption alone does not invalidate
the original controller identity.

Empty, inactive, changed or unverifiable spools remain
blocked.

## Boundaries

The runtime binding is currently in memory only.
Missing runtime context fails closed. Restart recovery
requires further design and testing.

The original simulation factory remains compatible with
existing tests that do not supply runtime callbacks.

This is not a production printer factory. No real print
authorization or hardware access is implemented.

Immutable execution, native event mapping, concurrent
resume handling and production registration remain open.

## Regression

Thirteen additional tests exercise normal consumption,
changed runtime identity, missing binding, invalid callback
configuration and stale prestart identity.
