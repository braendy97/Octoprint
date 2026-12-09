# CURA01-J - Unified material preflight

## Architecture

material_core is the authoritative material identity and
compatibility implementation.

spoolmanager_adapter provides the selected spool snapshot
and quantity evaluation.

print_material_policy provides temperature planning only
within this unified preflight.

The existing standalone modules remain available for
regression compatibility. Their duplicate identity paths
are not invoked by this unified workflow.

## Safety

No physical print authorization is returned.

Material mismatch and insufficient filament are blocked.

Unknown quantity, incomplete metadata, unknown calibration,
nonstandard heating schedules and existing offset conflicts
require review.

Density remains optional.

A confirmed calibration must match the selected spool ID
and material. The supplied calibration object must come
from a trusted persistence layer in the future runtime.

No default temperature limits are assumed.

The first-layer temperature difference is preserved through
the existing temperature planning policy.

Special calibration jobs require their own trusted workflow.

## Limitations

This is an offline integration layer.

The older G-code inspector still requires reconciliation
with material_core, particularly for unusual G-code syntax
and unsupported heater commands.

The new workflow is not an exhaustive G-code safety validator.

MAT05 calibration persistence has not yet been connected.

Native temperature offsets have not been applied.

Central print-start interception and runtime acceptance
remain pending.

Real local PLA and PETG metadata acceptance: PASS.
