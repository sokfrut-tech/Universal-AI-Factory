# 2026-12-20 — Compact systems-language research for Universal AI Factory

User requirement: Python can be bulky and consume too much disk/RAM; investigate Rust and other innovative systems languages, and consider whether a purpose-built language/format could be better.

Research report: `research/UNHOBBLEX/COMPACT_SYSTEMS_LANGUAGE_EVALUATION_2026-12-20.md`.

Preliminary outcome:
- Rust is the strongest default candidate for a safety-critical native core, with `no_std`/core and size-focused codegen available, but a normal hosted process still needs OS integration and dependencies.
- Zig is the strongest challenger for small native utilities/platform adapters and cross-compilation; explicit control and C interoperability, but a smaller/evolving ecosystem and less compiler-enforced memory safety.
- Nim, C3, Hare, Odin, V and Go were also reviewed. Their strengths and maturity/GC/manual-memory caveats are documented in the report.
- No binary size or RSS figures are claimed; none were benchmarked.
- Recommendation: don't rewrite all Python. Keep Python optional for research/model ecosystem; isolate a native core behind a versioned C ABI or binary protocol, preserving SQLite schema and rollback.
- Innovative alternative: prototype FEX (Factory Execution eXchange), a small declarative task intermediate representation rather than a new general-purpose language. It encodes typed task graph, resource budget, idempotency/retry/cancel policy and evidence requirements; validated by a native compiler/runtime. Python may author plans but is not required on the target host.
- Next: same-workload Rust/Zig/Python baseline spike; compare stripped executable, dependency/install bundle, idle/peak RSS/PSS, cold start, p95, build cache, parity and failure behavior on Linux x86_64, ARM64/Android where feasible and Windows.
- Research only; no language selection, no production code rewrite, no changes to PR #60/#61/main.


## FEX v0.1 draft added

Created:
- `research/FEX/FEX_SPEC_0.1.md`
- `research/FEX/fex-0.1.schema.json`

FEX is a declarative, versioned task-graph IR, not a general-purpose language. It contains only typed capability names, dependencies, bounded resource requests, effect/idempotency class, bounded retries, cancellation policy and evidence requirements. Runtime capability allowlists supply actual implementations. No shell/eval/import/dynamic loading or arbitrary filesystem/network authority is implied by a plan. The durable ledger remains authoritative for attempts, fencing and evidence.

The JSON Schema is only the structural layer. A semantic validator is still required for DAG cycle detection, dependency existence, capability-profile allowlisting, effect/retry consistency, host-specific resource ceilings and canonical serialization. The schema/spec have not yet been executed against a validator or fuzzed. FEX is research-only and not adopted by Factory.


## FEX semantic contract and differential corpus

Added:
- `research/FEX/FEX_SEMANTIC_VALIDATION_0.1.md`
- `research/FEX/fex-0.1-validation-corpus.json`

The contract defines validation order, trusted capability-profile boundary, deterministic DAG rules, effect/retry consistency, host resource ceilings, UTF-8 byte limits and stable first-error codes. The corpus contains 18 cases: 1 valid and 17 rejection scenarios, with 18 explicit JSON Pointer/raw-input fixture mutations. Both JSON files were fetched and parsed successfully; case IDs are unique and all negative cases have mutation recipes. This validates corpus JSON integrity only; it does not mean a JSON Schema engine or semantic validator has run.

Important clarification: `capability_profile` in the plan is only a selector. The host must supply a trusted installed profile; the plan cannot define or expand permissions. `cpu_millis` is defined as CPU-time budget, not CPU core count. Artifact references are opaque identifiers resolved only by a capability handler.

## Benchmark protocol

Added `research/FEX/NATIVE_CORE_BENCHMARK_PROTOCOL_0.1.md`. It defines one identical Python/Rust/Zig workload, SQLite parity, deployment/runtime/build metrics, packaging profiles and decision gates. No benchmark was run and no footprint numbers are claimed.


## Validation corpus integrity checkpoint

- FEX structural JSON Schema and validation corpus were fetched from the branch and parsed with a JSON parser successfully.
- Corpus contains 18 unique cases: 1 accept case and 17 rejection cases; every negative case has an explicit mutation recipe (18 mutation operations total).
- This only checks JSON syntax and corpus completeness. It does NOT run a JSON Schema validator, FEX semantic validator, fuzzing or native implementation.
- Corrected the parser-level fixture to test duplicate JSON object keys (`E_DUPLICATE_JSON_KEY`). Canonical wire encoding remains an open decision; it is not falsely claimed to be implemented.
- Clarified that FEX envelope/task/control fields are closed, while task `inputs` are validated against the selected capability's trusted schema.

