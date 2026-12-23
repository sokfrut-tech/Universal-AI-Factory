# Compact Systems Language Evaluation for Universal AI Factory — 2026-12-20

## Scope and decision rule

This is a research-only language and deployment-footprint evaluation. It does not authorize a rewrite, a language switch, or changes to production execution. The user's concern is concrete: Python interpreter + packages + duplicated environments can consume substantial disk space and memory. We must measure the whole delivered artifact, not compare language syntax or a "hello world" binary alone.

Separate four footprints:
1. **Build footprint** — compiler, SDK, caches, downloaded crates/packages, debug symbols.
2. **Deploy footprint** — executable/shared libraries, runtime, native libraries, model/data assets.
3. **Resident footprint** — RSS/PSS after idle, warm start, representative load, peak.
4. **Operational footprint** — startup time, update size, crash recovery, diagnostics, cross-platform maintenance.

A tiny executable does not imply a small application if it dynamically depends on libc/OpenSSL/SQLite or ships model assets. A smaller runtime does not guarantee lower RSS.

## Candidate assessment from primary documentation

### Rust — strongest default candidate for safety-critical native core
- Rust `no_std` can avoid linking `std` and use `core`; allocation can be opted into separately through `alloc`. A no_std binary must supply panic handling and entry/runtime details.
- rustc supports size-focused optimization levels `s` and `z`, and `panic=abort`; actual size depends on dependency graph, target, linker, LTO, symbols and allocator.
- Strengths: memory safety without tracing GC, mature ecosystem, strong type system, broad OS/CPU support.
- Costs: compile/build cache can be large; learning and async/FFI complexity; crates can erase size gains. `no_std` is not automatically suitable for a hosted service requiring filesystem, sockets, threads and process supervision.
- Official sources: Rust `no_std`, Embedded Rust Book, rustc codegen options.

### Zig — strongest compact native/toolchain and C-interoperability challenger
- Zig emphasizes explicit control, no hidden allocations/control flow, cross-compilation, C interoperability and a toolchain that can compile C/C++.
- Official project material describes standalone toolchain distribution and cross-compilation; actual application size still requires measuring selected stdlib use and linked system libraries.
- Strengths: excellent for small platform adapters, native utilities, C ABI boundaries, cross-target builds, allocator-explicit code.
- Risks: language/toolchain ecosystem and APIs are still evolving; standard-library/API stability and long-term maintenance must be checked at pinned version. No automatic memory safety equivalent to Rust's ownership model.
- Official sources: Zig language overview, reference, "Why Zig" page.

### Nim — candidate for compact high-level native modules, but verify generated C and allocator behavior
- Nim 2.4.4 documentation recommends ORC for new code; ORC uses reference counting and cycle handling by trial deletion, with move semantics and compiler optimization.
- Strengths: higher-level productivity, native C backend, ARC/ORC, easier migration of algorithmic code than a fully low-level language may offer.
- Risks: ORC and runtime footprint must be measured; C backend and dependency choices influence artifact; less appropriate than Rust for a security-critical process boundary unless separately audited.
- Official source: Nim Memory Management.

### Hare — minimalist systems alternative, not a first platform choice
- Official project describes static typing, manual memory management and minimal runtime. Its FAQ explicitly notes fewer memory-safety guarantees and fewer abstractions than Rust; it uses qbe rather than LLVM and documents workload-dependent lower generated-code performance.
- Strengths: small/simple toolchain philosophy, low runtime assumptions.
- Risks: smaller ecosystem, manual memory management, reduced portability/tooling/library coverage, performance trade-off documented by project. Better research curiosity than core production choice.

### C3 — pragmatic C successor worth a small spike
- Official docs describe native systems programming, C ABI compatibility, optional/slice safety features, allocator control, contracts and LLVM backend.
- Strengths: easy coexistence with existing C/C++, familiar low-level model, potential to reduce glue.
- Risks: evolving compiler/stdlib; project docs warn that docs may not reflect current language state. Not enough evidence to prefer over Rust/Zig for Factory's core.
- Official sources: C3 introduction and design goals.

### Odin — useful for data-oriented compute, not first choice for the coordinator
- Official docs emphasize manual memory management, custom allocators and data-oriented design.
- Strengths: explicit allocator control and good fit for simulation/compute-heavy code.
- Risks: manual memory safety, ecosystem/platform coverage and suitability for long-lived security-sensitive orchestration need additional verification.
- Official sources: Odin overview and FAQ.

### V — interesting but not ready as the core on current evidence
- Official docs describe default tracing GC, manual `-gc none`, arena allocation and an `-autofree` mode.
- The V site explicitly describes autofree as experimental/not production-ready. Therefore it must not be selected on the assumption that it already offers production-quality automatic memory management without GC.
- Strengths: approachable syntax, fast compile claims, several memory-management modes.
- Risks: GC default; autofree experimental; claims need independent measurement; toolchain maturity and semantics need further audit.
- Official sources: V memory management docs and FAQ.

### Go — productive service language, but not a footprint-first winner
- Go's standard toolchain ships a runtime and garbage collector with applications. GC improvements do not remove the runtime or its memory-management behavior.
- Strengths: concurrency, networking, mature tooling, operational simplicity.
- Risks: not the first choice if minimizing binary/runtime and resident footprint is the primary objective.
- Official source: Go GC guide.

## Preliminary ranking for Factory (hypotheses, not benchmark results)

