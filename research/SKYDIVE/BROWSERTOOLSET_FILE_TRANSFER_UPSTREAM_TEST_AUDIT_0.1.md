# OpenAI BrowserToolset file-transfer upstream test audit — v3.76.1

**Date:** 2026-12-26  
**Status:** STATIC_TEST_SOURCE_AUDIT / NOT_EXECUTED_LOCALLY  
**Pinned release:** `openai/openai-python@v3.76.1`

## Sources pinned

- Implementation: `src/openai/lib/browser.py`, blob `6b7688938b7c5d94196f21511296ca21889955ab`.
- Dedicated tests: `tests/lib/test_browser_files.py`, blob `1a4b2fb42f31866847d475096e9421381be56f6f`.
- User-facing contract: `docs/browser.md` at tag `v3.76.1`.

## Upstream test coverage found

The dedicated test file contains six test functions, parametrized across synchronous and asynchronous toolsets where applicable:

| Test | What source asserts | Factory relevance |
|---|---|---|
| `test_file_members_need_explicit_selection_and_consent` | Upload/download are disabled unless explicitly selected; selected file members require a confirm callback; refusal does not invoke the driver. | Keep file methods outside default member sets and require separate approval. |
| `test_invalid_file_grants_do_not_reach_handler` | Missing/empty grant, non-string grant, grant over 256 UTF-8 bytes, invalid Unicode surrogate, or extra path argument is rejected before driver handler invocation. | Treat grant as opaque caller-issued ID, never as a path/URL. |
| `test_terminal_file_outcome_is_snapshotted` | All five valid status/effect pairs pass; the returned receipt is copied before final state; later mutation of the driver's original dict does not change the result; only status=completed sets ok=true; cancellation predicate is forwarded. | Persist an immutable receipt; keep cleanup separate from transfer status; preserve effect uncertainty. |
| `test_invalid_file_result_stops_before_final_state` | None/string/empty result, bool version, invalid status/pair/cleanup or extra path field is rejected; final state is not read after invalid result. | Fail closed on malformed receipts; do not attach state as if the operation had a valid terminal result. |
| `test_file_result_hides_errors_from_driver_keys` | Exceptions raised while comparing hostile string-subclass keys are converted to a generic file-result error. | Do not leak driver-supplied key material or raw exception text. |
| `test_file_result_rejects_key_aliases_with_private_serialized_text` | A string-subclass key alias is rejected and the generic error is preserved. | Treat driver result dictionaries as untrusted structured data; exact key/type checks matter. |

## Important boundary: SDK validation versus host grant authorization

The upstream tests establish syntax and toolset policy checks. They do **not** prove that a grant is actually:
- owned by the current task/user;
- unexpired;
- unused and atomically consumed once;
- bound to the exact file identity and allowed direction;
- within application-specific size/type policy;
- approved by the file owner in a separate approval step.

Those checks remain the trusted host application's responsibility. A syntactically valid `grant_id` is not proof of authorization.

Likewise, a valid terminal `BrowserFileOutcome` is a driver-supplied receipt shape, not independent proof from the file system or remote business system. Unknown effect remains reconcile-required. A completed transfer does not verify a later submit/import/business action.

## Comparison with Factory's 15-case model

The Factory model covers the closed five-pair status/effect union, exact field set, version and cleanup validation, bool-as-version rejection, cleanup/effect separation, uncertain outcomes and separation from a later business action.

The upstream test audit adds implementation-level expectations that the current host model does not execute: explicit member selection/consent, grant argument validation before dispatch, result snapshotting around final state, validation-before-final-state ordering, and safe generic error behavior. These are candidates for a future adapter-level suite after the exact SDK package is obtainable; do not represent them as covered by the current 15-case model.

## Verification boundary

- Performed: fetched exact v3.76.1 source and dedicated upstream test file; recorded blob SHAs; statically mapped each test function and its assertions.
- Not performed: execution of upstream pytest tests, installation/import of the SDK, real upload/download, Playwright/browser, API request, API key, personal profile or external provider.
- The Factory model CI success does not imply the upstream tests were executed.
