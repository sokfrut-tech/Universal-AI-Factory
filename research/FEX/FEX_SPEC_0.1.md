# FEX — Factory Execution eXchange v0.1 (research proposal)

## Purpose

FEX is a compact, declarative, versioned task-graph representation. It is not a general-purpose programming language and does not embed arbitrary executable code. A host runtime maps each declared capability to an allowlisted implementation.

The goal is to let agents author portable task plans while the target machine executes them without requiring a Python interpreter or a large language runtime.

## Non-goals

- Not a replacement for Python, Rust, Zig or the Factory's existing task ledger.
- Not a general-purpose scripting language.
- Not a security sandbox by itself.
- Not a distributed transaction protocol or proof of exactly-once execution.
- Not a format for shipping model weights or arbitrary binaries.

## Document shape

A FEX document contains:
- `fex_version`: exact major/minor format version.
- `plan_id`: stable identifier for this plan instance.
- `capability_profile`: named, versioned allowlist expected from the runtime.
- `tasks`: finite directed acyclic graph of typed operations.

Each task contains:
- stable `id`;
- `op`: capability identifier resolved only through the runtime's allowlist;
- `depends_on`: explicit task IDs;
- `inputs`: bounded data object validated by the selected capability schema;
- `resources`: CPU, memory and wall-time request;
- `effects`: idempotency classification and optional idempotency key;
- `retry`: bounded retry policy; non-idempotent/unknown outcomes must not be blindly retried;
- `cancel`: cooperative/hard cancellation policy;
- `evidence`: required output/evidence declarations.

## Safety and determinism invariants

1. Unknown FEX envelope/task/control fields are rejected. The `inputs` object is validated against the selected capability's trusted input schema; the generic FEX schema does not invent a universal input-field vocabulary.
2. Unknown operations/capabilities are rejected before execution.
3. No shell command, import, eval, reflection, dynamic library path, URL, or arbitrary filesystem path is executable merely because it appears in the document.
4. Dependencies must exist; cycles and duplicate task IDs are rejected.
5. The graph is topologically validated; runtime tie-breaking is deterministic (lexicographic task ID unless the profile defines a stricter rule).
6. Resource values are bounded integers; no implicit unlimited resource request.
7. Retry count is bounded. `non_idempotent` and `unknown` effects default to no automatic retry.
8. A timeout does not imply worker termination. Resource release still requires authoritative termination confirmation.
9. Cancellation is a request/state transition, not proof of process death or rollback of external side effects.
10. The executor receives capability-scoped handles, not unrestricted ambient authority.
11. Canonical encoding is required before hashing/signing. JSON is the human-readable interchange form; canonical CBOR is a candidate compact wire form and must be specified/tested separately before adoption.
12. The IR describes intent; the durable ledger remains the authority for attempt state, fencing and evidence status.

## Minimal operation model

The `op` string is not a command. It names a capability registered in a local runtime profile, e.g.:
- `upkb.read_snapshot.v1`
- `evidence.validate.v1`
- `artifact.hash.v1`
- `resource.reserve.v1`
- `worker.reconcile.v1`

A capability descriptor defines input/output schema, side-effect class, required permissions, resource ceiling and implementation version. FEX cannot broaden those permissions.

## Example

```json
{
  "fex_version": "0.1",
  "plan_id": "research-check-001",
  "capability_profile": "factory-readonly-v1",
  "tasks": [
    {
      "id": "hash",
      "op": "artifact.hash.v1",
      "depends_on": [],
      "inputs": {"artifact_ref": "artifact://local/report.md"},
      "resources": {"cpu_millis": 100, "memory_bytes": 16777216, "timeout_ms": 5000},
      "effects": {"class": "read_only", "idempotency_key": null},
      "retry": {"max_attempts": 1, "backoff_ms": 0},
      "cancel": {"mode": "cooperative", "grace_ms": 100},
      "evidence": {"required": true, "media_type": "application/vnd.factory.sha256"}
    },
    {
      "id": "validate",
      "op": "evidence.validate.v1",
      "depends_on": ["hash"],
      "inputs": {"hash_task": "hash"},
      "resources": {"cpu_millis": 100, "memory_bytes": 16777216, "timeout_ms": 5000},
      "effects": {"class": "read_only", "idempotency_key": null},
      "retry": {"max_attempts": 1, "backoff_ms": 0},
      "cancel": {"mode": "cooperative", "grace_ms": 100},
      "evidence": {"required": true, "media_type": "application/vnd.factory.validation"}
    }
  ]
}
```

The example is illustrative: artifact URI resolution and capability semantics must be defined by the runtime profile. It is not permission to read arbitrary local files.

## Why this may be better than inventing a language

A general-purpose language requires parser/compiler, type system, runtime, package ecosystem, debugger, security review and long-term compatibility. FEX deliberately limits expressive power and delegates computation to reviewed native capabilities. This can deliver portability and low runtime footprint with far less language surface area.

## Open design questions

- Is the canonical wire encoding deterministic CBOR, a custom compact binary encoding, or canonical JSON first?
- How are capability profiles signed and versioned?
- How are secrets referenced without embedding them?
- How are output types and data-flow references represented without permitting arbitrary paths?
- Which task classes need bounded loops, if any? Initial v0.1 should not include loops.
- How are partial DAG completion and resumability represented while the ledger remains authoritative?
- How is compatibility negotiated between agent-authored plans and older target runtimes?

## Adoption gate

Before adoption, implement a parser/validator in Rust and Zig, then verify both accept/reject the same corpus and produce the same canonical hash. Test duplicate IDs, cycles, unknown fields, capability mismatch, integer overflow, oversized documents, excessive task count, unsafe operation names, non-idempotent retry attempts and cancellation semantics. No execution should occur before full validation.
