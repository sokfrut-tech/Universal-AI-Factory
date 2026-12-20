# FEX v0.1 Semantic Validation Contract

This document supplements the JSON Schema. A document must pass both structural and semantic validation before the executor can resolve or invoke any capability.

## Trust boundary

The `capability_profile` string in a plan is only a selector. It does not define permissions. The host supplies a trusted, installed, versioned profile. The profile must be authenticated by the host's configuration mechanism and contain operation allowlists, per-operation schemas, permissions and resource ceilings. A plan cannot install, modify or broaden a profile.

## Deterministic validation order

Implementations return the first error in this order; this prevents Rust/Zig/Python implementations from disagreeing on the reported failure:
1. Document byte limit and encoding validity.
2. JSON parse and duplicate object-key rejection.
3. Structural schema validation and unknown-field rejection.
4. Global/task/input limits.
5. Unique task IDs and dependency reference existence.
6. Cycle detection.
7. Trusted profile lookup and operation allowlist checks.
8. Per-operation input schema and capability-specific authorization.
9. Resource ceilings.
10. Effect/idempotency/retry consistency.
11. Canonical encoding and content hash.
12. Only then may a scheduler consider the plan for execution.

No operation is resolved or invoked before all validation succeeds.

## Initial v0.1 hard limits

The values are initial conservative protocol limits for the corpus, not claims about optimal Factory limits:
- document <= 2 MiB UTF-8;
- <= 4096 tasks;
- task ID <= 128 UTF-8 bytes;
- operation name <= 128 UTF-8 bytes;
- input nesting depth <= 16;
- <= 128 properties per input object;
- <= 4096 elements per input array;
- each input string <= 64 KiB UTF-8;
- aggregate encoded input data <= 512 KiB;
- each task's CPU/memory/timeout must also fit the selected trusted profile.

The host may impose stricter limits. A plan may not raise them. Limit counting must be specified over UTF-8 encoded bytes, not language-specific character counts.

## Semantic invariants

### Graph
- Task IDs are unique.
- Every dependency exists.
- Self-dependencies and cycles are rejected.
- Topological ordering uses lexicographic task ID as a deterministic tie-breaker among currently ready nodes.
- Duplicate dependency IDs are rejected, not silently deduplicated.

### Capabilities
- An operation is a capability identifier, never a shell command or path.
- Operation must be present in the installed trusted profile.
- Per-operation input validation and authorization are mandatory.
- Artifact references are opaque identifiers passed to a capability resolver; FEX itself does not dereference URIs or grant filesystem/network access.
- The host grants capability-scoped handles; no ambient authority is inherited from arbitrary plan strings.

### Effects and retries
- `read_only`: idempotency key must be null; retry may be bounded by policy.
- `idempotent`: retry may be >1 only if the capability descriptor explicitly declares the operation idempotent and defines its deduplication semantics.
- `non_idempotent` or `unknown`: `max_attempts` must equal 1 in v0.1. A timeout or lost worker must transition to uncertain/reconciliation, not automatic retry.
- A caller-provided idempotency key alone does not make an operation idempotent.
- Capability descriptor is authoritative over a plan's claimed effect class. A plan cannot downgrade a non-idempotent capability to read_only.

### Resources
- CPU, memory and timeout are positive bounded integers.
- Values must fit both protocol hard limits and trusted profile ceilings.
- Resource meaning is fixed: `cpu_millis` is a requested CPU-time budget in milliseconds, not a CPU core count. The executor must separately reserve a host-specific concurrency slot.
- A timeout is not proof of process termination and does not authorize releasing a reservation.

### Canonical identity
- Duplicate JSON object keys are rejected at parse time.
- The canonical serialization algorithm must be selected and pinned before signing/hashing is normative. Do not rely on default serializer ordering or floating-point formatting.
- v0.1 JSON is interchange/debug form. A canonical CBOR profile is a candidate, not yet selected. The corpus marks noncanonical identity as a rejection until the algorithm is pinned.