## Native-core benchmark protocol checkpoint

- Added `research/FEX/NATIVE_CORE_BENCHMARK_PROTOCOL_0.1.md`.
- Same workload is specified for Python standard-library baseline, Rust and Zig: FEX parse/validate, deterministic DAG, SQLite transaction, resource reservation/fencing and canonical output.
- Compares actual install bundle, shared dependencies, idle/peak RSS/PSS, cold start, p50/p95, CPU, build time/cache, dependency graph and correctness parity.
- System-linked and bundled SQLite profiles are separate; Python current and minimal deployments are separate.
- No implementation or measurements exist yet. No language has been selected.


## CI schema failure and correction

The UPKB validation workflow exposed an enum mismatch in the new index records: `verification_status=RESEARCH_ONLY` is not an allowed value. The canonical enum is `VERIFIED | REPORTED | PLANNED | UNKNOWN`. Corrected both new index records to `REPORTED` because this is documentation-based research without runtime benchmark/implementation verification. The failure was in metadata vocabulary, not the research files or application code. A fresh workflow run is required to confirm the correction.


## FEX canonical encoding research checkpoint

Compared official standards:
- RFC 8785 JCS: canonical JSON for hashes/signatures; invalid Unicode such as lone surrogates must fail. Its ECMAScript number model requires safe-integer-compatible numeric semantics; current FEX input permits signed 64-bit integers, so the input-number range must be narrowed or large values represented as capability-defined decimal strings before JCS can be normative.
- RFC 8949 deterministic CBOR: provides compact deterministic binary encoding, but FEX must pin one exact profile, tags/data model and JSON-to-CBOR mapping.
- Protobuf official docs explicitly state deterministic serialization is not canonical and can vary across schemas, builds and versions; not suitable as FEX canonical identity.

Provisional research recommendation: keep JSON for human authoring; prefer RFC 8785 JCS as the first canonical-hash candidate after numeric constraints and independent cross-language vectors; keep deterministic CBOR as optional compact wire candidate. No canonical format selected or normative yet.

Sources:
- https://www.rfc-editor.org/rfc/rfc8785.html
- https://www.rfc-editor.org/rfc/rfc8949.html
- https://protobuf.dev/programming-guides/serialization-not-canonical/

## FEX validator hardening and CI

- Added dependency-free Python reference validator; it is an oracle only and never executes capabilities or writes to Factory ledger.
- Added checks for host-owned profile_version and per-operation implementation_version, exact allowlist/descriptor parity, resource ceilings, declared input schemas and malformed profile field types.
- Added Unicode scalar validation so lone surrogates produce E_UTF8 rather than uncaught UnicodeEncodeError.
- Test suite now covers corpus, deterministic generated DAG, profile metadata, malformed profile types and invalid Unicode.
- One CI run exposed a test expectation mismatch for a missing implementation_version (actual stable code E_SCHEMA_INVALID vs test expecting E_SCHEMA_TYPE_OR_RANGE). Corrected the test expectation. This was an assertion mismatch, not a validator failure. Fresh CI pending.
- FEX research workflow was changed to run on pull_request only to avoid duplicate runs from both push and pull_request events while PR #62 is open.
- Canonical encoding note added; no JCS/CBOR implementation yet.


## FEX policy consistency gap closed

Added explicit rules and tests:
- `terminate_after_grace` requires positive grace_ms; cooperative/manual_only require zero grace_ms in v0.1.
- Idempotency keys are forbidden on read_only, non_idempotent and unknown effects. A caller key cannot reclassify an operation.
- Added three corpus cases: non-idempotent with key, terminate-after-grace with zero grace, cooperative with positive grace.
- Corpus total is now 27 cases: 2 accept, 25 reject. Reference validator and focused tests updated. CI pending.


## Composed runtime architecture checkpoint

Added `research/FEX/FACTORY_COMPOSED_RUNTIME_ARCHITECTURE_0.1.md`.

