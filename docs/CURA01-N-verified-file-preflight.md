# CURA01-N - Verified file preflight

The strict G-code inspector now runs directly on a private
temporary snapshot of the selected file.

Both existing parsers receive the same immutable byte content.
External inspection results are rejected.

The source file remains unchanged. Temporary snapshots are
removed after inspection.

The result is still an offline preparation result, not a
physical print authorization.

Before productive integration, the runtime must additionally:

- Resolve the selected path through trusted OctoPrint storage.
- Verify that the actual print job uses the inspected content.
- Bind the result to the current spool and selected job.
- Intercept all relevant print-start entry paths.
- Manage and reset native temperature offsets.
- Preserve the existing trusted Heat-Tower workflow.
- Provide actionable feedback for blocked or review results.

Synthetic calibration records used in acceptance tests are
not real calibration records and must never be persisted.

No printer commands, database writes or runtime installation
are performed by this package.
