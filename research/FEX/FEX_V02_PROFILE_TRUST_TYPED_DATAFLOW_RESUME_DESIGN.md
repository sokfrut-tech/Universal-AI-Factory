# FEX v0.2 Profile Trust, Typed Dataflow and Resume Design

Date: 2026-12-20
Status: design proposal only. FEX 0.1 remains unchanged and non-executable.

## 1. Scope and compatibility boundary

This note closes three gaps identified in `FEX_PROFILE_TRUST_AND_TYPED_DATAFLOW_GAPS_0.1.md`:
1. authenticating trusted capability profiles and preventing rollback/revocation bypass;
2. statically typed predecessor-output bindings;
3. safe partial-DAG resume identity and invalidation.

It is not a v0.2 schema, implementation or production authorization. No executor is permitted to infer these rules from this note alone.

## 2. Canonicalization and signed profile envelope

### 2.1 Separate representation, identity and transport

- Human interchange remains JSON.
- Canonical identity uses one pinned canonicalization profile and a domain-separated digest.
- Optional compact transport is a separate media/profile version; it must not create a second identity for the same semantic profile.

JCS (RFC 8785) is the preferred initial canonicalization candidate because it has an existing cross-language specification. However, JCS uses I-JSON/ECMAScript number semantics. FEX v0.1's signed-64-bit integer inputs exceed the exact interoperable JSON integer range. Do not hash arbitrary int64 values through JCS and assume parity.

Proposed v0.2 rule:
- canonicalized numeric values are restricted to the exact safe integer range (-(2^53-1)..+(2^53-1));
- values requiring signed-64-bit range use an explicit capability-schema type `int64_decimal`, represented as a canonical base-10 string with grammar `0 | -?[1-9][0-9]*`, no plus sign, no leading zeroes, no negative zero, and exact signed-64-bit range;
- resource/time/count fields remain JSON integers and have tighter per-field limits; profile versions, registry sequence numbers and timestamps are also constrained to the JCS safe-integer range;
- reject floats, NaN, infinities, unpaired surrogates and duplicate keys before canonicalization.

This is a candidate v0.2 compatibility break. Do not silently reinterpret v0.1 numbers.

### 2.2 Envelope shape

The profile envelope separates signed payload from signature metadata. Illustrative shape:

```json
{
  "envelope_version": "1",
  "payload": {
    "profile_id": "factory-readonly",
    "profile_version": 7,
    "profile_schema_version": "1",
    "publisher_id": "factory-maintainers",
    "publisher_key_id": "profile-signing-2026-a",
    "minimum_host_abi": 1,
    "maximum_host_abi": 3,
    "issued_at": 1808000000,
    "not_before": 1808000000,
    "expires_at": 1810000000,
    "operations": {}
  },
  "profile_digest": "sha256:<lowercase-hex>",
  "signature": {
    "algorithm": "Ed25519",
    "value": "<base64url-no-padding>"
  }
}
```

All fields in `payload` are signed. The digest is computed over canonical payload bytes with domain separation:
`SHA-256(UTF8("FEX-PROFILE\0v1\0") || JCS(payload))`.

The signature signs the same domain-separated canonical bytes (not a JSON serialization of the envelope). The signature algorithm is pinned by the envelope/profile version; the document cannot choose arbitrary algorithms or downgrade to `none`. Ed25519 is a candidate because it is a fully specified signature scheme with a compact key/signature representation. Key ID is inside the signed payload and must resolve only through host-installed trust roots.

The exact digest encoding, signature byte encoding, and test vectors must be fixed before any profile is signed or persisted.

### 2.3 Verification and anti-rollback order

1. Enforce profile byte ceiling, UTF-8, no BOM, no duplicate keys, no floats and parser depth.
2. Validate the closed envelope and payload schema.
3. Validate canonical integer and Unicode constraints.
4. Canonicalize payload with the pinned JCS profile.
5. Recompute domain-separated SHA-256 and compare digest in constant time.
6. Resolve `publisher_id + publisher_key_id` from host-installed trust store; never trust a key supplied by the envelope.
7. Verify Ed25519 signature over domain-separated canonical bytes.
8. Check host ABI range.
9. Check validity window using trusted host clock policy.
10. Check monotonic profile version and registry sequence scoped to publisher + profile ID.
11. Check profile/key revocation epoch and freshness.
12. Freeze the verified immutable profile snapshot and record digest/version/key ID in each attempt.

No network request is performed while a task is executing. Registry synchronization is out-of-band. If offline revocation data exceeds its configured freshness window, fail closed for new attempts. Existing attempts retain their original profile digest; revocation triggers an explicit drain/reconcile policy, not silent contract mutation.

### 2.4 Key rotation and emergency revocation