## Cross-implementation error codes

The corpus defines stable first-error codes such as `E_DUPLICATE_TASK_ID`, `E_DEPENDENCY_NOT_FOUND`, `E_GRAPH_CYCLE`, `E_CAPABILITY_DENIED`, `E_RETRY_UNSAFE` and `E_RESOURCE_LIMIT`. Exact precedence is the numbered validation order above.

## Required differential tests

Rust and Zig validators must consume the exact same corpus and produce:
- same accept/reject decision;
- same first error code;
- same deterministic topological order for accepted graphs;
- same canonical bytes and digest once canonicalization is standardized.

Fuzz JSON parsing, duplicate keys, deeply nested inputs, integer boundaries, Unicode byte counts, large arrays, graph cycles and malformed encodings. A schema validator alone is not sufficient.

## Status

Research-only contract. The corpus contains materialized positive/negative fixture recipes and a dependency-free Python reference validator. CI runs the corpus against that validator. This validator is a test oracle only: it never resolves or executes capabilities, opens artifact references, starts processes, or writes to the Factory ledger. Rust/Zig differential implementations, fuzzing and runtime benchmark remain outstanding. No FEX document is executable.


## Trusted capability profile descriptor (test/reference shape)

A plan contains only a profile selector. The trusted host profile is supplied out-of-band and has:
- allowed_ops: explicit operation IDs;
- global max_cpu_millis, max_memory_bytes, max_timeout_ms;
- operations: per-operation descriptor with authoritative effect_class, required_inputs, input_types, additional_inputs, optional per-operation resource ceilings and a pinned implementation version.

The checked-in corpus profile is a reference fixture, not a production permission manifest. The host must authenticate and version its actual profile. The operation descriptor's effect class is authoritative; a plan cannot relabel a non-idempotent operation as read-only. Inputs are validated against that operation's descriptor before execution.

## Numeric and nesting rules

- In v0.1, JSON numeric values inside inputs are integers only. Decimal values must be encoded as strings and interpreted by a capability-specific parser with explicit range/precision rules.
- Input nesting depth counts the inputs root object as depth 1; children increase depth by one.
- Input aggregate byte size is the UTF-8 byte length of each task's inputs serialized as compact JSON with object keys sorted lexicographically, summed across tasks. This is a size limit only, not the canonical FEX document encoding.
- Task IDs, operation IDs, and input object keys/strings are measured in UTF-8 bytes.

## Corpus fixture directives

The corpus is test data. Its generate mutations are materialized by the test harness before the validator sees the document. Directives support nested-object, UTF-8 string, array, and cloned-task generation. The directive objects are not valid FEX input and must never reach an executor.

The 2 MiB document ceiling is intentional: it must be large enough for a near-limit 4096-task document with compact minimal task records. The test corpus generates 4097 minimal records so task-count rejection is reached before the document-size guard. Input aggregate-size fixtures use multiple individually permitted strings to exercise the aggregate limit rather than the per-string limit.

The trusted profile descriptor used by the reference corpus now includes an explicit profile_version and an implementation_version for each operation. These versions are host-owned metadata and are not supplied by the plan. The reference validator rejects malformed profile metadata rather than silently accepting missing ceilings or ambiguous operation descriptors.


## Reference-validator profile checks (2026-12-20)

The reference validator requires:
- a non-empty host-owned profile_version;
- exact equality between the operation allowlist and operation descriptor keys;
- a non-empty implementation_version for every operation;
- valid resource ceilings and closed descriptor fields;
- unique required-input names that are all declared in input_types;
- explicit additional_input_type whenever additional inputs are permitted;
- authoritative effect_class and capability-specific input types.

Malformed trusted profile data is rejected as E_PROFILE_INVALID (or a stable structural metadata error) rather than causing uncaught Python TypeError. The validator rejects lone UTF-16 surrogate code points as E_UTF8 before UTF-8 byte counting/canonical input serialization. These are conformance-oracle checks, not a production security boundary.


