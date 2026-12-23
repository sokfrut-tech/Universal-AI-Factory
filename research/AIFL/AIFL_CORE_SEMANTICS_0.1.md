# AIFL Core Semantics 0.1

**Status:** proposed normative research contract; not implemented.
**Scope:** finite, typed, pure functional expressions plus a declarative task DAG lowered to FEX.
**Non-goal:** general-purpose programming, unrestricted computation, or granting runtime permissions.

## 1. Design invariants

1. AIFL source is untrusted data.
2. Compilation is deterministic for a fixed language version, compiler version, source bytes and trusted profile descriptor.
3. Pure evaluation has no ambient I/O, clock, randomness, process, network or filesystem access.
4. Effects are explicit and remain ordered across lowering and optimization.
5. The host capability profile, not source syntax, grants authority.
6. Runtime limits are authoritative; static bounds are an early rejection mechanism, not a substitute.
7. A value marked verified can only be introduced by a trusted verifier result bound to evidence and verifier version.
8. Any unsupported or ambiguous construct is rejected, never guessed.

## 2. Value model

The initial value domain is Bool, signed fixed-width integers (I32, I64), Bytes, valid Unicode String, finite List<T> with a statically declared maximum length, immutable Record with declared fields, tagged Variant / algebraic sum, Option<T>, Result<T,E>, and opaque typed references (ArtifactRef<T>, TaskRef<T>).

No floating-point values in the deterministic core 0.1. Decimal quantities must use a capability-defined fixed-point representation or validated decimal string. No implicit coercions. Integer overflow is a compile-time error when statically provable and a checked runtime error otherwise. Division by zero is an explicit error value.

Strings are Unicode scalar sequences encoded as UTF-8 at interchange boundaries. Normalization is not implicit: canonically equivalent Unicode strings remain distinct unless a declared operation explicitly normalizes them.

## 3. Expressions and evaluation

Core expression ideas include literals; variable references; immutable record construction and field selection; tagged variant construction and exhaustive match; pure function application; let binding; and explicit Result propagation / match. Bounded map, fold and filter are deferred features, not part of the first parser/compiler slice until their syntax, maximum-length propagation, fuel accounting and error semantics are specified.

Evaluation is strict, left-to-right, call-by-value. Function arguments are evaluated in source order. Record fields are evaluated in declared source order. Map/fold traversal preserves list order. Map/set iteration order is never implicit.

A pure function is referentially transparent: equal inputs under the same language semantics yield equal outputs or the same defined error. Recursion is excluded from 0.1. Function call depth and total evaluation fuel are bounded by compiler/runtime policy.

## 4. Types

Types are explicit in 0.1; global type inference is deferred. Local inference may be considered later only if diagnostics and deterministic interface signatures remain stable.

Function types include an effect row, conceptually:

    fn(A, B) -> Result<C, E> ! {Pure}

A task-producing function may declare:

    fn(Input) -> TaskRef<Output> ! {Model<profile>, Evidence<kind>}

The effect row is a declaration of required effects, not an authorization. The compiler checks that the program's effects are no broader than the selected trusted profile; the runtime independently checks every operation.

## 5. Effect semantics

Effects are divided into Pure, Read<Capability>, Write<Capability>, Network<Capability>, Process<Capability>, Model<ProviderProfile>, Clock<ClockPolicy>, Random<SeedPolicy>, and Evidence<ArtifactClass>.

The 0.1 compiler may type-check all categories, but an implementation may initially support only pure expressions and a small set of FEX task declarations. Unsupported effect kinds fail closed.

Effectful task execution is not evaluated as an ordinary expression. It emits a typed task declaration in the plan DAG. A task's effect class, idempotency, retry and cancellation contract must match the host-installed capability descriptor. Source annotations cannot downgrade the descriptor's effect class.

## 6. Task graph semantics

A plan consists of declared inputs with types and bounds; pure definitions; task declarations with unique stable IDs; explicit dependencies; typed output references; resource budgets; and evidence obligations.

The graph is finite and acyclic. A task may consume only declared plan inputs or typed outputs of transitive predecessors. The current surface grammar does not yet define an unambiguous task-output reference or binding syntax, and FEX 0.1 has no typed binding representation. Accordingly, task-output references are reserved semantics only: the first AIFL-to-FEX 0.1 compiler slice rejects them with AIFL_LOWER_UNREPRESENTABLE. Do not encode them as string values, magic keys or dependency-order conventions. Forward references may be accepted by a future parser once the syntax and target IR are specified, but semantic resolution must complete before lowering. Cycles, missing references, duplicate IDs and ambiguous names are errors.

The semantic order is a deterministic topological order: among currently ready nodes choose the lexicographically smallest UTF-8 byte sequence of task ID. This is a stable serialization rule, not a scheduling fairness policy. Runtime scheduling may choose another order only among independent ready tasks and must preserve observable effect dependencies.

