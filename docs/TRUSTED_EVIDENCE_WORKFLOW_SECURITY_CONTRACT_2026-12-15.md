# Trusted Evidence Observer Workflow — static security contract

Status: default-branch observer workflow guard; read-only policy.

## Protected workflow properties

UPKB/tools/validate_trusted_evidence_workflow.py statically checks .github/workflows/trusted-evidence-collector.yml. The contract requires:

- exactly two reviewed source workflow names and completed-event triggering;
- top-level permissions limited to actions: read and contents: read;
- no pull_request_target, write permissions, id-token permission, or non-GITHUB_TOKEN secret reference;
- three named jobs (collect, verify, context) on separate ubuntu-latest runners with bounded timeouts;
- one default-branch checkout per job with persisted Git credentials disabled;
- collect accepts only successful same-repository source runs and maps each reviewed source workflow to its exact required job;
- verify depends on successful collection; context depends on successful verification and runs only for pull-request source events;
- each job emits one bounded UAI_JSON_LOG_V1 receipt into its own plain-text job log;
- source report files are emitted as UAI_JUNIT_LOG_V1 markers in the required source CI job's plain-text log;
- no actions/upload-artifact or actions/download-artifact usage anywhere in the trusted observer.

## Source JUnit report contract

Source CI uses UPKB/tools/run_unittest_report.py for unittest suites and pytest's JUnit output for Event Intelligence E0. UPKB/tools/emit_junit_logs.py emits bounded gzip/Base64 marker chunks into the source job's plain-text log.

The independent verifier downloads the required source job's plain-text log through the read-only GitHub Actions API. It reconstructs the reviewed report set, validates contiguous chunks, SHA-256 and exact byte length, then parses JUnit in memory. It rejects missing/extra markers, malformed chunk sequences, invalid Base64/gzip, DTD/entity declarations, malformed XML, inconsistent counters, duplicate testcase identities, failures/errors/skips and counts below reviewed minima.

Required report sets:
- validate: upkb-contract-tests.xml (minimum 100 tests) and worker-contract-tests.xml (minimum 5).
- core-tests: factory-core-tests.xml (minimum 50), event-intelligence-e0.xml (minimum 10), and upkb-contract-tests.xml (minimum 100).

## Receipt flow without Actions artifact storage

The three observer jobs exchange receipts only through their own plain-text logs:
1. collect writes collector evidence JSON to the collect job log.
2. verify reads that payload from the collect job log, independently rechecks source API and JUnit logs, then writes the verifier result to the verify job log.
3. context reads both prior job logs, reruns the verifier against fresh data, constructs the Task Evidence v2 context and writes it to the context job log.
4. The opt-in Task Ledger v2 coordinator retrieves the context JSON from the context job's plain-text log through the read-only Actions API, then rebuilds the context again before using it.

No Actions artifacts are uploaded or downloaded in this flow. It therefore does not consume repository/account Actions artifact storage quota. GitHub Actions job logs remain subject to GitHub's own retention and access controls.

## Why context is PR-only

Collector/verifier metadata can be recorded for other source events such as push. Task Evidence v2 requires an explicit PR base SHA as well as source and checked-out SHAs. A push event does not provide the same base binding. Rather than guessing a parent commit, the context stage is skipped for non-PR events.

## Limits

This is a static text-policy validator, not a full YAML parser or supply-chain attestation. It protects reviewed invariants but does not prove workflow execution integrity.

Third-party actions still used by the observer are pinned to immutable commits:
- actions/checkout v7.0.1 — 3d3c42e5aac5ba805825da76410c181273ba90b1.
- actions/setup-python v7.1.0 — 6d4fd22b20465ccc0f7354476588e8df7c9ca0e0.

The validator checks these exact SHAs and occurrence counts, rejecting floating tags, altered hashes and unreviewed actions.

Semantic trust limit: JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED. Rechecking a report's bytes, structure and counters does not prove that the underlying test code is correct, complete or resistant to deliberate manipulation. GitHub runner IDs also remain platform-reported, not cryptographically attested.