## Trusted retry policy

Every operation descriptor defines:
- `max_attempts` and `max_backoff_ms` ceilings; the plan may request less but never more.
- `idempotency_mode`: `none` or `keyed`. It must agree with the trusted effect class: only `idempotent` operations use `keyed`; read_only, non_idempotent and unknown use `none`.
- non_idempotent and unknown operations must set the descriptor's max_attempts to one.
The host descriptor, not the plan, defines whether keyed deduplication is supported. A plan's retry request is further bounded by these per-operation ceilings.


## Retry ceilings in trusted profiles

Each operation descriptor must carry:
- `max_attempts` (1–5);
- `max_backoff_ms` (0–3,600,000);
- `idempotency_mode` (`none` or `keyed`).

The descriptor's effect class and idempotency mode must agree. Only idempotent operations may use keyed idempotency; non-idempotent/unknown operations must cap attempts at one. Task-level retry requests may be stricter than, but never exceed, the trusted descriptor. Malformed enum types and missing ceilings are rejected as profile errors.


## Capability-specific input schema subset

The earlier primitive `input_types` map was too weak for nested objects/arrays: declaring an object type alone did not constrain its fields. FEX v0.1 trusted operation descriptors now use a deliberately small recursive schema subset:
- types: object, array, string, integer, boolean, null;
- object: properties, required, and `additionalProperties=false` only;
- array: items plus bounded minItems/maxItems;
- string: UTF-8 byte minLength/maxLength;
- integer: signed-64-bit minimum/maximum;
- no references, regex, format callbacks, remote schema fetch, unions, dynamic evaluation or custom keywords.

The reference validator validates both the trusted schema definition and each task input against it. Unsupported schema features fail closed as E_PROFILE_INVALID. This is intentionally not full JSON Schema; Rust/Zig implementations must reproduce this exact subset and error precedence. Nested schemas remain bounded by the FEX input depth limit.


## Structural JSON Schema alignment

The published JSON Schema now recursively constrains `inputs` to null, boolean, signed-64-bit integer, string, bounded array or bounded object values. Floating-point values are excluded structurally, and the semantic validator independently rejects them. The schema limits object properties, array items and string code points; the semantic validator additionally enforces UTF-8 byte lengths and nesting depth, because JSON Schema's string length counts Unicode code points rather than UTF-8 bytes.

The CI suite validates the schema itself (Draft 2020-12), confirms every accepted corpus fixture passes, and checks representative structural rejects: unknown fields, floating-point inputs, signed-64-bit overflow and task-count overflow. Structural schema validation and semantic capability-profile validation remain separate required gates.


## Trusted profile size bounds

The reference contract now bounds trusted profile metadata independently of FEX task input:
- at most 1024 operation descriptors per profile;
- at most 128 properties and 128 required names per object input schema;
- property names are valid UTF-8 scalar strings no longer than 128 bytes;
- operation names must match the same versioned operation identifier grammar as task op values and be at most 128 UTF-8 bytes.

This prevents a malformed or accidentally oversized host profile from causing unbounded schema traversal or inconsistent cross-language behavior. Host profiles remain trusted configuration, but trust does not remove the need for deterministic structural limits.


## Parser-level Unicode and nesting contract

The strict parser rejects:
- invalid UTF-8 bytes and UTF-8 BOM;
- unpaired UTF-16 surrogate escapes after JSON decoding (invalid Unicode scalar values);
- duplicate object keys after escape decoding;
- more than 64 nested object/array containers below the root; primitive leaf values do not add a container level;
- trailing tokens, non-finite numeric constants and non-object roots.

The parser-level depth ceiling is separate from the FEX input-value depth ceiling. Both are enforced before semantic execution. Rust and Python share `parser-cases.json`; this corpus is an acceptance/rejection parity layer, not a substitute for semantic FEX validation.
