# AIFL design proposal checkpoint — 2026-12-20

## Status
Research-only proposal committed to PR #62. No production language decision, compiler, runtime, benchmark or certification.

## User direction
Investigate whether a purpose-built functional language could make Universal AI Factory more coherent for AI-agent collaboration, deterministic execution, evidence handling, adaptive algorithms and compact deployment.

## Key design correction
Do not optimize for one assistant's presumed personal preferences. Models are replaceable and do not have stable private runtime requirements. Optimize for multi-agent interoperability, human auditability, safety, deterministic behavior, portability and measured deployment cost.

## Proposed AIFL
Working name: Adaptive Intelligence Functional Language (AIFL), provisional; check name collisions/trademarks before public branding.

Recommendation: a small typed functional/declarative authoring DSL that compiles to FEX, not a second general-purpose language/runtime.

Architecture:
1. Agent/human authors AIFL.
2. Immutable typed AST.
3. Static type/effect/resource/evidence checks.
4. Deterministic lowering to FEX.
5. Existing trusted FEX validator and host-installed capability profile.
6. Durable Factory ledger owns attempts, reservations, fencing and evidence status.
7. Native runtime executes allowlisted capabilities.
8. Independent verifier gates promotion.

Core concepts proposed:
- immutable data, pure functions, algebraic data types and exhaustive pattern matching;
- explicit effects for file/network/process/model/clock/random/evidence operations;
- capability types are requests, never permissions; host profile remains authoritative;
- evidence-aware types Raw/Checked/Verified/Artifact/Claim, with Verified constructible only by trusted verifier capabilities;
- bounded resource budgets and finite DAGs;
- typed predecessor outputs, no arbitrary path lookup;
- explicit verify/recover/consensus/parallel/sequence constructs;
- algorithm registry with contracts, provenance, resource bounds, test corpus and benchmark evidence;
- isolated meta-optimization only, with differential tests, fuzzing, independent review, staged rollout and rollback; no self-modifying production trust policy.

Relationship to current stack:
- FEX remains stable execution/interchange IR.
- AIFL is a higher-level authoring layer, only if proven useful.
- Rust is leading candidate for trusted parser/compiler/validator/runtime components; Zig remains a measured alternative.
- Python remains optional for research and model ecosystem.
- No WebAssembly/VM unless footprint/isolation measurements justify it.
- SQLite ledger/schema remain language-neutral.

## Critical risks
Language/runtime bloat; type/effect annotations mistaken for security; forged verification claims; unsound compiler optimization; resource-estimate error; hostile AI-generated source; version skew; provisional name collision.

## Gates
A. Freeze tiny semantics and grammar before compiler.
B. Build Rust reference compiler and independent conformance checker; shared positive/negative corpus and stable diagnostics.
C. Compile a read-only UPKB workflow and evidence-validation workflow to FEX; require parity with hand-authored FEX and Python-generated FEX.
D. Measure complete deploy bundle, binary, shared libraries, RSS/PSS, startup, p50/p95, CPU, build/cache, parity and failure behavior on Linux x86_64, ARM64/Android/Termux where feasible and Windows.
E. Only then test adaptive scheduling/optimization in shadow mode.

## Evidence and artifacts
- research/AIFL/AIFL_DESIGN_PROPOSAL_0.1.md — detailed proposal and illustrative syntax.
- PR #62: https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62
- Proposal commit: 7fe9f5aaba1d037c63833090b62460346cc51cfb.

## Validation status
The commit was created on the existing research branch and a PR comment records scope. fetch_commit_workflow_runs returned no workflow runs for this commit for either pull_request or push; therefore no CI result is claimed for this new AIFL document. Existing prior PR #62 UPKB success does not validate this new commit. No grammar/parser/compiler tests exist yet.


## Implementation checkpoint — bounded lexer prototype (2026-12-20)

Added research-only implementation files:
- `research/AIFL/prototype/python/aifl_lexer.py`
- `research/AIFL/prototype/python/test_aifl_lexer.py`
- `research/AIFL/AIFL_LEXER_CONTRACT_0.1.md`
- `research/AIFL/AIFL_IMPLEMENTATION_ROADMAP_0.1.md`

Lexer contract: strict UTF-8; reject lone surrogates; 1 MiB default source limit; 100,000 token limit; ASCII identifiers; JSON-compatible string escapes; ASCII whitespace and // line comments; half-open UTF-8 byte spans; 1-based line and scalar column; stable lexical error codes. Keywords remain identifier tokens. The module has no I/O, capability resolution, FEX lowering or execution.