Synthesis:
- FEX: declarative intent only; no execution authority.
- One trusted native host: ledger, fencing, durable reservations, DRR/admission, supervisor, evidence verification and capability authority.
- Rust is the first native candidate; Zig is a measured alternative, not a second required runtime.
- WAMR is optional for isolated pure compute extensions with narrow imports and explicit memory/stack/fuel budgets; never owns ledger, reservations or verifier.
- Python remains research/ML/model adapter environment and optional external helper, not mandatory in every deployment.
- No production migration or runtime adoption. Sequence is FEX conformance -> Python/Rust parity -> footprint benchmark -> shadow -> optional Wasm spike only if needed.


## Cancellation-policy fixture correction

The new semantic rule intentionally makes grace_ms meaningful only for terminate_after_grace. CI exposed that both previously accepted corpus fixtures used cooperative mode with grace_ms=100, so they were no longer valid under the tightened rule. Corrected the accepted fixtures to cooperative + grace_ms=0. Negative fixtures continue to test both inconsistent combinations. This is a corpus-fixture mismatch, not a runtime or validator defect. Fresh CI pending.


## Recursive capability schemas and structural JSON Schema gate

The primitive per-field input type map was replaced by a deliberately closed recursive capability schema subset:
- object with explicit properties/required and additionalProperties=false;
- array with bounded item count and recursive item schema;
- string with UTF-8 byte bounds;
- signed-64-bit integer with min/max;
- boolean and null;
- no regex, format callbacks, references, unions, dynamic evaluation or custom keywords.

Reference validator validates schema metadata and every input value recursively. Added nested object and array tests, malformed schema type rejection and bounds checks.

The public FEX JSON Schema now recursively constrains input values to null/boolean/int64/string/array/object and rejects floating-point values structurally. CI installs a pinned jsonschema test-only dependency, validates Draft 2020-12 schema correctness, checks accepted fixtures and representative structural rejects. This dependency is CI-only and not part of any runtime bundle.

The schema's string maxLength is Unicode code points, while the semantic validator measures UTF-8 bytes; semantic validation is stricter for multibyte strings and nesting depth. Both gates are required.


## Exact signed-64-bit JSON Schema correction

CI run 50617741662 failed one structural-schema boundary test. Root cause: the schema maximum had been serialized as `9223372036854776000` rather than exact signed-64-bit maximum `9223372036854775807`, a 193-unit overrun caused by lossy numeric handling during schema authoring. Corrected the literal as exact decimal JSON integer and added explicit lower/upper boundary acceptance tests. This was a real schema-boundary defect, not merely a test expectation mismatch.

The same CI run showed:
- recursive capability-schema/reference tests passed;
- corpus semantic cases passed;
- only the signed-64-bit structural upper-bound test failed;
- UPKB validation on the same head passed.

Additional profile policy tests now cover retry backoff ceilings, idempotent/keyed consistency and non-idempotent one-attempt descriptor requirements. Fresh CI pending.


## Signed-64-bit minimum follow-up

The first correction fixed the positive maximum but mechanically changed the negative minimum to `-9223372036854775807`; the signed-64-bit minimum is one lower: `-9223372036854775808`. CI run 50617856344 caught this in the lower-bound acceptance test. Corrected the exact minimum and added a negative overflow rejection assertion. The previous run passed all 29 other tests; only the minimum-boundary test failed. Fresh CI pending.


## Trusted profile bounds and parser differential checkpoint

Added hard bounds for trusted profile metadata: max 1024 operations, max 128 properties/required fields per object schema, property names <=128 UTF-8 bytes, and operation names must satisfy the versioned operation grammar. Added tests for oversized profile schemas and operation sets.

Added a duplicate-key alias test where `"fex_version"` and `"\\u0066ex_version"` decode to the same key. The Python object-pairs hook must reject this before schema validation.

Cross-language parser research:
- Rust `serde_json` is widely used and supports typed/untyped JSON, but ordinary map deserialization can use last-value-wins behavior for duplicate keys. The Rust implementation must use a custom map visitor that rejects duplicate keys, or a parser that exposes raw pairs; do not deserialize to `serde_json::Value` and assume duplicate preservation.
- A `serde_with` helper explicitly offers duplicate-key rejection for map deserialization; it is an optional dependency and should be weighed against a tiny custom visitor.
- Zig standard library API is evolving between releases. Current official reference documents general language and standard library but the search did not establish a stable duplicate-key guarantee for the selected JSON parser. Treat Zig duplicate handling as unresolved until pinned compiler version and direct tests prove it.
- Both Rust and Zig must pass the same corpus including escaped duplicate aliases, malformed UTF-8, lone surrogate escapes, non-finite numbers, trailing tokens and deep nesting.

