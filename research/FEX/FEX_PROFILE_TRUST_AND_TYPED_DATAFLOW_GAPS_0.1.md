# FEX Trust Profiles and Typed Dataflow — Gap Analysis 0.1

Date: 2026-12-20
Status: design proposal only. No FEX 0.1 wire-format change is made by this note.

## 1. Gap: a profile selector is not an authenticated profile

FEX plan field `capability_profile` is only a selector. The validator currently accepts a host-supplied trusted profile object and checks its fields, but does not authenticate where that object came from, prove publisher identity, prevent rollback to an older vulnerable profile, or consult revocation state.

This is acceptable for a local reference oracle and test fixture. It is not a production profile trust system.

### Required production profile envelope

A profile registry should store an immutable envelope with at least:
- `profile_id`;
- monotonically increasing `profile_version` (integer, not an arbitrary display string);
- `profile_schema_version`;
- `publisher_key_id`;
- `issued_at`, `not_before`, `expires_at`;
- `minimum_host_abi` and `maximum_host_abi` or an explicit compatible host ABI set;
- `operations` including input/output schema, effect/idempotency/retry ceilings and resource ceilings;
- `profile_digest` over the canonical semantic payload;
- signature over a domain-separated envelope;
- optional `revocation_epoch` / registry sequence.

The profile's signer identity and trust roots must be installed out of band by the host/operator. A plan must never supply a public key or trust root that authorizes its own profile.

### Verification order

1. Parse bounded profile bytes; reject duplicate JSON keys, invalid UTF-8, unknown critical fields and non-finite numbers.
2. Validate envelope schema and integer/version ranges.
3. Canonicalize the semantic payload under a pinned canonicalization profile/version.
4. Verify digest and signature with an allowlisted publisher key.
5. Check host ABI compatibility.
6. Check validity window with trusted host time policy.
7. Check monotonic profile version / registry sequence to prevent rollback.
8. Check revocation list/epoch and key revocation.
9. Only then make the profile available to FEX validation and capability resolution.

No network lookup is required during task execution. Registry sync can happen out of band; execution uses a locally verified immutable profile snapshot and records its digest/version in the attempt ledger.

### Rollback, revocation and offline operation

- Profile version monotonicity must be scoped by profile_id and publisher identity.
- Emergency revocation must be possible even when the profile has not expired.
- Offline hosts must fail closed if the profile's required revocation freshness policy is exceeded; the exact grace policy is an operator decision.
- Expired/revoked profile must not start new attempts. Existing attempts require explicit drain/reconcile policy; do not silently change their capability contract mid-run.
- Key rotation requires overlapping trust or a separately signed trust-root update. Do not accept a key merely because it appears in the profile.
- Profile replacement is immutable: new version/digest, never in-place mutation under the same identity.

## 2. Gap: dependency edges do not define output dataflow

FEX v0.1 has `depends_on`, but no universal typed binding between a predecessor's declared output and a consumer input. Current reference profile examples use a string such as `hash_task: "hash"`; this is only an operation-specific convention. A dependency edge says "must complete first", but does not say which output is consumed, what its type is, or how the value is bound.

Before a real executor is implemented, dataflow must become explicit and statically checkable.

### Proposed v0.2 typed output binding

Candidate task shape:
- `outputs` are not declared by the plan; output names and schemas are declared by the trusted operation descriptor.
- `input_bindings` maps an input field to a source task and source output name.
- Literal `inputs` and `input_bindings` are disjoint: a field cannot be supplied by both.
- A bound input field is declared in the consumer's trusted input schema as a task-output reference of a specific type.
- The source operation descriptor declares the named output and its type/schema.
- The source task must be an ancestor of the consumer in the DAG (direct dependency is simpler but more restrictive).
- The host validates output/input type compatibility before scheduling.
- No binding may reference a filesystem path, URL, shell expression, import, or arbitrary resolver. Artifact references remain opaque capability-owned values.
- A failed/missing predecessor output makes the dependent task blocked; it must not silently fall back to a literal or re-resolve by task name.

Example (illustrative, not normative):
```json
{
  "id": "verify",
  "op": "evidence.validate.v1",
  "depends_on": ["hash"],
  "inputs": {},
  "input_bindings": {
    "hash_value": {"task_id": "hash", "output": "sha256"}
  }
}
```

The trusted descriptor for `artifact.hash.v1` declares output `sha256: string`; the verifier descriptor declares input `hash_value: string` with binding permitted.

### Required validation invariants

- every source task exists and is a strict ancestor;
- every source output exists in that task's trusted operation descriptor;
- every bound consumer field exists and explicitly permits binding;
- source and target types are compatible;
- no field is supplied twice;
- required input is satisfied by exactly one of literal or binding;
- no unused/unknown bindings;
- deterministic topological ordering remains unchanged;
- values are materialized by the host from ledgered predecessor outputs, never by interpolating user text;
- output bytes and hashes are persisted with attempt identity and verifier evidence.

## 3. Partial DAG resume and attempt identity

A plan hash alone is insufficient to resume safely when profile or operation implementations change.

Candidate resume key:
- plan canonical digest;
- profile digest and profile version;
- host ABI;
- operation implementation versions for every node;
- input literal digest and predecessor output digests;
- attempt/ledger state.

Resume rules:
- completed nodes may be reused only when all above identity fields match and their output evidence remains valid;
- changed profile, operation implementation, literal input or predecessor output invalidates the affected node and all descendants;
- non-idempotent/unknown operations with uncertain completion enter `reconcile_required`; never auto-replay based on plan equality;
- a resumed task obtains a fresh attempt ID and fencing token, even if its immutable validated inputs are identical;
- old attempt completions cannot mutate the resumed run.

This is a candidate design, not an adopted state machine.

## 4. Decision gates

Do not change FEX 0.1 in place until:
1. the 0.1 schema/semantic validator corpus is stable and cross-language equivalent;
2. typed output binding semantics and type compatibility rules are specified;
3. trust-profile envelope/signature and rollback/revocation policy are specified;
4. canonicalization is selected and cross-language vectors pass;
5. the 0.2 migration and compatibility behavior are documented.

## 5. Scope boundary

This note does not add cryptographic signing, a profile registry, output materialization, execution, or resume logic. It identifies design gaps that must be closed before a production FEX executor. FEX 0.1 remains a non-executable declarative research format.