Commits:
- Roadmap: `952e662706e29666c12f25f16cf93f310df70c56`
- Lexer prototype: `a795725fb9c721c9dcb40c8f538df136f3a1bffa`
- Lexer tests: `7d2b6508b3d066dce561b1cbea92507c94dfb178`
- Lexer contract: `f53b6eaa44a80deb35d4c25ae813c543d85b7a2c`

Validation status: source files were written to the research branch. The unit test file has not yet been executed in this checkpoint; CI must be checked against the latest commit before claiming verification. Rust/Zig lexer parity, parser, AST, semantic analysis, FEX lowering, fuzzing and benchmarks remain outstanding. No production code or main branch was changed.


## Lexer edge-case correction and spot-check (2026-12-20)
- Cross-checked the lexer boundary against the existing AIFL AST contract: UTF-8 BOM is forbidden in v0.1. Added an explicit AIFL_LEX_BOM diagnostic and a regression fixture rather than allowing a generic unsupported-character error.
- Added the BOM code to the lexer contract.
- Commits: BOM implementation ebe46d103e7ab77e5947aca0c97866cee66c8927; test 74729c376eeba4a557eaa6b0653c3299eeeac045; contract 324ddb95f4b7d8846a3f4d4cdf9f1a7f3e04ea43.
- A local behavioral spot-check of a mirrored copy of the lexer logic passed 8 groups: comments/arrow/line, UTF-8 byte spans, escaped newline and surrogate-pair decoding, malformed UTF-8, lone surrogate, malformed/unterminated strings, source/token limits and non-ASCII identifier rejection. This was not execution of the checked-in module or its unittest file; treat it as a development sanity check only.
- Remaining verification: execute the exact checked-in unittest file in CI; test BOM and CRLF/tab/multibyte span boundaries; then Rust/Zig differential lexer parity. No parser/compiler or production code.

## Lexer hardening and exact-test CI wiring (2026-12-20)
- Replaced repeated UTF-8 prefix encoding for token spans (quadratic on many-token inputs) with a compact linear byte-offset table. Source and token limits can now only be tightened by callers; the mandatory EOF token consumes one token slot.
- Invalid UTF-8 bytes now report the line/scalar column derived from the valid prefix.
- Added regression cases for literal BOM rejection, CRLF/tab/multibyte byte positions, invalid UTF-8 location, and EOF-inclusive token limits.
- Added `.github/workflows/aifl-research-prototype.yml` to compile and run the exact checked-in Python lexer unittest suite on research-branch pushes, PRs and manual dispatch.
- Contract clarified: linear-time byte offsets, caller-tightenable limits, EOF counting, BOM rejection and CR/LF column semantics.
- Commits: lexer hardening `14ad953b193add7e1cf68d9a020d9edf85d99c61`; regression tests `08071b84e0bdf746295c384583be2bd6083eca93`; workflow `61c2058517fd4facb244173dc1b5d6a0d9ade49f`; contract `35143c6b1b80604556a6517025808f5040b6e3cf`.
- Verification status: workflow-run lookup for the workflow-file commit returned no run. The exact test suite has not yet been executed by CI or locally in this checkpoint. The workflow is now present; do not mark the lexer verified until a real run completes successfully.
- Remaining gaps: parser and AST are not implemented; Rust/Zig parity is absent; the language-neutral corpus is not yet wired to this lexer; no fuzzing or performance measurements exist. No production code, main branch or active SQL/World Intelligence PRs changed.
## Lexer regression results and grammar gap audit (2026-12-20)
- A local mirrored copy of the current lexer and checked-in test cases ran 12 unittest cases: 12 passed after correcting the Unicode span test to place a multibyte scalar inside a valid string literal. This is a local mirror, not execution of the checked-in repository files; CI has not yet returned a workflow run.
- The failing test exposed an invalid assumption in the test fixture, not a lexer defect: non-ASCII identifiers are intentionally rejected in AIFL 0.1.
- Added `research/AIFL/AIFL_GRAMMAR_GAP_AUDIT_0.1.md` (commit `d0edc20b49df0cab6f7a815b3b33b3db5681b419`). It identifies grammar/AST mismatches: function block cardinality, signed literals missing from lexer, illustrative lambda/pipeline syntax outside grammar, record/block/type ambiguity, missing task output binding syntax, variant declaration/exhaustiveness gap, and `bounded` scope.
- Parser gate: reconcile grammar and AST before implementing parser. Recommended choices are a single final expression per function body; signed integer literals but no general arithmetic; named function calls only; explicit typed task bindings; and no exhaustive match claim until variants are expressible.
- Latest source commits: lexer hardening `14ad953b193add7e1cf68d9a020d9edf85d99c61`; tests `6145de3ecf0ccf856b78e4ae5a2718671ccd0396`; workflow `61c2058517fd4facb244173dc1b5d6a0d9ade49f`; contract `35143c6b1b80604556a6517025808f5040b6e3cf`; grammar audit `d0edc20b49df0cab6f7a815b3b33b3db5681b419`.
- No Rust/Zig parity, parser, FEX lowerer, fuzzing or performance benchmark yet. No production code or main branch changed.

