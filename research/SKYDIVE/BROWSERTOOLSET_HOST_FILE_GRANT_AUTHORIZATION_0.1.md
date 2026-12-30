# BrowserToolset host-side file grant authorization model — 0.1

**Date:** 2026-12-26  
**Status:** RESEARCH_ONLY / SYNTHETIC_MODEL / NOT_PRODUCTION_AUTHORIZATION  
**SDK reference:** `openai/openai-python@v3.76.1`

## Why this model exists

The pinned SDK's BrowserToolset file methods accept a caller-issued `grant_id` and require explicit member selection plus a confirmation callback. The SDK validates argument shape and file-outcome shape. It does not own the application's grant registry, user/task authorization, file identity policy, expiry, one-time consumption or durable revocation.

This model turns those host obligations into executable, deliberately narrow requirements. It is not a claim that OpenAI mandates this exact grant design; it is a candidate Factory policy to review before any adapter implementation.

## Proposed grant binding

A grant is bound to:
- one opaque grant identifier;
- one owner/user;
- one task/session;
- one direction (`upload` or `download`);
- one exact file identity represented in this model by SHA-256 digest;
- one maximum byte count;
- one exclusive expiry time;
- revocation and one-use consumption state.

A separate approval is bound to the same owner, grant identifier, direction and file digest. A syntactically valid SDK `grant_id` is not proof that any of these conditions hold.

## Authorization order

The model checks owner, task, direction, revocation, expiry, prior consumption, exact file identity, byte count and separate approval before changing the grant to consumed. Expiry is exclusive: `now >= expires_at` is expired.

The checks and one-use transition execute under one in-process lock. The test corpus includes a two-thread race and requires exactly one successful consume. A denied attempt does not consume the grant.

After authorization succeeds and dispatch is allowed to begin, an uncertain transfer outcome does not restore the grant. The same grant cannot be reused; the host must reconcile the effect and issue a new separately authorized grant if a retry is proven safe.

## Corpus and model

- `research/SKYDIVE/BROWSERTOOLSET_FILE_GRANT_AUTHORIZATION_CORPUS_0.1.json`: 17 cases, GRANT-001..GRANT-017.
- `research/SKYDIVE/prototype/python/browser_file_grant_authorization.py`: pure in-memory reference model.
- `research/SKYDIVE/prototype/python/test_browser_file_grant_authorization.py`: corpus-driven tests plus atomic-consume race and denied-request non-consumption tests.

Coverage includes wrong owner/task/direction, expiry boundary, revocation, already-consumed grant, file digest mismatch, oversized file, missing or mismatched approval, post-dispatch unknown outcome/no reuse, wrong approval direction, boolean size and negative size.

## Verification

UPKB validation workflow run `52005114902` completed SUCCESS on HEAD `ca4e47a70b6b29b45be6754f5d2c1247cd36a354`. All 29 workflow steps succeeded, including BrowserToolset synthetic conformance contracts. This run includes the 17-case grant model, the 15-case file receipt model and the existing 20-case read/cancellation model.

## Explicit limitations

- The lock only models atomicity inside one Python process. It is not durable across restart and does not provide cross-process or multi-host fencing.
- The model stores no actual file, path, MIME type, user credential, secret or network resource.
- A digest is only a placeholder identity primitive; a production implementation must define safe file acquisition, immutable content binding, race-free hashing and file ownership semantics.
- The model does not establish that the human approver is authentic; identity and consent capture belong to a trusted host.
- No OpenAI SDK package was installed or imported. No upstream pytest test, Playwright, browser, API request, real file transfer or external provider was used.
- Passing tests demonstrate only that this in-memory model enforces its encoded invariants. They do not prove a future production adapter or durable grant service.

## Next review gate

Before implementing any grant service, independently review: identity/ownership semantics, approval UX and audit evidence, atomic durable consumption, revocation races, file immutability and digest timing, maximum size and content policy, cancellation after dispatch, and recovery after process crash. Keep file methods disabled by default until those gates are satisfied.


## Verification status clarification and added edge case — 2026-12-29

The canonical corpus status is now `MODEL_TESTED_NOT_SDK_OR_PRODUCTION_VERIFIED`: the Python interpretation has passed repository CI, but neither the OpenAI SDK runtime nor a production authorization service has been exercised.

Added explicit cases GRANT-015..017 for approval-direction mismatch, boolean byte count (rejected because Python bool is an int subclass), and negative byte count. Strengthened the denied-request test: after a pre-dispatch file-identity mismatch leaves the grant unused, a valid request may consume it once, and the next attempt is rejected as already consumed.

The current CI runs listed above predate these latest status/test refinements. A fresh workflow run on the resulting HEAD is required before claiming the refined test set passes.

The README's grant corpus count is 17. The in-memory lock still proves only same-process serialization when callers share the same GrantStore instance; it is not a distributed atomicity guarantee.
