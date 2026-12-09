# CURA01-P2-D2-A - Native entry simulation

## Native reference

OctoPrint 2.0.3 source inspection.

Baseline:
e2c17d92e65a9c30889b3ba8960d54233d5db0c1

## Implemented offline contracts

- Existing offset controller extended.
- Regular start_print entry.
- Immediate set_job(print_after_select=True) entry.
- Native implicit start suppressed.
- Both start paths routed through the same guard.
- Initial and fresh preflight checks.
- Selected job identity revalidation.
- Owned temperature offset readback.
- Duplicate start protection.
- Resume validation.
- Ambiguous dispatch enters recovery.
- No positioned recovery starts.
- Heat-Tower baseline contract retained.

## Safety boundary

The new factory is simulation-only.

It must not be registered as a production OctoPrint
printer.factory hook.

The fake native printer and fake port cannot establish
a physical printer safety guarantee.

A simulated native dispatch does not confirm that an
actual print has started.

## Regression procedure

Windows:

Use the isolated OctoPrint-Test Python environment.

Run:

python -B -m pytest tests --ignore=tests/test_tower_print.py -q

Raspberry Pi:

Run all 11 test_tower_print.py integration tests
with the real CuraEngine in an isolated temporary HOME.

Use exact Git source snapshots, verified SHA256
transfers and the existing verified Cura resources.

The tests use FakePrinter and FakeFileManager.
They must not issue real printer commands.

Both regression stages must pass before commit and push.

## Remaining production work

- Actual spool and immutable file identity provider.
- Native offset readback and production ownership port.
- Native connection-level dispatch verification.
- Immutable G-code execution boundary.
- Native event ordering and cleanup.
- External offset writer coordination.
- Heat-Tower exception routing.
- Native API rejection and error propagation.
- Production printer.factory registration.
- Controlled live acceptance.

No production deployment is part of this package.