## 7. Evidence-aware types

Candidate constructors are Raw<T>, Checked<T, RuleSet>, Verified<T, VerifierId, VerifierVersion>, Artifact<T, DigestAlgorithm>, and Claim<T, EvidenceSet>.

Only trusted capability descriptors may produce Checked or Verified. The compiler must not allow a cast, constructor, deserialization trick or generic function to forge these states. Deserialized claims are Raw until revalidated. Verified must bind to evidence digest, verifier identity/version, policy version and subject digest.

A verified type is a typed reference to an authoritative verification record; it is not itself a cryptographic proof. The ledger/verifier remains the source of truth.

## 8. Resource semantics

Each task declares finite upper bounds for CPU time, wall-clock timeout, memory, input bytes, output bytes, collection sizes and evaluation fuel. FEX 0.1 directly carries CPU time, timeout and memory bounds only. Input/output byte ceilings may be omitted from FEX only when an immutable trusted capability descriptor enforces an equal-or-stricter limit; otherwise lowering rejects. Evaluation fuel is a compiler/evaluator guard and must not be presented as an FEX task budget. If the task's correctness depends on runtime fuel enforcement unavailable in the target IR, lowering rejects.

All arithmetic in bound calculations is checked for overflow. Missing bounds are rejected for effectful tasks. Host ceilings can be stricter than source bounds and always win. Timeout does not prove process termination; task state remains unresolved until the supervisor confirms termination or recovery policy reaches a terminal uncertain state.

## 9. Error model

Compiler diagnostics have stable machine codes and source spans. At minimum: AIFL_PARSE_*, AIFL_NAME_*, AIFL_TYPE_*, AIFL_EFFECT_*, AIFL_BOUND_*, AIFL_GRAPH_*, AIFL_LOWER_*.

Diagnostics must not include nondeterministic memory addresses, host paths or secret values. Multiple errors are reported in deterministic source order, except where an earlier phase must stop to avoid unsafe interpretation.

Runtime errors are typed results with operation ID, task ID, attempt ID and evidence linkage; they are not arbitrary language exceptions.

## 10. Lowering contract to FEX

Lowering must:
1. reject any source construct not represented in FEX 0.1;
2. preserve task IDs, dependencies, effect class, idempotency, retry and cancellation policy;
3. preserve resource bounds without rounding them upward;
4. map typed predecessor references to explicit FEX bindings only when the target FEX version supports them;
5. emit stable task ordering and canonical output according to the selected canonicalization profile;
6. never add capabilities or infer missing permissions;
7. emit source-map metadata outside the security-sensitive FEX authority fields.

If a feature cannot be represented without semantic loss, compilation fails with AIFL_LOWER_UNREPRESENTABLE.

## 11. Optimization legality

Only pure expressions may be reordered, fused, common-subexpression-eliminated or memoized, and only when checked arithmetic/error behavior and evaluation fuel semantics are preserved.

Effectful operations are sequence barriers unless an explicit dependency proof permits concurrency. The compiler may not remove or duplicate effects, reorder writes, change retry/cancellation behavior, weaken evidence requirements, widen resource budgets, replace a verifier, or change task identity/idempotency semantics.

## 12. Versioning and compatibility

Language, compiler, FEX IR, capability profile, operation implementation and verifier versions are separate identifiers. A compiler must declare the exact target FEX version. Unknown major versions fail closed. Minor-version compatibility must be explicit, not inferred from field similarity.

## 13. Deferred decisions

Not specified in 0.1: canonical source format and Unicode normalization policy; exact surface syntax; type inference; modules/imports; user-defined recursive functions; general loops; macros/metaprogramming; proof assistant integration; signed profile wire format; streaming tasks and unbounded data; binary encoding.

These remain research questions, not implied features.


## 14. First-slice support boundary

The compiler-slice profile and surface grammar define the supported subset; this broader semantics proposal must not be read as a claim that every described value/operator is currently expressible or lowerable.

For the first compiler slice:
- supported candidate expressions are literals, names, immutable records/lists, named calls, field access, let bindings and closed Option/Result matches;
- `map`, `fold`, `filter`, loops, recursion, lambdas, imports, macros and user-defined variants are deferred;
- signed integer literals are permitted, but general unary arithmetic is not; `-0` is rejected;
- task-output binding is not representable in FEX 0.1 and must fail closed;
- FEX 0.1 lowering must preserve CPU, wall-time and memory ceilings and may not silently discard input/output byte or fuel constraints;
- cancellation mode `manual_only` is a distinct value and must never be rewritten as a stronger termination promise;
- compiler-known constructors are closed; unknown constructors are rejected.

This is a research support boundary, not a production language guarantee. AIFL 0.1 remains provisional until exact grammar, AST, diagnostic, corpus and cross-language parity tests agree.
