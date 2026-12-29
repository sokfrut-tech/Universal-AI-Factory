# BrowserToolset local conformance prototype — 0.1

Status: MODEL-LEVEL TEST HARNESS / NOT AN SDK DRIVER / NOT A BROWSER TEST.

## Run

Run all three model suites:

```bash
python -m unittest discover -s research/SKYDIVE/prototype/python -p 'test_*.py' -v
```

The read/cancellation suite can also be run alone:

```bash
python -m unittest discover -s research/SKYDIVE/prototype/python -p 'test_browser_toolset_conformance.py' -v
```

## Scope

- 20 deterministic tests map one-to-one to READ-001..008 and CANCEL-001..012.
- 15 file-effect receipt cases cover the pinned v3.76.1 result shape, valid/invalid status-effect pairs, strict fields/version, independent cleanup, and separation from later business actions.
- 17 host-grant cases cover task/owner/direction binding, exact file digest, size, expiry, revocation, separate approval, atomic one-use consumption and no reuse after an uncertain dispatched effect.
- Tests load expected classifications and case metadata from canonical JSON corpora rather than maintaining a second hard-coded classification table.
- Read tests use an in-memory synthetic page with session ownership, origin checks, document generations, bounded state projection and stale-reference rejection.
- Cancellation tests use an in-memory action ledger, a fake authoritative system-of-record, resource holds and fencing checks.
- File receipt tests use a pure host-side validator model. They do not import the upstream SDK validator.
- The model distinguishes transfer status, effect certainty, cleanup state and subsequent business-action verification.

## Important limits

These prototypes do not import or execute the OpenAI SDK, Playwright, a browser, a network provider, SQLite, OS process supervision or a real cancellation primitive. Their in-memory state is not crash-durable. The recovery case models the decision after a missing receipt; it does not simulate an OS crash or power loss.

Passing tests demonstrate only that these synthetic models enforce their encoded invariants. They do not certify a future adapter or upstream SDK. The JSON corpora are the normative specifications; Python harnesses are executable interpretations, not independent second implementations of the oracle.

The file-grant authorization model can also be run alone:

```bash
python -m unittest discover -s research/SKYDIVE/prototype/python -p 'test_browser_file_grant_authorization.py' -v
```

The 17 file-grant cases are a proposed host-side policy model. The corpus status is MODEL_TESTED_NOT_SDK_OR_PRODUCTION_VERIFIED because its Python interpretation has passed repository CI. They are not part of the OpenAI SDK contract and do not implement durable authorization. The in-memory lock only demonstrates atomic one-use behavior within one process; a production host would need a durable transactional compare-and-set or equivalent cross-process primitive.