- Trust roots are provisioned out-of-band by operator policy.
- A key may sign only profiles within its granted publisher/profile scope.
- Rotation uses an independently trusted root update or an overlap period with both keys authorized.
- Revocation is monotonic and separately authenticated; a profile cannot revoke or authorize its own signer.
- New profile version/digest is immutable; never overwrite a signed profile in place.
- Rollback protection persists the highest accepted version/sequence even across restart and backup restore. Restoring an old database must not silently lower the anti-rollback watermark.

## 3. Typed dataflow (candidate v0.2)

### 3.1 Trusted operation descriptors define contracts

The plan does not declare its own output types. The trusted operation descriptor defines:
- named outputs and their schema/type;
- named inputs, schema/type and whether each field may be literal, bound, or either;
- maximum output bytes and item counts;
- output trust class (ordinary result vs verifier-attested result);
- whether the consumer requires verified source output.

### 3.2 Task binding syntax

Candidate task fields:
- `inputs`: literal values only;
- `input_bindings`: map of input field to `{task_id, output}`.

A field cannot appear in both. The consumer descriptor must explicitly allow binding for that field. No expression language, interpolation, path lookup, URL dereference, shell expansion or arbitrary resolver is allowed.

### 3.3 Static validation

Before scheduling:
1. source task exists and is a strict ancestor of consumer;
2. source output exists in the source operation's trusted descriptor;
3. target input exists and permits binding;
4. source and target types are compatible under exact rules (no implicit coercion);
5. no duplicate or unknown binding;
6. required inputs are satisfied exactly once by literal or binding;
7. the source output size and collection limits fit the consumer's accepted bounds;
8. the source task's effect class and output trust class satisfy the consumer's requirements;
9. dependency and topological order remain deterministic.

A dependency edge without a binding remains a pure ordering constraint. Binding does not automatically make every source output trusted: a consumer requiring verified output waits for independent verifier evidence.

### 3.4 Runtime materialization

- The host reads the exact predecessor attempt output from the ledger/artifact store.
- It verifies attempt ID, fencing token, profile digest, operation implementation version, output name, digest and verifier state.
- It materializes the typed value without interpreting it as code or a path.
- Missing, stale, invalid or unverified output blocks the consumer; no fallback to literal input or a new resolver lookup.
- Output bytes are bounded and content-addressed. Large artifacts remain opaque references; only the capability owning the reference may dereference it.
- Secret-taint propagation and declassification require a separate policy; v0.2 must not silently downgrade secret labels.

## 4. Partial DAG resume

A reusable node identity includes:
- canonical plan digest;
- verified profile digest and profile version;
- host ABI;
- operation implementation version;
- canonical literal-input digest;
- ordered binding-source output digests and source attempt identities;
- relevant capability configuration/version.

Resume rules:
- completed nodes may be reused only if the entire identity matches and output evidence remains valid;
- changed profile, operation implementation, literal input or predecessor output invalidates that node and all descendants;
- every resumed execution gets a fresh attempt ID and fencing token;
- old attempt completions cannot mutate resumed state;
- non-idempotent/unknown uncertain outcomes enter `reconcile_required`, never auto-replay based on plan equality;
- a profile revocation or incompatible ABI blocks new attempts and triggers explicit drain/reconcile.

## 5. Required conformance corpus

Before a v0.2 schema is approved, tests must cover:
- bad/unknown signer, forged digest, invalid signature, key scope mismatch;
- expired/not-yet-valid profile, stale revocation snapshot, revoked key/profile;
- lower profile version after higher accepted version, registry rollback after DB restore;
- algorithm downgrade and unknown critical fields;
- safe-integer edges, int64_decimal canonical grammar, overflow, negative zero and leading zeros;
- binding to missing task/output, non-ancestor, incompatible type, duplicate literal+binding, unknown input, output size overflow;
- unverified output consumed by a verifier-required input;
- stale attempt output, fencing mismatch, profile digest mismatch;
- resume invalidation after profile, implementation, input or upstream output change;
- uncertain non-idempotent completion must not replay.

All negative cases must be tested in Python and Rust against identical fixtures before a v0.2 implementation decision.

## 6. Non-goals and stop conditions

- No v0.2 executor, profile registry, key management service or signature library is introduced here.
- No arbitrary loops, dynamic code, shell execution or plugin-defined capabilities.
- No silent migration of v0.1 plans.
- Do not select JCS or Ed25519 solely because they are named here; implement independent test vectors and compare supported target platforms first.
- Do not add a cryptographic dependency to the minimal runtime until full deployed footprint and maintenance burden are measured.

## 7. Standards references

- RFC 8785 (JCS): https://www.rfc-editor.org/rfc/rfc8785.html
- RFC 8032 (EdDSA/Ed25519): https://www.rfc-editor.org/rfc/rfc8032.html
- RFC 8949 (CBOR): https://www.rfc-editor.org/rfc/rfc8949.html

The standards inform candidate mechanics; the FEX envelope, domain separation, trust registry, revocation and rollback policy above are proposed application-level rules and require independent review.