## Compiler-slice decision register and CI investigation (2026-12-20)

- Added `research/AIFL/AIFL_COMPILER_SLICE_PROFILE_0.1.md` (commit `18b991c4f41d3dd93833e53c5bb87cae282544c0`).
- The profile is provisional, not a frozen standard. It recommends: one final expression per function body; signed integer literals with checked I32/I64 boundary handling; explicit `manual_only` cancellation preservation; a closed compiler-installed builtin signature registry rather than arbitrary imports; reject task-output bindings for FEX 0.1; reject any resource bound that cannot be represented or enforced; defer map/fold/filter until syntax and fuel semantics exist; restrict exhaustive match to closed compiler-known variants; context-sensitive brace parsing; and one stable diagnostic registry.
- The first vertical slice is intentionally limited to lexer → parser → immutable AST → name/type/effect/bound/graph checks → lossless FEX 0.1 lowering → independent FEX validation. No runtime execution or production integration.
- Current branch head before this document: `0bc583833e4bae080c041b28985cbb5054d11766`; PR #62 remains Draft/Open, base main `cab57830feacb90ecf2b1cfc48cb7489bab172b1`. No merge.
- GitHub Actions workflow `AIFL Research Prototype` is active. Push run #11 (`50621223693`) on `0bc5838` completed with failure. The job log endpoint returned a storage 404, so the exact failing step is unknown; no root cause is asserted. A rerun of failed jobs was accepted and queued, not yet verified.
- Exact checked-in lexer currently has 14 unittest methods. Source review confirms the lexer recognizes both `->` and `=>`, and the recent precise-surrogate test uses a string source with a surrogate after a multibyte scalar. The current failed workflow must be diagnosed from a fresh run; mirrored local tests are not a substitute.
- Existing AIFL↔FEX audit also identifies that AIFL task-output references and several resource budgets cannot be lowered losslessly to FEX 0.1. The profile explicitly makes the lowerer reject those cases instead of silently weakening semantics.
- No parser has been implemented. No language/runtime selection, production code, SQL schema or main-branch change.


## AIFL conformance corpus static audit (2026-12-20)

- Added `research/AIFL/AIFL_CONFORMANCE_CORPUS_GAP_AUDIT_0.1.md` (commit `1e86577bf83f33d44f125736c5be352f8ed712bb`).
- Static review found that `pure-calls-effectful` currently references an undeclared builtin and would fail name resolution before effect checking; the non-ASCII identifier fixture expects a parse code while the lexer emits a lexical code; and the accepted task fixture includes input/output byte limits and fuel whose enforcement must be justified by an immutable trusted descriptor or rejected by FEX 0.1 lowering.
- Other missing coverage: typed task-output binding rejection for FEX 0.1, empty/multiple function body expressions, signed I32/I64 boundaries, `manual_only` cancellation, duplicate record fields, brace ambiguity, task-inside-function and exact diagnostic spans.
- The corpus needs explicit phase/target-FEX/trusted-profile metadata, expected AST or canonical FEX bytes, and exact diagnostics. Parser-only acceptance parity is not semantic or lowering parity.
- This is static review only; the corpus has not been executed by a parser or semantic compiler. No parser/runtime/production code was added.
- The AIFL workflow is active but the last observed push run #11 on head `0bc583833e4bae080c041b28985cbb5054d11766` failed. A failed-job rerun was accepted; its result was not yet observed. Job logs could not be retrieved (GitHub log storage returned 404), so the failure cause remains unknown. Later document commits have not yet produced a visible run in the commit-specific lookup.


### AIFL workflow rerun result — attempt 2 (2026-12-20)

