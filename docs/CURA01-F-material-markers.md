# CURA01-F - Cura material metadata

Target slicer: UltiMaker Cura.
Existing Orca support remains inactive and optional.

The marker template is intended for the beginning of the
machine start G-code, without replacing existing commands.

Do not insert the template more than once.

Cura must expand every placeholder during slicing.
The presence of a setting definition alone does not prove
that its placeholder is supported in machine start G-code.

Acceptance requires actual Cura-generated PLA and PETG files.

Verify:

- Material identity is explicit.
- Filament diameter is numeric.
- Normal nozzle and bed reference temperatures are numeric.
- Initial-layer reference temperatures are numeric.
- No unresolved placeholders remain.
- Existing machine start commands remain unchanged.
- No print is started during acceptance.
- Heat-Tower jobs retain their existing separate workflow.

Legacy files without explicit material information require
review and must not be identified by temperatures alone.

No automatic print authorization is implemented here.
