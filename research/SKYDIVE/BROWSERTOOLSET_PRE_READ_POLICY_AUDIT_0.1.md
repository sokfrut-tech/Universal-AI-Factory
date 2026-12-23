# BrowserToolset Pre-Read and Observation Budget Audit — 0.1

Date: 2026-12-22
Status: STATIC_SOURCE_REVIEW / DESIGN_ONLY / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED
Scope: Universal AI Factory research branch PR #63
Reviewed SDK source: `openai/openai-python/src/openai/lib/browser.py`, moving `main` snapshot, blob `6b7688938b7c5d94196f21511296ca21889955ab`.
Related: `BROWSERTOOLSET_ADAPTER_CONTRACT_0.1.md`; `BROWSERTOOLSET_SDK_COMPATIBILITY_MAP_0.1.md`.

## Executive result

No SDK defect is asserted. The source confirms that the Factory contract must enforce several privacy and freshness requirements in its own driver/coordinator; BrowserToolset callbacks and result validation do not provide those guarantees automatically.

## Finding A — pre-read approval has no current browser state

**Evidence:** Python `BrowserReadConfirmContext` supplies `state=None` and `phase="before_read"`. In the BrowserToolset dispatch path, `confirm_reads` is invoked before `driver.state()` is read. The callback therefore cannot bind a read approval to the current tab's origin, document generation, or current page state using its context.

**Required Factory control:** Before any page text, structured controls, screenshot, or other private observation is returned, the driver/host must independently verify:
- session, task, attempt and fencing identity;
- explicit tab ownership and current tab/document generation;
- canonical origin against the immutable profile;
- data-class and disclosure policy for that origin/page;
- observation byte, element, text and time budgets.

Do not rely on `confirm_reads` alone as an origin or data-disclosure gate. The host-side driver gate must fail closed even when the SDK read callback returns true.

**Conformance cases to add:**
1. A read from a disallowed origin is denied before page content is fetched or returned.
2. A session-owned tab navigated to a disallowed origin is denied even if an earlier read approval was granted.
3. A private-data read is denied when the current data-class policy does not permit disclosure.
4. Approval for one tab/document cannot authorize a read from another tab/document.

## Finding B — plain-text read results are not byte-bounded by the SDK

**Evidence:** `_read_result` returns a plain `str` or `None` directly for ordinary rich-read members. The SDK's structured `BrowserReadV1` projection validates field shapes and individual string limits, but does not impose a total page-text byte limit, total element/options count, or total structured-report byte limit.

**Required Factory control:** Enforce byte, text, element, option, frame and total-observation budgets in the driver before the result crosses the adapter boundary. Truncation/omission must be explicit and must never be interpreted as proof that an omitted control, warning, or secret is absent.

**Conformance cases to add:**
1. Oversized plain-string `get_page_text` and `find` results are bounded or rejected before model exposure.
2. Oversized structured reports are bounded/rejected even when each individual field is within the SDK's per-field limit.
3. Truncation metadata is preserved and verifier logic treats missing content as unknown.

## Confirmed surrounding boundaries

- `members=[...]` is the restrictive allowlist. `additional_members` adds to the SDK defaults and is not an allowlist.
- Most SDK methods accept nullable `tab_id`; `type` also accepts nullable `target` (current focus). Factory must reject ambient tab/focus cases.
- SDK `url_policy` covers explicit `navigate`/`new_tab` calls, not every navigation caused by clicks, form submissions, redirects, popups, page scripts or embedded resources. External DNS/IP-aware egress controls remain mandatory.
- SDK state and callbacks do not supply Factory task/attempt/fencing/policy/freshness/document-generation identities.
- Driver result `ok` and DOM observations are not authoritative proof of external business effects; independent verification and reconciliation remain mandatory.

## Scope and verification

This is a static source review against the SDK's moving `main` source snapshot, not a pinned release or installed package. No SDK code was executed. No adapter/runtime implementation, production code, tests, dependencies, permissions, browser session, network operation or deployment was created. GitHub Actions runner allocation for PR #63 remains unresolved; Python and browser tests remain NOT_RUN.

## Source

- https://github.com/openai/openai-python/blob/main/src/openai/lib/browser.py
- https://github.com/sokfrut-tech/Universal-AI-Factory/blob/research/skydive-computer-use-2026-12-20/research/SKYDIVE/BROWSERTOOLSET_ADAPTER_CONTRACT_0.1.md
- https://github.com/sokfrut-tech/Universal-AI-Factory/blob/research/skydive-computer-use-2026-12-20/research/SKYDIVE/BROWSERTOOLSET_SDK_COMPATIBILITY_MAP_0.1.md