- Rerun attempt 2 of workflow run #50621223693 also completed with failure. Job ID: `156199360668`.
- GitHub reports the job completed in approximately six seconds, with `runner_id=0`, empty runner name and no recorded steps. The steps endpoint returns an empty list; the job-log download endpoint returns `BlobNotFound` (404).
- This points to a runner/job startup failure before any workflow step, not evidence of a lexer test failure. Exact infrastructure cause remains unknown; do not mark the lexer tests as failed or passed from this run.
- AIFL workflow is active but no usable runner execution evidence exists yet. The workflow should be checked against repository Actions runner/billing/availability settings or moved temporarily into an already-proven workflow after confirming isolation. Do not repeatedly rerun without a runner-startup diagnosis.


## AIFL grammar alignment and lexer implementation checkpoint (2026-12-20)

- Updated the provisional EBNF to align with the compiler-slice profile: function blocks are local lets followed by exactly one result expression; signed integer literal syntax is explicit; budgets/bounds remain unsigned; `manual_only` is a distinct cancellation mode; Option/Result matching is limited to compiler-known closed constructors; task-output binding remains non-lowerable to FEX 0.1.
- Updated AST/diagnostic contract: lexical `AIFL_LEX_*` codes are now phase-owned by the lexer and are not rewritten as parser errors; added `AIFL_TYPE_INTEGER_RANGE`; block contract uses `local_let_decl`.
- Updated lexer contract and prototype to tokenize `-` as a separate symbol. Added a lexer test asserting `-1` yields a minus token plus integer token. The parser must still combine them; no parser exists yet.
- Updated core semantics to label map/fold/filter as deferred, clarify that task-output references are reserved semantics and rejected by FEX 0.1 lowering, and state that unenforceable input/output/fuel bounds cannot be silently discarded.
- Updated AIFL corpus: 25 unique cases (4 proposed accept, 21 proposed reject), 2 harness generators, no duplicate IDs or missing reject diagnostics. Added I32/I64 minimum literal, negative-zero, overflow and underflow fixtures; corrected non-ASCII identifier expected phase/code to `AIFL_LEX_CHAR`; effectful-call fixture now carries an explicit immutable test builtin registry; the accepted task fixture no longer assumes FEX 0.1 supports input/output/fuel budget fields. These are JSON structural checks only; no AIFL parser/semantic compiler has executed them.
- CI diagnosis: AIFL workflow run #50621976624 on commit `e8e2a92db154f735e784976012d54c8b10ba96ab` failed with job `steps=null`; the log endpoint returned 404 BlobNotFound. This is consistent with the earlier runner startup/logging failures and does not establish a lexer test failure. The run is not a pass.
- To use a proven project validation path, added exact AIFL lexer `py_compile` and unittest commands to `.github/workflows/upkb-validation.yml`, which is triggered by the UPKB journal changes already present in this PR. A duplicate AIFL step was removed from the FEX workflow to avoid running the same tests twice. The newly modified UPKB workflow has not yet been observed completing on the current head.
- Latest commits for this checkpoint: grammar `82a01d0c2e4f71d504c77014cf07fe1e8c4d96f1`; AST/diagnostics `e887579be03d4b034431cde6002651872bbfd198`; lexer contract `80c7928fe63ea2d307fe255d9443e8fff138f4e6`; corpus `0626c101a72eea45b9e24bc43c467f95d637f40f`; lexer code `8e64ea8e1dbd765fb932b13145660a6f49db020e`; lexer test `e8e2a92db154f735e784976012d54c8b10ba96ab`; UPKB workflow `6efbc8e78a1d1b86a2d63a3576eac1c440f8a0f5`; FEX workflow cleanup `952a0819b55121d953a01799d2b2fdb1343b6adf`.
- No parser, compiler, native runtime or benchmark implementation has been added. No production code, SQL schema, PR #60/#61 or main branch was modified.


## AIFL parser prototype checkpoint (2026-12-20)

