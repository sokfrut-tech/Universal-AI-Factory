# Rust FEX JSON parser conformance spike

This is a research-only parser experiment, not the FEX semantic validator and not a production dependency.

It demonstrates a required parser property: duplicate object keys must be rejected before values are collapsed into a map. The custom Serde visitor checks every object level after JSON escape decoding, so `"fex_version"` and `"\\u0066ex_version"` collide and fail.

Other checks:
- strict UTF-8 input and BOM rejection;
- trailing-token rejection;
- document byte ceiling;
- bounded JSON parser nesting;
- exact signed-64-bit integer preservation;
- floats remain parseable here and must be rejected by the later FEX semantic layer.

The implementation does not:
- validate FEX task schema or DAG dependencies;
- load trusted capability profiles;
- validate resource/effect/retry policy;
- canonicalize JSON or compute authoritative hashes;
- execute operations or interact with the ledger.

The workflow uses pinned direct crate versions. A Cargo.lock is not yet committed; generate and commit one before treating dependency resolution as reproducible or using this crate beyond research.
