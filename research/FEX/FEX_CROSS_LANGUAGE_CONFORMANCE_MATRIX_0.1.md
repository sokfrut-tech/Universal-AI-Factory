# FEX Cross-Language Conformance Matrix — 0.1

Date: 2026-12-20
Status: parser-only parity evidence; not full semantic-validator parity.

## Implemented parser boundaries

| Boundary | Python reference | Rust parser spike | Zig parser spike |
|---|---|---|---|
| Total document bytes | 2 MiB precheck | 2 MiB precheck | 2 MiB preflight |
| Duplicate object keys | `object_pairs_hook`, decoded-key equality | custom Serde MapAccess visitor | `std.json.Value` with duplicate_field_behavior=error |
| Escaped duplicate aliases | shared fixture | shared fixture | shared fixture pending execution |
| Invalid UTF-8 | strict decode | serde_json parser | std.json parser pending execution |
| UTF-8 BOM | explicit reject | explicit reject | explicit preflight |
| Lone surrogate escapes | post-parse Unicode scalar walk | serde_json behavior fixture | std.json behavior fixture pending execution |
| Non-finite constants | parse_constant reject | parser rejects | parser fixture pending execution |
| Trailing tokens | json.loads rejects | deserializer.end() | parseFromSlice behavior fixture pending execution |
| Root must be object | explicit check | explicit check | parsed Value root check |
| Maximum nesting | 64 nested object/array containers below root | StrictVisitor depth 64 on containers | string/escape-aware preflight counts containers; 64 nested below root |
| Signed i64 boundaries | Python arbitrary precision + semantic bound | serde_json Number i64 exact | Zig Value integer i64; larger integer tokens number_string |

## Evidence status

- Python reference + JSON Schema CI passed on commit `39961a465d6c783cf610ca2d45b769680ece3183` (run 50618950776).
- Rust strict parser CI passed on the same commit (run 50618950783).
- UPKB validation passed on the same commit (run 50618950839).
- Earlier combined workflow attempts returned `startup_failure` with no job record. After switching to a direct checksum-verified official Zig archive and consolidating the job into the established workflow, the latest combined run started and passed both parser jobs.
- Zig 0.15.1 parser harness passed all 13 shared fixtures on commit `e35f8f949532eb8fa4808321f221ee8810b78129`; the official archive SHA-256 was verified before execution.
- The shared fixture corpus currently checks acceptance/rejection only. It does not normalize error codes or error precedence across languages.
- Rust and Zig currently implement strict JSON parsing only; neither implements full FEX semantic validation. Python remains the semantic reference oracle.

## Required next gates

1. Obtain a real Zig 0.15.1 runner result against the shared fixtures.
2. Add fixture cases for malformed escapes, deeply nested quoted brackets, integer overflow tokens and escaped object-key Unicode normalization boundaries.
3. Define parser error categories and precedence separately from FEX semantic error codes; compare categories only after exact mapping is specified.
4. Implement Rust semantic validation only after the Python oracle and corpus are stable; require exact accepted plans, deterministic topological order, error category and resource/effect policy parity.
5. Keep all implementations research-only until a same-workload binary/RSS and crash/failure comparison is measured.
