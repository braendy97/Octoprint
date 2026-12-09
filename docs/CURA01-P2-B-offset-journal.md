# CURA01-P2-B - Persistent offset ownership

## Purpose

Persist the existing offset lifecycle state without
changing the printer, SpoolManager or Heat-Tower workflow.

## Journal

- Versioned JSON.
- SHA256 corruption detection, not authentication.
- Job ID, G-code digest, spool ID and owned tool offset.
- Atomic replacement in the same directory.
- File fsync and Linux directory fsync.
- Readback verification.
- Invalid records require recovery.
- No automatic deletion of corrupt evidence.

## Runtime contract

A single runtime controller must serialize all journal
and printer operations.

Persist APPLY_PENDING before writing native offsets.
Persist subsequent verified lifecycle transitions.
Persist RESET_PENDING before resetting an owned offset.

Do not authorize printing when persistence fails.

Native offset dictionaries may omit zero-valued keys.
Only a successfully obtained mapping may be normalized.
Unavailable readback must never become a zero baseline.

A previous non-idle journal always requires recovery
after process restart, even if observed offsets are zero.

The journal never resets offsets itself.

## Remaining integration

- Serialized runtime controller.
- Verified native offset read/write adapter.
- Fresh spool and registry lookup.
- Native print-start interception.
- Trusted Heat-Tower release binding.
- User-facing review decisions.
- Linux durability and physical acceptance.

Windows tests do not prove Linux crash durability.
The journal checksum is not a security signature.
No deployment or physical print authorization is included.
