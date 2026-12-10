# CURA01-P2-D2-B2-B3 - Native reader proof

## Purpose

Prove offline that OctoPrint 2.0.3 applies the expected
native hotend offset while reading verified G-code.

The Linux snapshot uses memfd and mandatory file seals.
The snapshot cannot be written, extended or truncated
while the descriptor is retained.

The original uploaded G-code is never rewritten by the
snapshot helper.

## Native acceptance probe

The standalone probe uses the installed serial reader
and native temperature processing function.

Eight checks cover hotend correction, unchanged bed
temperature, unchanged heater shutdown, movement commands,
snapshot immutability, actual reader output after original
file replacement, incorrect digest and size rejection.

The probe uses a temporary HOME and settings directory.

## Limits

This is an offline acceptance probe, not a production
dispatch implementation.

The snapshot is Linux-only and kept in memory. A future
integration must establish and retain its lifetime, bind
the native selected job to it, and verify event handling.

The existing production factory and live printer remain
untouched. No physical print is authorized.

The preceding Heat-Tower regression is retained only
after its source hashes are verified.
