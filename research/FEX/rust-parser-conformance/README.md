# Rust FEX parser and semantic validation research spike

This is research-only code. It is not a production dependency and does not execute capabilities, own the Factory ledger, or authorize operations.

## Strict parser

The custom Serde visitor rejects duplicate object keys before conversion to a map, including keys that collide after JSON escape decoding. It also checks UTF-8, BOM, trailing tokens, document bytes and bounded JSON container nesting.

## Semantic validator

`src/semantic.rs` adds a Rust semantic validator using the strict parser and no additional dependencies. It covers:
- closed FEX task/document shapes and bounded scalar/input values;
- deterministic topological order and dependency errors;
- trusted capability profile shape and operation allowlists;
- recursive capability-specific input schemas;
- CPU/memory/time ceilings;
- effect class, idempotency key and retry consistency;
- cancellation grace consistency.

The Rust test materializes the same 27-case semantic corpus used by the Python reference validator. CI stages the corpus into the Rust package root before compiling, avoiding a second committed copy.

Run:

```sh
cargo test --locked --manifest-path research/FEX/rust-parser-conformance/Cargo.toml
```

This does not implement signed profile envelopes, typed output bindings, process supervision, a ledger, or an executor. Full error-detail parity and production fault testing remain separate gates.

The semantic corpus test uses source-order validation for dependency error precedence, matching the Python reference. Its CI result is pending; a workflow failure without job steps/logs is not counted as a test outcome.
