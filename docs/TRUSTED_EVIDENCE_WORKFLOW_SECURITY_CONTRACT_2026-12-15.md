# Trusted Evidence Observer Workflow — static security contract

**Status:** default-branch observer workflow guard; read-only policy.

## Protected workflow properties

UPKB/tools/validate_trusted_evidence_workflow.py statically checks the workflow_run observer file. The contract requires:

- exactly two reviewed source workflow names and completed-event triggering;
- top-level permissions limited to actions: read and contents: read;
- no pull_request_target, write permissions, id-token permission, or non-GITHUB_TOKEN secret reference;
- three named jobs (collect, verify, context) using separate ubuntu-latest jobs with bounded timeouts;
- one default-branch checkout per job with persisted Git credentials disabled;
- collect only accepts successful same-repository source workflow runs and pins the required source job;
- verify depends on successful collection;
- context depends on successful verification and is restricted to pull_request source events because Task Evidence v2 needs source/base/checkout commit bindings;
- each observer job uploads its own small run-scoped JSON receipt; verify downloads the collector receipt and context builder consumes collector/verifier receipts from that observer run;
- no source-run head SHA checkout, dynamic eval/exec, source repository clone URL, workflow dispatch, PR merge, or arbitrary package requirements.

## Source JUnit report transport

The two source workflows no longer upload JUnit artifacts. Python unittest suites use UPKB/tools/run_unittest_report.py; pytest writes its standard JUnit file for Event Intelligence E0. UPKB/tools/emit_junit_logs.py compresses each approved report and emits bounded UAI_JUNIT_LOG_V1 chunks into the required source job's ordinary text log.

The independent verifier downloads only the exact required source job logs via the GitHub Actions REST API. It reconstructs the approved report set, verifies each SHA-256, exact byte size and chunk sequence, then parses JUnit in memory. It rejects missing/extra markers, malformed chunk sequences, invalid Base64/gzip, DTD/entity declarations, malformed XML, inconsistent counters, duplicate testcase identities, failures, errors, skips and counts below reviewed minima.

The required report sets are:
- validate: upkb-contract-tests.xml (minimum 100 tests) and worker-contract-tests.xml (minimum 5);
- core-tests: factory-core-tests.xml (minimum 50), event-intelligence-e0.xml (minimum 10), and upkb-contract-tests.xml (minimum 100).

Source CI no longer consumes Actions artifact storage for these JUnit summaries. The trusted observer still uses its own three small JSON artifacts for the collector, verifier and context receipts.

## Why context is PR-only

The collector and verifier can record GitHub metadata for other source events such as push. Task Evidence v2, however, requires an explicit PR base SHA as well as source and checked-out SHAs. A push event does not provide the same base binding. Rather than guessing a parent commit or reporting a false failure, the context stage is skipped for non-PR events. Collector/verifier metadata remains available.

## Limits

This is a static text-policy validator rather than a full YAML parser or GitHub Actions policy engine. It guards reviewed invariants and is not proof of action supply-chain integrity.

The trusted observer's third-party actions are pinned to immutable commits verified from the official release tags and their resolved commit objects:
- actions/checkout v7.0.1 — 3d3c42e5aac5ba805825da76410c181273ba90b1
- actions/setup-python v7.1.0 — 6d4fd22b20465ccc0f7354476588e8df7c9ca0e0
- actions/upload-artifact v7.0.2 — cf430e030ddbb5b0abf93d22962f4752f3646cd9
- actions/download-artifact v8.0.2 — 9000827ccba6bdab643e8b6fd33ac0654aef8333

The static validator requires these exact commit SHAs and exact action occurrence counts, rejecting major tags, release tags that move, altered SHA values and unreviewed actions. The selected releases use Node 24 and the upload/download action releases both depend on the compatible actions/artifact 6.x client line.

**Semantic trust limit:** a valid JUnit summary is stronger than a green workflow conclusion alone, but it does not prove that the underlying test code is correct, complete or resistant to deliberate manipulation. The PR under test can alter tests and report generation. The result is JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED, not a cryptographic test attestation.