- Added `research/AIFL/prototype/python/aifl_parser.py`: bounded recursive-descent syntax parser over the checked-in lexer. It returns immutable Program/Node structures with UTF-8 byte spans; supports program header, inputs, top-level lets, pure function declarations, typed parameters/return types, effect rows, local lets + exactly one final body expression, literals, signed integer literals, names, named calls, field access, immutable records/lists, let-expressions, match syntax, task declarations, budgets, retry/cancel and optional evidence clause.
- Parser limits: nesting defaults to 64 and can only be tightened; AST node count defaults to 100,000 and can only be tightened. It does not resolve names/types/effects/graphs, load trusted profiles, authorize capabilities, lower FEX or execute.
- Parser rejects unknown effect names, malformed task budget field names, leading-zero integer literals, negative zero, non-adjacent minus and unsupported cancellation modes. Integer width checking remains semantic-analysis work, not parser work.
- Added `test_aifl_parser.py` with 18 unittest cases for minimal programs, local lets, records/lists/calls/field access, task syntax, match syntax, I32/I64 minimum literal parsing, negative zero, minus adjacency, leading zeros, invalid function blocks, unknown effects/budget fields, manual-only cancellation, nesting limits, trailing tokens, hard limits and UTF-8 spans.
- Corrected grammar: retry/cancellation counters now use `unsigned_integer`; removed duplicate `AIFL_PARSE_DEPTH_LIMIT` entry in AST diagnostic contract.
- CI wiring: UPKB validation workflow now compiles and runs both exact lexer and parser test modules. The journal change in this commit is intended to trigger its pull-request path filter. The dedicated AIFL workflow still reports jobs with no recorded steps and 404 logs; this is not source-level test evidence. Await a real UPKB validation run before calling tests passed.
- Parser is a first syntax prototype only. The AST representation currently uses a closed generic immutable Node(kind, fields, span) plus Program rather than one Python dataclass per AST variant; this is a deliberate compact prototype seam but must be reconciled with the AST contract before freezing or porting.
- Known follow-up: parser and grammar still need a strict fixture-by-fixture audit; AST shape goldens and exact diagnostic byte spans are not yet in corpus. Semantic/name/type/effect/bound/graph validation and FEX lowering do not exist.
- No production code, runtime, database schema, PR #60/#61 or main branch changes.


### Parser hardening and corpus linkage (2026-12-20)

- Parser result now includes SHA-256 of exact source bytes and a parser version string. The parser enforces a 19-decimal-digit magnitude ceiling before host integer conversion to avoid unbounded/host-limit-dependent decimal conversion; 19-digit signed-range checks remain semantic analysis.
- Added a distinct `AIFL_PARSE_NODE_LIMIT` diagnostic; nesting and AST node exhaustion are no longer conflated.
- Match integer patterns are represented as Pattern nodes rather than expression Literal nodes. Empty task budget blocks are rejected. Budget keys and effect names are closed to the 0.1 grammar set. Minus must be byte-adjacent to the following integer.
- Added a corpus-link test that sends every concrete source fixture through the parser and expects syntax acceptance except for explicitly lexical/parse-invalid cases. Harness-only generated cases remain materialized separately and are not passed as JSON objects to the compiler.
- Added a node-limit regression test. Corrected the oversized-source corpus diagnostic to `AIFL_LEX_SOURCE_LIMIT`, matching the lexer phase.
- Both the dedicated AIFL workflow and the UPKB validation workflow now include py_compile + unittest discovery for lexer and parser. No successful run is yet recorded for these newly added parser tests.
- Important implementation caveat: parser is a syntax-only reference prototype; it does not yet enforce signed I32/I64 ranges, symbol uniqueness, name resolution, type correctness, effect compatibility, exhaustive matches, task DAG validity, capability profile trust, resource ceilings or FEX lowerability. Those are separate compiler phases and must not be inferred from parse success.


## AIFL bounded parser implementation and audit — 2026-12-20