Sources:
- https://docs.rs/serde_json/latest/serde_json/
- https://docs.rs/serde_with/latest/serde_with/rust/maps_duplicate_key_is_error/index.html
- https://ziglang.org/documentation/0.15.1/


## Rust parser implementation spike

Created `research/FEX/rust-parser-conformance/` as an isolated research crate:
- exact direct versions: serde 1.0.228, serde_json 1.0.157;
- custom recursive Serde Visitor checks duplicate object keys before insertion into serde_json::Map;
- escaped duplicate keys are detected after JSON escape decoding;
- checks invalid UTF-8, BOM, trailing tokens, document size, parser depth and exact i64 boundaries;
- deliberately leaves floats parsed so the later semantic layer can reject them;
- no FEX semantic validation, capability resolution, execution or ledger access.

Added a separate Rust CI job with formatting and cargo tests. The crate has no Cargo.lock yet, so dependency graph reproducibility is not claimed; commit a generated lockfile before any non-research adoption. No local Rust compiler was available in the working environment, so compilation is pending CI.


## FEX profile limit corpus alignment

CI run 50618242844 ran 33 tests; 32 passed. The sole failure was a consistency assertion: the reference validator introduced `max_profile_operations=1024`, but the corpus limits object had not yet been updated. Added the same limit to the corpus. No validator behavior failed. Rust parser workflow startup is still not verified; it produced a startup_failure with no job records, so the parser has not yet been compiled by CI.


## Rust parser CI verification

At commit `154f82a8f9263989e3de3d34113985f155495ae5`:
- FEX Python reference + JSON Schema workflow passed.
- UPKB validation passed.
- Rust parser workflow passed formatting and all 11 parser tests (0 failures).
- Tests covered exact signed-64-bit boundaries, duplicate keys including escaped aliases and nested duplicate keys, invalid UTF-8, BOM, trailing tokens, non-object root, size limit and nesting limit.
- This verifies the parser spike compiles and runs on GitHub's Ubuntu runner. It does not prove Windows/Android portability, full FEX semantic parity, fuzz resistance or release footprint.
- A Rustfmt-only failure on an earlier run was corrected; the next run passed.
- The Rust workflow now emits the generated Cargo.lock for review so it can be committed and CI can switch to `--locked`. Until then, transitive dependency resolution is not pinned in the repository.


## Shared Rust/Python parser corpus and reproducible dependency lock

Added a common raw-parser fixture set at `research/FEX/rust-parser-conformance/parser-cases.json` and wired both Rust and Python test suites to it. Cases cover valid Unicode, signed-64-bit integer boundaries, simple and escaped duplicate keys, nested duplicates, trailing tokens, wrong root type, lone surrogate escapes, non-finite constants, BOM, malformed UTF-8 and excessive nesting.

Pinned the Rust parser's full transitive dependency graph in Cargo.lock and changed CI to `cargo test --locked`. The previous Rust CI run had passed the 11 original unit tests; the new shared fixture test is pending CI.

The common fixtures exposed a real parser parity gap: Python's JSON decoder accepted an unpaired surrogate escape and did not impose the Rust parser's 64-level JSON nesting ceiling. Added recursive scalar-string validation and explicit parser nesting enforcement to the Python reference parser, plus focused tests. Updated corpus limits and semantic-validation documentation. No production code is affected.


## Shared parser fixture CI correction

CI exposed two test-harness issues, not implementation regressions:
- Rust formatting check failed because the new shared-fixture assert needed rustfmt line wrapping; applied exact rustfmt formatting.
- Python depth test used a deeply nested array as the document root. The FEX parser correctly rejects a non-object root before the tree-depth check, so the test observed E_SCHEMA_INVALID rather than E_JSON_DEPTH. Changed the test to use a valid object root containing a deeply nested array, which isolates the intended depth guard.
All earlier semantic tests and the shared parser acceptance/rejection fixture test passed in the Python run except this single test-order issue. Fresh CI pending.


## FEX shared parser parity — verified checkpoint

