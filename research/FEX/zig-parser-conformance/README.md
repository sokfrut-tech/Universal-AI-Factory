# Zig parser conformance spike

Pinned compiler: Zig 0.15.1, downloaded from the official ziglang.org archive and verified against the official SHA-256 from the Zig download index.

This research-only harness uses the standard library dynamic JSON Value parser with duplicate-field rejection, explicit total-document byte limit, BOM rejection and a bounded string-aware nesting preflight. It consumes the exact shared fixture file used by Rust and Python.

Run:

```sh
zig test research/FEX/zig-parser-conformance/main.zig
```

This is parser acceptance/rejection parity only. It is not a FEX semantic validator, canonicalizer, signature verifier or executor. No size/RSS/performance claim is made.

The CI result is authoritative only when the workflow creates a job and reports the compiler/test outcome; workflow startup failure is treated as infrastructure-pending. The workflow avoids third-party setup actions and verifies the compiler archive checksum before extraction.

The Zig compiler restricts `@embedFile` to the package root. CI therefore copies the authoritative Rust/Python fixture file into the Zig package directory immediately before compilation; the copy is generated in the runner and is not committed as a second source of truth.
