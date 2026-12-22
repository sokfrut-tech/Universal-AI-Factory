# BrowserToolset local conformance prototype — 0.1

Status: MODEL-LEVEL TEST HARNESS / NOT AN SDK DRIVER / NOT A BROWSER TEST.

## Run

```bash
python -m unittest discover -s research/SKYDIVE/prototype/python -p 'test_*.py' -v
```

## Scope

- 20 deterministic tests map one-to-one to READ-001..008 and CANCEL-001..012.
- Reads use a fake task-owned tab provider with explicit origin and document-generation checks.
- Cancellation uses an in-memory dispatch/effect ledger, fencing tokens, a fake authoritative fixture store, and a local active-call set.
- The model deliberately distinguishes local driver return, local quiescence, and authoritative effect outcome.

## Important limits

This prototype does not import or execute the OpenAI SDK, Playwright, a browser, a network provider, SQLite, OS process supervision, or a real cancellation primitive. Its in-memory state is not crash-durable. The “crash recovery” test models recovery from retained in-memory records, not an OS crash or power loss. Passing tests demonstrate only that this fake model enforces its encoded invariants; they do not certify a future adapter or the upstream SDK.

The corpus's human-readable expected outcomes remain the normative source. This test suite is a first executable interpretation, not yet an independent second implementation of the oracle.