Commit `39961a465d6c783cf610ca2d45b769680ece3183` passed all three gates:
- Rust strict parser conformance: run 50618950783 — success.
- Python FEX reference + JSON Schema validation: run 50618950776 — success.
- UPKB validation: run 50618950839 — success.

The shared raw parser fixture corpus is now exercised by both Rust and Python. Rust Cargo.lock is committed and CI uses `cargo test --locked`. The final depth fixture uses an object root so it tests nesting rather than failing earlier on root type. The preceding failure at `44686aa` was explained by rustfmt formatting and a Python test that used a non-object root; both harness issues were corrected. The new head passed.

## FEX v0.2 design-only gap closure

Added `research/FEX/FEX_V02_PROFILE_TRUST_TYPED_DATAFLOW_RESUME_DESIGN.md`. It specifies candidate signed immutable capability profile envelopes, domain-separated JCS/SHA-256 and Ed25519 verification, host-installed trust roots, profile anti-rollback and revocation freshness, typed task-output bindings, verifier-aware materialization and partial-DAG resume identity. It explicitly does not change FEX 0.1, add a v0.2 schema, crypto implementation or executor.

Important qualification: a local anti-rollback watermark cannot defend against restoration of a whole-device snapshot unless it is anchored outside that rollback domain (e.g. hardware-backed monotonic state where available or a fresh server-signed checkpoint). The design now states this limitation explicitly.

## Zig 0.15.1 JSON parser source review

Added `research/FEX/ZIG_JSON_PARSER_CONFORMANCE_RESEARCH_0.1.md`. Exact 0.15.1 standard-library source confirms:
- `ParseOptions.duplicate_field_behavior` defaults to error and offers explicit error/first/last behavior;
- dynamic `std.json.Value.jsonParse` uses `ObjectMap.getOrPut` and applies this duplicate policy;
- dynamic Value represents signed-64-bit integers as i64 and out-of-range integer tokens as `number_string`, rather than silently forcing them into i64;
- total document bytes and FEX nesting still require explicit host checks; max_value_len is not a total-document limit.
This is source review only. No Zig compiler run or fixture conformance test has been executed. Next: pin Zig 0.15.1 and build a minimal parser harness against the same shared fixtures.


## Zig parser conformance harness checkpoint

Added `research/FEX/zig-parser-conformance/main.zig`, README and pinned version metadata for Zig 0.15.1, plus `.github/workflows/fex-zig-parser.yml`. The harness reads the same raw fixture file as Rust/Python, enables explicit duplicate-field rejection, enforces total bytes/BOM and uses a string/escape-aware depth preflight. Setup action is pinned to commit `d1434d08867e3ee9daa34448df10607b98908d29`.

First Actions run 50619097504 ended `startup_failure` with no job record. This is not evidence that Zig compiled or failed. Local container has no Zig compiler. Zig implementation status remains UNVERIFIED pending a runner that actually starts. No size/RSS/performance claim.


## Cross-language conformance matrix and latest CI status

Added `research/FEX/FEX_CROSS_LANGUAGE_CONFORMANCE_MATRIX_0.1.md`. It distinguishes parser-only acceptance/rejection parity from semantic-validator parity and lists what is implemented vs pending for Python, Rust and Zig.

Latest commit `f78a2c8ef6ffdff94ec7504eb2b5bfed18d60e50`:
- FEX Python reference/JSON Schema run 50619241437 — success.
- UPKB validation run 50619241472 — success.
- Combined Rust parser workflow run 50619242583 — startup_failure, zero jobs. This is not a test result. Earlier standalone Rust parser run 50619192180 passed on parent commit `cd4aeddeb027d81f967b8daa622d20f0097de47e`; earlier fully verified three-gate checkpoint `39961a4` also passed Rust, Python and UPKB.
- Zig compiler tests remain unverified. The Zig job was moved into the established Rust parser workflow to avoid maintaining a separate workflow; the latest combined workflow startup failed before any job record was created.

Conformance limitation: current shared fixtures compare only accept/reject. They do not yet guarantee identical error codes/precedence. Rust/Zig are parser spikes, not semantic validators. Python remains semantic reference.


## Three-language parser checkpoint — all parser gates green

Latest branch head at this checkpoint: `e35f8f949532eb8fa4808321f221ee8810b78129`.

- FEX Python reference + JSON Schema: run 50619503836 — success.
- Combined Rust + Zig parser conformance: run 50619503840 — success.
  - Rust parser job passed.
  - Zig 0.15.1 parser job passed all 13 shared fixtures.
