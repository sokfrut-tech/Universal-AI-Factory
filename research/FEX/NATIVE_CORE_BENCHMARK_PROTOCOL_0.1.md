# Factory Native-Core Footprint Benchmark Protocol v0.1

## Objective

Compare Python baseline, Rust and Zig on one identical bounded workload. The question is not "which language is fastest?" but whether a native component materially reduces deploy footprint and resident memory without reducing correctness, portability or maintainability.

No results are recorded yet. This document defines a reproducible experiment, not a benchmark claim.

## Workload contract

All implementations must expose the same command-line contract and produce byte-identical canonical result records:
1. Parse one FEX v0.1 document.
2. Perform structural and semantic checks against the same trusted test capability profile.
3. Validate a small task DAG and deterministic topological order.
4. Open the same SQLite database and execute one transaction that creates/reads/updates a task-attempt record.
5. Reserve/release CPU, memory and provider counters with a fencing token.
6. Reject stale completion and duplicate release.
7. Emit the same canonical JSON result and SHA-256 digest.
8. Execute no shell commands, network calls or arbitrary capability handlers.

The workload is a deterministic microservice-style CLI, not a full Factory executor. SQLite is the same pinned upstream version/build configuration for all implementations.

## Required implementations

- Python baseline: Python interpreter + standard-library json/sqlite3/hashlib; no third-party package.
- Rust: pinned stable toolchain; minimal dependency graph; SQLite via system C ABI in the first profile.
- Zig: pinned stable toolchain; SQLite via same system C ABI.
- Optional second profile: statically bundled SQLite for Rust and Zig, reported separately.
- Do not use Rust `no_std` as a direct competitor for a hosted SQLite/process-supervision service; it is a separate embedded experiment.

## Fairness controls

- Identical source-level feature scope and fixture corpus.
- Same SQLite library version, schema, pragmas, transaction count and database file layout.
- Same SHA-256 implementation contract and byte encoding.
- Release builds only for performance/size; debug builds measured separately for build footprint.
- Pin compiler/interpreter versions, OS image, CPU governor/power mode and environment.
- Warm-up runs excluded from steady-state latency; cold-start measurements use fresh processes and report method.
- No concurrent unrelated workload during baseline runs; repeat a separate contention test.
- At least 30 cold-start samples and 1000 operation batches per steady-state sample, with at least 10 independent batches.
- Report median, p95, min/max and dispersion; do not report only a best run.
- Repeat on Linux x86_64, Linux aarch64, Android/Termux ARM64 where supported, and Windows x86_64. Mark unsupported targets rather than substituting a different platform.

## Metrics

### Deploy footprint
- stripped executable bytes;
- required shared libraries and their actual installed bytes;
- Python interpreter + required standard-library modules + extension modules;
- total clean install bundle bytes;
- optional static-SQLite bundle separately.

### Runtime footprint
- idle RSS/PSS after fixed settling period;
- peak RSS/PSS over fixed workload;
- cold-start median/p95;
- steady-state p50/p95 latency and throughput;
- CPU time and wall time;
- allocations/allocated bytes if reliable platform instrumentation exists.

### Build/maintenance footprint
- clean build time and incremental build time;
- compiler/toolchain installation size;
- dependency count and lockfile size;
- cache size after one clean build and after repeated build;
- reproducibility of artifact hash from pinned inputs;
- number of platform-specific code paths and FFI surface.

### Correctness
- exact canonical output equality;
- same accepted/rejected corpus cases and first error codes;
- same DAG ordering;
- same SQLite state hash after every scenario;
- same stale-fencing, duplicate-release, retry and cancellation outcomes;
- malformed input fuzz corpus parity.

## Packaging profiles

Report at least these separately:
1. **System-linked native**: executable plus platform SQLite dependency.
2. **Bundled native**: executable plus bundled SQLite.
3. **Python current environment**: full currently used interpreter environment, measured not guessed.
4. **Python minimal deployment**: interpreter, stdlib modules actually required and sqlite extension/library.
5. **Debug/dev**: compiler, caches, headers and symbols. Do not mix this with end-user install size.

A single "binary size" comparison is insufficient.

## Run procedure

1. Record OS, kernel, CPU, RAM, filesystem, SQLite version and compile options.
2. Record compiler/interpreter versions and exact build flags.
3. Clean build each implementation in isolated directories.
4. Hash all produced artifacts and record dependency inspection output.
5. Install into clean target directories and measure total bytes.
6. Run idle process sampling at fixed intervals.
7. Run cold-start samples with fresh process per sample.
8. Run steady-state batches with warm-up separated.
9. Run correctness corpus and fault injection.
10. Publish raw CSV/JSON, scripts, environment manifest and hashes; do not commit machine-specific binaries unless needed as release artifacts.

## Decision thresholds (provisional gates, not results)

A native candidate advances only if:
- exact correctness and negative-test parity is 100%;
- no resource leak, stale fencing acceptance or premature reservation release occurs;
- install bundle is materially smaller than minimal Python deployment on at least two target classes, or provides a separately justified safety/operational advantage;
- peak and idle RSS are measured and do not regress materially for the target workload;
- cold-start and p95 are acceptable;
- reproducible builds and rollback are demonstrated.

A small binary that dynamically requires a large dependency bundle does not pass the footprint gate.

## Current status

Protocol defined; implementations and measurements not yet produced. No language has been selected. Python remains a development/research baseline, not a mandated production runtime.
