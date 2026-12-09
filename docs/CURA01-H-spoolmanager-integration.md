# CURA01-H - SpoolManager integration inventory

## Current state

Base commit: 8c2c9b45b60c90ca64c26d99d033f8ca5facf8e0

Target slicer: UltiMaker Cura 5.14.

The material metadata template is present in the repository.

PLA and PETG samples were supplied by the user for review.
The earlier automated local acceptance failed because both
files were missing from its expected directory.

Automated sample acceptance remains pending.

## Architecture

- Reuse the existing SpoolManager selection and inventory.
- Do not create a second independent spool inventory.
- Consolidate existing material normalization and decisions.
- Never identify a material from temperature alone.
- Reject incompatible material types.
- Preserve optional density.
- Treat unavailable remaining-weight information as unknown.
- Use only confirmed calibration values for corrections.
- Prevent duplicate temperature offsets.
- Preserve zero-temperature shutdown commands.
- Preserve trusted Heat-Tower workflows.
- Do not authorize special jobs from filenames alone.
- Verify every supported print-start path before deployment.
- Do not rely on PRINT_STARTED as a pre-start veto.

## Technical inventory

Read-only local and remote source inspection completed.

Local report SHA256:

B01188EF76E2E1E9B898C5B926F3866E36053C7B8A480244D2DC69F8885480E8

The detailed report is stored outside Git because it contains
third-party source excerpts and machine-specific information.

No third-party source code was copied into this repository.

## Deployment

No runtime integration was installed.
No OctoPrint restart was requested.
No printer commands were sent.
No database rows were exported.
No database writes were requested.

## Remaining acceptance

- Verify selected-spool API contract.
- Verify calibration data source.
- Consolidate material decision modules.
- Verify native temperature offset semantics.
- Identify enforceable pre-start interception.
- Test ordinary, restart and upload-and-print paths.
- Verify trusted Heat-Tower exception.
- Repeat local automated Cura sample acceptance.
- Run full regression and hardware acceptance.