- Added research-only recursive-descent parser `research/AIFL/prototype/python/aifl_parser.py` over the existing lexer. It supports program/version header, inputs, top-level lets, functions, tasks, generic/record types, effect rows, local lets plus one final function result, literals, names, named calls, field access, records, lists, let-expressions, match expressions/patterns, finite budgets, retries, cancellation and evidence clauses.
- Parser output is immutable `Program` plus closed `Node(kind, ordered_fields, span)`; `ParseSuccess` includes SHA-256 of exact source bytes and parser version. This is a provisional Python representation, not yet the cross-language AST wire format.
- Default ceilings: 64 parser nesting levels, 100,000 AST nodes, and existing lexer limits (1 MiB source / 100,000 tokens). Callers may tighten but cannot raise protocol ceilings. Decimal integer magnitude is capped at 19 digits before host conversion; exact I32/I64 range checks remain semantic-analysis responsibilities.
- Added parser tests, including a syntax pass over every concrete source in the AIFL corpus, task syntax, local lets, record/list/call/field expressions, match constructors, boolean/none patterns, negative integer minima, negative zero, leading zero, minus adjacency, invalid effects/budget fields, parser limits and UTF-8 spans.
- Follow-up parser correction preserves boolean pattern payloads as actual booleans rather than null; regression test added.
- Corrected AST/diagnostic contract to acknowledge the prototype, document the provisional generic Node representation and add `AIFL_PARSE_NODE_LIMIT` ownership. Syntax success is explicitly not semantic compile or FEX lowering.
- CI workflow `.github/workflows/upkb-validation.yml` now runs exact lexer and parser py_compile + unittest discovery in the same job as UPKB validation. The workflow path filter includes `UPKB/**`, and this journal update is intended to trigger a PR run.
- GitHub Actions status remains unverified at this checkpoint. The dedicated AIFL workflow has repeatedly failed before job steps were recorded (steps=null / runner_id 0 / log retrieval 404); this is runner-startup evidence, not a parser test failure. No successful UPKB run for the latest parser head has yet been confirmed.
- Static review found and fixed parser/contract drift: duplicate diagnostic listing, unsigned retry/cancellation counters, parser node-limit code, and boolean match payload. More semantic and corpus alignment work remains.
- Known parser boundaries: no symbol/type/effect/bound/graph semantic analysis; no duplicate-name/record-field enforcement; no exhaustive-match proof; no FEX lowering; no capability loading or execution. Task-output binding and non-FEX-0.1 budget representation must remain rejected by the future lowerer.
- No Rust/Zig parser port, no language decision, no size/performance benchmark. Do not treat AIFL as ready for Factory authoring or execution.
- Research branch only; main and PR #60/#61 unchanged.


## AIFL AST shape alignment follow-up — 2026-12-20

- Compared parser output against the AST contract and found match arms were represented as raw (pattern, expression) tuples although the contract requires explicit MatchArm nodes.
- Changed parser output to immutable Node(kind="MatchArm", fields=(pattern, expression), span=...); updated match tests to assert the explicit node and boolean/none pattern payloads.
- Boolean match patterns now preserve actual True/False payloads; none patterns retain None.
- AST contract sections now distinguish parser prototype status, lexical/parse diagnostic ownership and the provisional generic Node representation.
- UPKB validation workflow now explicitly includes the research branch in its push filter and runs exact lexer + parser tests. Run 50623027068 for the preceding head failed before steps were recorded; job 156204725152 had steps=null, and log download returned BlobNotFound. This is runner-startup/log evidence, not a Python test result.
- The latest MatchArm changes still require a real test execution. Do not mark the parser verified until UPKB job steps complete successfully or the exact source/tests are executed in a controlled local environment.


## AIFL parser static audit and AST budget correction — 2026-12-20

- Performed a source-level review of the current recursive-descent parser, parser tests, EBNF, lexer contract and AST/diagnostic contract. The parser covers the current grammar's declaration/expression families; match arms are explicit nodes, and bool/none pattern payloads preserve their values.
- Found one concrete accounting gap: the parser's maximum AST-node count counted every generic Node but omitted the Program root. Corrected `aifl_parser.py` so Program consumes one node from the same budget; added a regression test that an empty Program fits a budget of one and a Program with declarations does not. Commits: parser `2e94ef318af463130f35adfa917c910228c8856d`; test `c52487103a6e96341f694189681aa25d9d377f52`.
- Contract alignment remains provisional: AST contract uses conceptual variant field names (for example InputDecl type/optional_bound and Literal kind/value), while the compact Python representation uses generic Node plus fields such as declared_type/bound/literal_kind. Before Rust/Zig ports, define a canonical language-neutral AST encoding and an explicit adapter mapping; do not treat Python dataclass layout as the wire contract. The parser also currently raises ParseError rather than returning a ParseFailure record, so the public compiler API needs a deliberate result-envelope decision.
- Static audit confirms syntax-only behavior: duplicate names/record fields, symbol/type/effect/bound/graph checks, exhaustiveness, trusted capability resolution and FEX lowering remain outside this parser. The grammar's context-sensitive keywords and reserved-literal policy should be made explicit in the conformance contract before the grammar is frozen.
- CI: UPKB validation run `50623140271` on prior head `96fde4c4fc0d791d284a855868125f37c14d1993` completed as failure, but its only job `156205086387` has `steps=null`; the log download returned BlobNotFound/404. This provides no Python test result and is consistent with the previously observed job-startup/logging failure. The run predates the Program-root correction. No test pass is claimed; a fresh run on the latest head must be inspected for actual steps.
- No semantic analyzer, FEX lowerer, Rust/Zig port or benchmark added. Research branch only; main, production executor, SQL schema and PR #60/#61 unchanged.