- UPKB validation: run 50619503911 — success.

Zig CI now downloads the official Zig 0.15.1 archive directly from ziglang.org and verifies SHA-256 `c61c5da6edeea14ca51ecd5e4520c6f4189ef5250383db33d01848293bfafe05`. This avoids a third-party setup action. The Zig package-root restriction on `@embedFile` was fixed by staging the single authoritative shared fixture file into the package directory during CI; no second committed fixture copy exists.

This proves parser acceptance/rejection parity for the current 13 raw fixtures only. It does not prove normalized parser error codes, full semantic validator parity, FEX executor correctness or performance.

## Main branch observation

During this work, `main` advanced from `cab57830feacb90ecf2b1cfc48cb7489bab172b1` to `301eb46c6b4f6e6c542847eff4283723727cddcb` with one docs-only commit adding `research/FEX/rust-parser-conformance/README.md`. PR #62 remained Draft/Open and its reported base snapshot was still `cab5783` at the last API check. No rebase or main-branch change was made from this workflow.


## Expanded 23-case parser matrix — depth-boundary mismatch resolved

The shared fixture set was expanded from 13 to 23 cases. New coverage includes:
- exact depth-64 nested-container acceptance and depth-65 rejection;
- brackets inside strings and escaped quote handling;
- valid surrogate pair and distinct Unicode normalization forms as distinct keys;
- integer above i64 and finite float at parser-only level;
- negative zero, invalid string escape and leading-zero number.

The first expanded CI run exposed a real off-by-one contract mismatch: Python and Rust counted the primitive leaf as an extra nesting level, while Zig's preflight counted only object/array containers. The contract is now explicitly container depth: root container is level zero, up to 64 nested object/array containers below it are accepted, and primitive leaves do not consume a container level. Rust now checks depth in sequence/map visitors; Python checks depth only for containers; Zig preflight already counted containers. The exact boundary pair now passes.

Verified commit `675e78d90367130e3e7d31fdb05bf9f760b8cae2`:
- FEX Python reference + JSON Schema run 50619830446 — success.
- Combined Rust + Zig parser run 50619830454 — success (both jobs passed).
- UPKB validation run 50619830441 — success.

Subsequent documentation-only head `0cc6779946ff09982d19a769a80eefa6d4e942d3` has fresh FEX, Rust/Zig and UPKB runs in progress. Do not claim those newer runs complete until checked.


## Rust semantic validator spike and AIFL interoperability audit

Added research-only `research/FEX/rust-parser-conformance/src/semantic.rs`. It reuses the strict Rust parser and ports the Python FEX 0.1 semantic path: task shape, bounded inputs, DAG validation and deterministic order, trusted capability profiles, recursive capability input schemas, resource ceilings, effects/idempotency/retry/cancellation. Its test materializes the same 27-case semantic corpus used by Python. The workflow now stages that corpus into the Rust crate root and runs `cargo test --locked`.

Status: semantic Rust tests have not yet produced a final CI result. Run 50620163538 is pending without jobs; run 50620129807 remains in progress with Rust/Zig jobs but no logs available yet. Do not claim Rust semantic parity until a completed run passes.

A parallel AIFL research stream was inspected. Added independent `research/AIFL/AIFL_FEX_INTEROP_GAP_AUDIT_0.1.md` without editing the AIFL grammar/core semantics files. Main findings:
- grammar does not yet express all proposed core semantics (bounded map/fold/filter, Result propagation);
- signed I32/I64 values exist in semantics but negative literals are absent in EBNF;
- AIFL cancel mode omits FEX `manual_only`;
- `pure-calls-effectful` corpus case calls undeclared `network_read`, so name resolution would preempt the intended effect diagnostic;
- AIFL task output references cannot lower losslessly to FEX 0.1 because FEX 0.1 has no typed input bindings/output schemas; use explicit lowering rejection or FEX 0.2;
- AIFL budgets include input/output bytes and fuel, which FEX 0.1 cannot express as per-task resources;
- AIFL retry syntax lacks the idempotency key required by FEX 0.1 for retryable idempotent operations;
- string escape grammar must reject lone surrogates and preserve Unicode scalar rules.
No AIFL parser/compiler/runtime is claimed. The audit recommends a deliberately small first compiler slice and independent FEX validation after lowering.


