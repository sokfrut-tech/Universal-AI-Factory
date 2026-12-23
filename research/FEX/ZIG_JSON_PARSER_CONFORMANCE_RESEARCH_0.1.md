# Zig JSON Parser Conformance Research — 0.1

Date: 2026-12-20
Target inspected: Zig 0.15.1 standard library source tag `0.15.1`.
Status: source review only. No Zig compiler run or conformance test has been executed.

## Findings from pinned source

### Duplicate object keys

Zig 0.15.1 `std.json.ParseOptions` exposes `duplicate_field_behavior` with `use_first`, `error`, and `use_last`; default is `error`.

The dynamic `std.json.Value.jsonParse` path uses `ObjectMap.getOrPut(key)` and applies this option. With explicit `.{ .duplicate_field_behavior = .@"error" }`, duplicate keys are rejected before map overwrite, including nested objects. This directly addresses the earlier uncertainty about parsing dynamic JSON values.

Pinned source references:
- `lib/std/json/static.zig`: https://github.com/ziglang/zig/blob/0.15.1/lib/std/json/static.zig
- `lib/std/json/dynamic.zig`: https://github.com/ziglang/zig/blob/0.15.1/lib/std/json/dynamic.zig
- Official versioned documentation: https://ziglang.org/documentation/0.15.1/

### Integer representation

The dynamic Value union in this version distinguishes:
- `integer: i64`;
- `float: f64`;
- `number_string: []const u8` for integer values that do not fit i64 (and when number parsing is disabled).

This is useful for FEX: signed-64-bit boundary values can remain exact; larger integer tokens are not silently forced into i64. The semantic validator must reject `number_string` unless a specific schema-defined decimal-string type is being used. Floats remain rejected by FEX v0.1 semantics.

### Important gaps not solved by std.json alone

- `max_value_len` is a per-token bound, not the FEX total-document byte ceiling. Check input byte length before parsing.
- The parser's dynamic stack does not itself enforce the FEX 64-level nesting contract. Add a bounded lexical preflight or a bounded token traversal; a preflight must correctly ignore brackets inside quoted/escaped strings.
- Root-object requirement and trailing-token behavior need direct fixture tests.
- UTF-8 invalid sequences, lone surrogate escapes, BOM, and number edge cases must be tested with the pinned compiler; do not infer exact behavior from the API names.
- Allocator lifetime must be explicit. Use an arena for one bounded parse, release it on every exit path, and ensure the maximum document and token bounds are enforced before allocation growth.
- The standard library API is version-sensitive; pin Zig 0.15.1 for the spike and do not claim compatibility with master or future releases.

## Recommended next experiment

Build a tiny Zig 0.15.1 parser harness that:
1. checks total bytes before allocation;
2. rejects BOM;
3. enforces depth <=64 with a string/escape-aware preflight;
4. calls `std.json.parseFromSlice(std.json.Value, allocator, bytes, .{ .duplicate_field_behavior = .@"error", .max_value_len = MAX_DOCUMENT_BYTES })`;
5. checks root is object and that the entire input was consumed;
6. walks values to reject floats, invalid Unicode scalar strings and out-of-range numbers;
7. runs the same `parser-cases.json` fixtures as Rust and Python.

No Zig parser implementation, binary size, RSS, or runtime comparison is claimed here.


## Conformance harness status

A research-only Zig 0.15.1 harness has been added under `research/FEX/zig-parser-conformance/`. It consumes the shared Rust/Python fixture file, explicitly sets duplicate-field rejection, applies total-document and BOM checks, and adds a string/escape-aware nesting preflight. A GitHub Actions workflow pins Zig 0.15.1 using the setup action pinned to commit `d1434d08867e3ee9daa34448df10607b98908d29`.

The first workflow attempt ended with GitHub Actions `startup_failure` and created no job record. This is not a compiler pass or source failure; no Zig code was executed. Local environment also has no Zig compiler. Treat Zig conformance as pending until a runner actually starts and reports test results.


## Verified Zig 0.15.1 result

The Zig 0.15.1 harness now runs in the established Rust parser workflow. To avoid a third-party setup action, CI downloads the official archive directly from ziglang.org and verifies SHA-256 `c61c5da6edeea14ca51ecd5e4520c6f4189ef5250383db33d01848293bfafe05` before extraction.

The first compiler run found the Zig package-root restriction on `@embedFile`; CI now stages the authoritative shared fixture file into the Zig package directory before compilation. This generated copy is not committed as a second source of truth.

On commit `e35f8f949532eb8fa4808321f221ee8810b78129`, the Zig parser job passed all 23 shared parser fixtures, including exact depth-64 acceptance/depth-65 rejection, escaped duplicate keys, nested duplicates, lone surrogate and valid surrogate pair, Unicode-normalization-distinct keys, non-finite value, malformed UTF-8, BOM, trailing token, root type, signed-64-bit boundaries, >i64 parser acceptance and invalid escape/leading-zero rejection. This is parser-only acceptance/rejection parity, not FEX semantic validation or performance evidence.
