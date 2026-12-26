# BrowserToolset file-transfer outcomes and cancellation contract — 2026-12-26

**Status:** RESEARCH_ONLY / PINNED_SOURCE_REVIEW / NOT_RUNTIME_VERIFIED  
**Upstream:** `openai/openai-python@v3.76.1`

## Finding 1 — File transfer has a typed effect receipt

The exact v3.76.1 source `src/openai/lib/browser.py` (blob `6b7688938b7c5d94196f21511296ca21889955ab`) defines `BrowserFileOutcome` as a closed tagged union:

| status | effect | meaning |
|---|---|---|
| `completed` | `completed` | file operation completed |
| `refused` | `none` | no file effect |
| `unknown` | `unknown` | effect cannot be determined |
| `interrupted` | `none` | interrupted, no effect |
| `interrupted` | `unknown` | interrupted, effect uncertain |

Every result also has `version: 1` and `cleanup: not_started | pending | completed`.

The validator accepts exactly the four keys `version/status/effect/cleanup`, requires exact types and version 1, and rejects all other status/effect combinations. It snapshots the result before the final cancellation check.

Both `upload_file` and `download_file` are opt-in methods, not defaults. They accept only a caller-issued `grant_id`; the SDK description requires a task-scoped grant and separate file approval. The driver/application owns grant issuance, expiry, one-time use, ownership checks, file size limits and cleanup.

Important limitation explicitly documented by OpenAI: a terminal file-transfer result does not prove a later form submission or business action succeeded. A completed file download, for example, is not a receipt for a subsequent upload/import/submit workflow.

## Finding 2 — Cancellation remains cooperative and does not undo effects

Current official driver documentation says:
- Python driver methods can accept the `cancelled` keyword; check it during long operations.
- The SDK cannot force an arbitrary driver method to stop or undo an effect.
- `close()` refuses new work, but `draining` means an earlier call may still have effects; await the original execute before closing or handing off the driver.
- An SDK HTTP retry does not retry a driver action.
- Stop between operations is distinct from interrupting an in-progress driver call.

Official docs: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers

## Finding 3 — Documentation says keyword-only; implementation accepts two kinds

The v3.76.1 `_tool_lifecycle.py` source blob `021a81c55aebf4e830baeba778730234175ed045` shows `invoke()` forwards `cancelled` if `inspect.signature()` finds a parameter named `cancelled` of kind `KEYWORD_ONLY` **or** `POSITIONAL_OR_KEYWORD`, and the parameter was not already bound by positional args. Signature introspection failure omits the predicate. Positional-only is not injected.

The official docs recommend an optional keyword-only `cancelled` parameter. Factory should follow the stricter documented contract (keyword-only) and preserve decorator metadata/signatures. Do not rely on the broader implementation behavior as a stable promise.

## Factory / UPKB design implications

This is a useful narrow pattern for file I/O and controlled external effects, not a generic exactly-once protocol.

Recommended mapping to Factory effect ledger:
- preserve the exact terminal tuple `status/effect/cleanup` as separate dimensions;
- keep task-scoped grant identity, owner, expiry, one-time consumption and approval evidence in host policy;
- treat `unknown` and `interrupted + unknown` as reconcile-required, not retryable;
- do not collapse cleanup completion into effect completion;
- require a separate postcondition/receipt for any subsequent business action;
- keep remote effect terminality distinct from local browser/worker quiescence.

Suggested conformance additions (DESIGNED / NOT EXECUTED):
1. Accept each of the five valid status/effect pairs and reject invalid pairs.
2. Reject unknown extra/missing fields, bool-as-version, wrong version and invalid cleanup.
3. Preserve `interrupted + unknown` as uncertain effect even if cleanup later completes.
4. Ensure `completed + completed + cleanup=pending` is not misread as completed cleanup.
5. Ensure completed download does not mark a subsequent business submit as successful.
6. Reject reused, expired, wrong-owner or wrong-task grants before file I/O.
7. On cancellation after a transfer may have begun, persist an unknown/interrupted receipt and reconcile before retry.

## Verification boundary

- Exact v3.76.1 source fetched from official GitHub tag; blob hashes recorded above.
- Current official API driver guide reviewed for cancellation, grant and effect-result semantics.
- No SDK package installed/imported; no test or browser run; no file upload/download; no API key or live API request.
- No Factory production code, SQL schema, runtime dependency, workflow or main branch changed.


## Model-level conformance extension — 2026-12-26

Added a research-only machine-readable corpus and pure host-side model:
- `research/SKYDIVE/BROWSERTOOLSET_FILE_EFFECT_CONFORMANCE_CORPUS_0.1.json` — 15 cases, FILE-001..FILE-015.
- `research/SKYDIVE/prototype/python/browser_file_outcome_conformance.py` — strict shape/pair/version/cleanup validator model and separate business-action classification.
- `research/SKYDIVE/prototype/python/test_browser_file_outcome_conformance.py` — corpus-driven tests.

Coverage includes all five valid status/effect pairs; invalid pair rejection; exact field set; missing/extra fields; bool-as-version rejection; unsupported version; cleanup enum validation; completed transfer with pending cleanup; interrupted/unknown effect with cleanup completed; and the requirement for independent evidence before marking a later business action successful.

The model is deliberately not copied from/importing the SDK implementation. It is an executable host-policy interpretation of the pinned source contract. It does not test the actual SDK validator, upload/download driver, grant lifecycle, browser, or external business system. Status before CI: ADDED / NOT YET EXECUTED.
