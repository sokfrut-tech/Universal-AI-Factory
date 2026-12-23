# WebAssembly/WAMR and embedded scripting alternatives for Factory (2026-12-20)

## Executive result

Add WebAssembly Micro Runtime (WAMR) as an optional research candidate for running separately packaged, untrusted or semi-trusted capability extensions. Do not replace the Factory's native core or the FEX plan format with Wasm.

The most promising architecture is:
- FEX remains the declarative, non-executable task graph.
- A small native host owns the ledger, resource reservations, process supervision, evidence verification and authorization.
- Optional Wasm modules may implement narrowly scoped compute extensions.
- The host exposes only explicit, versioned imports. No WASI filesystem or network preopens by default.
- Every module receives explicit memory, stack, execution-time/fuel and concurrency budgets where supported by the chosen runtime build.

This is a third execution boundary, not a fourth general-purpose language candidate.

## WAMR footprint claims: what the published numbers mean

WAMR's official project site advertises approximately 85 KB for an interpreter and 50 KB for AoT. The project README also reports smaller VM-core text sizes for a Cortex-M4F configuration (for example, about 58.9 KB fast interpreter and 29.4 KB AoT runtime) and separately lists WASI/builtin libc sizes.

These are component/configuration-specific figures, not a complete Factory worker package and not measurements on x86_64, Android ARM64 or OPPO hardware. They exclude or vary with libc/WASI features, native API bindings, module binary, AOT code, module linear memory, host stack, allocator and application code. Do not compare them directly with a Python environment or a complete Rust executable.

WAMR's memory-usage documentation describes distinct allocations for runtime/module structures, module buffer, AOT code, linear memory, libc heap, Wasm stacks and native thread stacks. The linear memory maximum may be omitted for non-shared memories, in which case it is effectively unlimited. Therefore, a secure profile must set explicit per-module maximum memory and separately budget host-side runtime memory and thread stacks.

## Security boundary

The W3C core specification says Wasm has no ambient access to the host environment: host interaction occurs through imports supplied by the embedder. The embedder is responsible for controlling those imports and the policy attached to them.

WAMR's embedding API supports selecting the native APIs exported to modules and can use a fixed host-provided memory pool. This is useful for constrained deployments, but it does not automatically make a host API safe. A broad import such as unrestricted file access, shell execution, arbitrary URL fetch or generic database query would reintroduce ambient authority through the host.

Factory rules:
1. No filesystem/network WASI preopens for generic extensions.
2. Expose narrow capability handles, not raw paths, sockets, SQL connections or process handles.
3. Validate module signature/hash, ABI version, import allowlist and declared memory before instantiation.
4. Set maximum linear memory, stack, threads and runtime allocator budget explicitly.
5. Keep task deadline/cancellation and host process lifetime outside the module. A Wasm trap or timeout is not proof that external side effects were rolled back.
6. Treat a module's declared effect class as untrusted; the host capability descriptor remains authoritative.
7. Do not put ledger authority, reservation release, fencing-token creation or verifier authority inside third-party Wasm modules.

## Candidate comparison

| Candidate | Best role | Main advantage | Main risk / cost |
|---|---|---|---|
| Rust native | Trusted core, ledger and validators | Memory safety and mature systems ecosystem | Build/toolchain and dependency footprint must be measured |
| Zig native | Small adapters and host utilities | Explicit control, cross-compilation, C ABI | More manual memory-safety burden; evolving ecosystem |
| WAMR + Wasm | Optional extension sandbox | Portable module format, narrow host imports, configurable footprint | Runtime/module/memory/stack costs; host API design is the real security boundary |
| Lua 5.4 embedded | Trusted configuration/policy scripting only | C library, designed to embed, host-controlled C API | Dynamic language and GC; script can still misuse any exposed host API |
| Python | Research glue, ML ecosystem, adapters | Strong ecosystem and fast iteration | Android embedding packages interpreter + stdlib + code; full deployment footprint must be measured |
| FEX | Portable task intent/IR | No arbitrary code or language runtime required to describe plans | Requires strict parser/semantic validator and trusted capability registry |

Lua is not a replacement for FEX: its flexibility creates a larger executable surface. It could be useful for local configuration or carefully restricted policy expressions, but only if a real use case appears.

## Proposed experiment

Add a separate WAMR profile only after the native Python/Rust/Zig baseline is stable.

### Module workload
A deterministic, pure function over bounded input:
- parse a small, already-validated binary record;
- compute a SHA-256 or other explicitly selected digest using host-provided input/output buffers;
- return a typed result;
- no filesystem, network, threads, clock, random source or ambient environment imports.

Compare:
- Rust native executable;
- Zig native executable;
- Rust->Wasm module + WAMR interpreter;
- Rust->Wasm module + WAMR AoT where available;
- Zig->Wasm module + same WAMR modes.

### Measurements
- total installed bytes: host runtime + module + required shared libraries;
- host runtime text/rodata/data separately from module bytes;
- peak and idle RSS/PSS;
- instantiation and first-call latency;
- warm p50/p95 call latency and throughput;
- per-call memory high-water mark;
- module compilation/AoT generation time and cache size;
- exact result parity, trap handling and deadline enforcement;
- behavior when imports are missing, over-requested or maliciously invoked.

### Security tests
- module requests undeclared import;
- module requests memory above policy;
- module loops indefinitely;
- module grows memory to its maximum;
- malformed module and invalid signature/hash;
- host import returns error or partial output;
- module traps after requesting an external side effect;
- stale task attempt tries to use a retained host handle.

The host must reject or terminate safely and retain/reconcile any external resource reservation until authoritative worker termination is known.

## Decision

WAMR is worth a controlled prototype as an optional extension runtime, not as the main Factory runtime. Its published core-size figures justify measurement, not an adoption claim. The first implementation milestone remains the dependency-free FEX reference validator and Rust/Zig parity; WAMR evaluation follows only if Factory has a concrete need to execute third-party or independently versioned extension code.

## Primary sources

- WAMR official overview: https://wasm-micro-runtime.github.io/wamr.dev/
- WAMR source and target-specific footprint notes: https://github.com/bytecodealliance/wasm-micro-runtime
- WAMR memory usage: https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/doc/memory_usage.md
- WAMR embedding and custom allocator/native API exports: https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/doc/embed_wamr.md
- WAMR memory tuning: https://github.com/bytecodealliance/wasm-micro-runtime/blob/main/doc/memory_tune.md
- W3C WebAssembly Core Specification, security considerations: https://www.w3.org/TR/wasm-core/
- WASI capability security: https://github.com/bytecodealliance/wasi.dev/blob/main/docs/security.md
- Lua 5.4 reference manual: https://www.lua.org/manual/5.4/manual.html
- Python Android embedding model: https://docs.python.org/3.13/using/android.html

Research only. No WAMR build, Android runtime test, module sandbox test or footprint measurement has been performed.
