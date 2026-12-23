# FEX Canonical Encoding Options — Research Note 0.1

Date: 2026-12-20
Status: decision proposal; no canonical format is normative yet.

## Problem separation

FEX has three different concerns that must not be conflated:

1. Human-authored/interchange representation.
2. Canonical bytes used for hashes, signatures and reproducible identity.
3. Optional compact transport/storage representation.

One format may serve more than one role, but the roles must be independently specified. A compact encoding is not automatically canonical, and deterministic output from one compiler build is not necessarily stable across versions.

## Standards reviewed

### JSON Canonicalization Scheme (JCS), RFC 8785

JCS defines a hashable JSON representation using strict ECMAScript primitive serialization, the I-JSON subset and deterministic property sorting. Invalid Unicode such as lone surrogates must fail. This fits the existing JSON FEX authoring form and has a published interoperability target.

Constraints:
- JCS numbers follow ECMAScript/IEEE-754 serialization rules; interoperable integers are limited to the exact safe integer range (-(2^53-1) through +(2^53-1)).
- FEX v0.1 currently permits signed 64-bit integers in task inputs. That is wider than JCS-safe integer semantics and must be narrowed or encoded as schema-defined decimal strings before JCS can be normative.
- Every implementation must match JCS escaping, property ordering, number serialization and Unicode behavior; sorting JSON keys with a language's default map ordering is not sufficient.
- Duplicate object keys must be rejected before canonicalization. JCS does not repair ambiguous input.

Primary source: RFC 8785 — https://www.rfc-editor.org/rfc/rfc8785.html

### Deterministically encoded CBOR, RFC 8949

RFC 8949 defines core deterministic encoding requirements including preferred shortest encodings, definite lengths and deterministic map-key ordering. It can provide a compact binary representation and supports integer values beyond the JCS safe-integer range.

Constraints:
- FEX must pin one exact deterministic profile and permitted data model, not simply say "CBOR".
- Tags and alternate semantic representations must be prohibited or specified consistently.
- JSON-to-CBOR mapping, duplicate-key handling, string normalization policy and unknown-field behavior must be explicit.
- A CBOR parser/encoder is an additional implementation surface and may add dependencies; actual size and runtime cost must be measured.

Primary source: RFC 8949 — https://www.rfc-editor.org/rfc/rfc8949.html

### Protocol Buffers

The official Protobuf documentation explicitly warns that serialization is not canonical. Deterministic serialization only promises stability for a particular binary and may change with schema, implementation, build flags or library version. It must not be used as FEX's cross-version canonical hash representation without a separate canonicalization layer.

Primary source: https://protobuf.dev/programming-guides/serialization-not-canonical/

## Candidate comparison

| Candidate | Human readable | Canonical standard | Compact wire | Main issue |
|---|---|---|---|---|
| JSON + JCS | Yes | Yes, RFC 8785 | No | Safe-integer and exact JCS implementation constraints |
| JSON + custom sorted keys | Yes | No shared standard | No | Easy cross-language drift; reject |
| CBOR deterministic profile | No | RFC 8949 base rules | Yes | FEX must pin profile and JSON mapping |
| Protobuf deterministic mode | No | Not canonical | Often compact | Not stable across versions/builds; reject as hash identity |
| Custom binary format | No | No | Potentially | New parser/spec/fuzzing burden; premature |

## Provisional recommendation

1. Keep JSON as FEX v0.1 authoring and debug interchange.
2. Prefer RFC 8785 JCS as the first canonical-hash candidate because it avoids inventing a serializer and matches the current JSON model.
3. Before adopting JCS, narrow all numeric values that participate in canonical JSON to the exact safe-integer range. For larger values, require capability-specific decimal strings with explicit grammar/range rules. Existing fixed resource fields are already below that threshold.
4. Evaluate deterministic CBOR as an optional compact transport profile, not as a second competing hash identity. If adopted, its bytes are derived from the validated semantic document and use a separate media/profile version.
5. Do not use Protobuf deterministic mode as canonical identity.
6. Do not invent a new encoding until measurements show RFC-based formats fail a concrete requirement.

## Required conformance work before decision

- Add JCS vectors for key ordering, escapes, Unicode, negative zero rejection, integer boundaries and duplicate keys.
- Test independent JCS libraries in Rust, Zig and Python against byte-for-byte vectors.
- Decide whether all FEX input numbers are safe integers or capability-defined decimal strings.
- If CBOR remains interesting, create equivalent CBOR vectors and compare bytes, encoded size, parser dependency footprint and p50/p95.
- Publish the exact canonicalization profile/version and digest domain separation before signing or persistence depends on it.

## Current decision state

No canonicalization is selected or normative. JCS is the preferred first candidate for hash identity; deterministic CBOR remains an optional compact-wire candidate. This is a research recommendation, not an implemented feature or production guarantee.
