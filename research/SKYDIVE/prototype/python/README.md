# BrowserToolset local conformance prototype — 0.1

Status: MODEL-LEVEL TEST HARNESS / NOT AN SDK DRIVER / NOT A BROWSER TEST.

## Run

```bash
python -m unittest discover -s research/SKYDIVE/prototype/python -p 'test_browser_toolset_conformance.py' -v
```

## Scope

- 20 deterministic tests map one-to-one to READ-001..008 and CANCEL-001..012.
- The tests load expected classifications and case metadata from the canonical JSON corpus, rather than maintaining a second hard-coded classification table.
- Reads use an in-memory synthetic page with session ownership, origin checks, document generations, bounded state projection and stale-reference rejection.
- Cancellation uses an in-memory action ledger, a fake authoritative system-of-record, resource holds and fencing checks.
- The model distinguishes consent, dispatch, driver return, local quiescence and authoritative effect status.

## Important limits

This prototype does not import or execute the OpenAI SDK, Playwright, a browser, a network provider, SQLite, OS process supervision or a real cancellation primitive. Its in-memory state is not crash-durable. The recovery case models the decision after a missing receipt; it does not simulate an OS crash or power loss.

Passing tests demonstrate only that this synthetic model enforces its encoded invariants. They do not certify a future adapter or upstream SDK. The JSON corpus remains the normative specification; the Python harness is one executable interpretation, not an independent second implementation of the oracle.