## Parallel AIFL roadmap and corpus integrity checkpoint

AIFL parallel stream added `research/AIFL/AIFL_IMPLEMENTATION_ROADMAP_0.1.md`. Its sequence (lexer → parser/AST → name/type → effect → graph → FEX lowering → independent FEX validation) aligns with the interop audit and preserves the FEX validator as the authority boundary. The roadmap explicitly requires differential acceptance/error/span/AST/output parity and equivalent workload benchmarks before language selection.

A direct JSON integrity check of `aifl-0.1-conformance-corpus.json` found 20 unique case IDs, 2 proposed accept cases, 18 proposed reject cases, and 2 harness generators. This confirms JSON integrity only; none of the AIFL cases has been executed by a parser or compiler.


## Rust semantic CI attempt — unresolved infrastructure failure

Run 50620163538 for head `179351b99b09a15b4a6dc651b418b5292926afbe` completed with failure after three attempts. Both `rust-parser` and `zig-parser` jobs report failure with `steps=null`; GitHub job-log retrieval returns BlobNotFound. This provides no compiler/test output and cannot be attributed to the Rust semantic source. The Python FEX reference and UPKB workflows on the same head passed.

A code review then aligned Rust topological dependency-error precedence with Python by iterating tasks in source order while retaining a sorted ready queue for deterministic output (commit `9d36cc263cb9f713b1322049a62c2b708841406e`). This change has not yet been executed by CI. Rust semantic parity remains UNVERIFIED. Do not mark the Rust semantic module green or merge based on parser-only results.


## AIFL lexer prototype recheck — local 14/14

Source review and local execution found/fixed:
- match-arm `=>` is now emitted as a single token (the EBNF requires it);
- lone-surrogate Python `str` inputs now report the offending UTF-8 byte offset and line/scalar column rather than always span (0,0);
- `max_source_bytes` and `max_tokens` reject bool and non-integer values explicitly;
- the CRLF/Unicode test now quotes `é` as a string literal, consistent with the ASCII-only identifier rule.

An independent local execution of the fetched lexer/test source in this session passed all 14 tests. This is local prototype evidence, not GitHub CI. AIFL Actions runs 50621057322, 50621121191, 50621186564 and 50621223693 failed with no recorded steps and no retrievable logs; no source-level CI result is available.

Remaining AIFL interface gaps are lexical-to-AST diagnostic code mapping and the mismatch between EBNF block production and AST's exactly-one-final-expression rule, plus earlier negative literal/manual_only/idempotency/output-binding/resource/effect-fixture issues.


## AIFL compiler-slice and corpus audits integrated

The parallel AIFL stream added:
- `research/AIFL/AIFL_COMPILER_SLICE_PROFILE_0.1.md`: D1–D10 decisions for a small first compiler slice (single-result function blocks, signed integer literals, manual_only, closed builtin registry, reject FEX 0.1 task-output bindings, preserve/reject unrepresentable budgets, defer map/fold/filter, closed variants, contextual braces, stable diagnostic registry).
- `research/AIFL/AIFL_GRAMMAR_GAP_AUDIT_0.1.md`: static grammar/AST gaps including block shape, signed values, record ambiguity, task bindings, variants, bounds, and illustrative syntax drift.
- `research/AIFL/AIFL_CONFORMANCE_CORPUS_GAP_AUDIT_0.1.md`: static review of 20 proposed cases; identifies unreachable effect diagnostic without a builtin registry, wrong phase/code for non-ASCII identifiers, ambiguous accepted resource budgets, Option exhaustiveness assumptions, missing FEX 0.1 output-binding rejection, signed/cancellation/brace gaps and missing span/AST oracles.

These documents converge with the independent AIFL↔FEX audit. They remain proposed decisions; no grammar freeze or parser implementation is claimed.

The AIFL lexer now has 14 tests and passed 14/14 in an independent local execution of the fetched source/test content after fixes. AIFL GitHub Actions runs still fail with no steps/logs; do not treat these as source-level test failures or CI passes.

The FEX Rust semantic validator remains unverified. Its workflow was consolidated into one runner job (Rust parser + semantic corpus + Zig parser) to reduce parallel runner demand, but no new run for the consolidated workflow had appeared at the last check. Python FEX reference and UPKB were green on earlier head; semantic Rust code has no pass claim.