| Candidate | Likely best role | Footprint potential | Memory safety / control | Ecosystem / risk |
|---|---|---|---|---|
| Rust | durable coordinator core, ledger, verifier boundary, native adapters | High when dependency graph is controlled | Strong ownership safety; explicit low-level options | Best overall maturity; learning/build cost |
| Zig | tiny platform adapters, process supervisor, native utilities | High | Explicit control; safety is more programmer-dependent | Smaller/evolving ecosystem |
| Nim | high-level native modules and algorithms | Medium–high, must measure ORC/runtime | ORC and ownership-like moves; not Rust-equivalent | Moderate ecosystem, C backend |
| C3 | existing C/C++ adjacent modules | High potential | Explicit low-level control with some safety features | Evolving language/toolchain |
| Hare | small standalone tools | High potential | Manual memory | Small ecosystem, documented performance trade-off |
| Odin | data-oriented compute kernels | High potential | Manual memory/custom allocators | Narrower ecosystem |
| V | prototypes and small utilities only for now | Uncertain | Modes vary; autofree experimental | Maturity/GC caveats |
| Go | network/control services where productivity dominates | Medium | GC-managed | Mature, but runtime remains |

No binary-size or RSS values are asserted here. Ranking is a reasoned shortlist to validate experimentally.

## Recommended architecture: language-neutral Factory Core ABI

Do not rewrite all Python. Establish a narrow, versioned boundary:
- Python remains optional research glue, scientific notebooks, model adapters and workflows where its ecosystem materially helps.
- A native core owns durable state transitions, task validation, evidence hashing, resource accounting, fencing, deterministic serialization and process-supervisor adapter contracts.
- Use a stable C ABI or versioned binary protocol at first; avoid making Python extension ABI a hard dependency.
- Keep SQLite schema and on-disk formats language-neutral. No migration of authoritative state merely because implementation language changes.
- A native helper can be shipped as one executable and called by Python or another host. This allows gradual replacement and rollback.
- For embedded Android/Termux, build a separate ARM64 target and measure actual OPPO/Android constraints; do not assume desktop Linux ABI or cgroup/systemd support.

## An innovative alternative: FEX (Factory Execution eXchange), a tiny declarative task IR

Instead of inventing a new general-purpose programming language, prototype a deliberately small, versioned intermediate representation:
- declarative task graph, typed inputs/outputs, resource request, retry class, idempotency class, timeout, cancellation contract and evidence requirements;
- no arbitrary loops, imports, reflection, dynamic code loading or unrestricted filesystem/network access in the IR;
- canonical CBOR or a strict binary encoding for compact transfer; JSON remains human-readable debug/export form;
- compiler/validator in Rust first, with a possible Zig runtime experiment;
- deterministic state-machine semantics and explicit side-effect capability tokens;
- native executor interprets the validated IR; Python can author plans but is not required on the target machine.

This is not a new general-purpose language. It is a constrained execution contract that can reduce runtime dependencies, make tasks portable across agents, and improve reproducibility. A later DSL frontend can compile to the same IR. Keep it research-only until the schema, security model and benchmarks pass.

## Benchmark protocol before choosing a language

Build the same small workload in Rust, Zig, Nim and C3 (optionally Hare/Odin as exploratory):
1. read/write SQLite ledger transaction;
2. validate task evidence and canonicalize a payload;
3. reserve/release CPU+memory+provider resources;
4. reconcile a fake worker identity and fencing token;
5. parse a compact task plan and execute a deterministic DAG;
6. cancellation and crash-recovery transitions.

Record, per target (Linux x86_64, Linux aarch64/Android where feasible, Windows x86_64):
- stripped executable bytes; shared-library dependencies; install bundle bytes;
- cold-start median/p95; idle RSS/PSS; peak RSS/PSS; allocations/bytes if available;
- throughput and p50/p95 latency;
- build time, compiler cache size, dependency count, SBOM size;
- exact output parity, state hashes, negative/failure parity, sanitizer/fuzzer findings;
- cross-compilation reproducibility and upgrade/rollback behavior.

Use pinned compiler versions, identical feature scope, identical SQLite mode and input corpus. Include a baseline Python implementation packaged both with the current environment and with a minimal deployment bundle. Separate debug from release. Never compare a tiny no_std binary with a full-featured hosted service.

## Migration gates

- No language decision from hello-world size or synthetic throughput alone.
- First target a leaf component with a stable contract, not the entire Factory.
- Require functional parity and negative-test parity before any shadow deployment.
- Keep Python implementation as authoritative fallback during the experiment.
- Do not change PR #60/#61 or main. Keep this research isolated in PR #62.
- Do not introduce Rust/Zig compiler or runtime dependencies into production CI until a measured candidate wins.

## Primary references

- Rust no_std: https://doc.rust-lang.org/std/attribute.no_std.html
- Rust embedded no_std: https://doc.rust-lang.org/stable/embedded-book/intro/no-std.html
- Rust codegen options: https://doc.rust-lang.org/rustc/codegen-options/index.html
- Zig overview: https://ziglang.org/learn/overview/
- Zig rationale/toolchain: https://ziglang.org/intro/why_zig_rust_d_cpp/
- Nim memory management: https://nim-lang.org/docs/mm.html
- Hare overview/FAQ: https://harelang.org/ and https://harelang.org/documentation/faq.html
- C3 introduction/design: https://c3-lang.org/getting-started/introduction/ and https://c3-lang.org/getting-started/design-goals/
- Odin overview: https://odin-lang.org/docs/overview/
- V memory management: https://docs.vlang.io/memory-management.html
- Go GC guide: https://go.dev/doc/gc-guide

## Status

Research-only. No language has been selected, no Factory production code has been rewritten, and no footprint benchmark has yet been run. Next step: implement the same minimal ledger/task-IR spike in Rust and Zig (plus Python baseline), then measure on actual target platforms.
