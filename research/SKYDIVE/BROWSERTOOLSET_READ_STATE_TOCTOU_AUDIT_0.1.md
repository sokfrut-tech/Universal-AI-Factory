# BrowserToolset read/state TOCTOU audit — 0.1

Date: 2026-12-22
Status: STATIC_SOURCE_REVIEW / DESIGN_ADDENDUM / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED
Scope: Universal AI Factory PR #63; read path, state projection and pre-read approval semantics.
Reviewed public references:
- OpenAI API Browser and desktop drivers: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- OpenAI Python SDK browser helper source: https://github.com/openai/openai-python/blob/main/src/openai/lib/browser.py
- SDK documentation snapshot referenced by the compatibility map: moving `main`, not a pinned release.

## 1. Executive result

The SDK's `members` allowlist controls which function tools are exposed; it is not a complete metadata-privacy boundary. A valid browser operation normally obtains driver state before dispatch and includes current state in its function-call output. The SDK can derive `browser_list_tabs` from state, but hiding that member does not hide tab state attached to other operation results.

The read path also has a time-of-check/time-of-use boundary: the state observed before a read, the page content read by the driver, and the state observed after the read are separate observations. The SDK does not guarantee they refer to one immutable document generation. The host driver must bind them.

## 2. Finding A — member allowlist does not suppress state metadata

**Source behavior:** The driver must implement `state()`. The SDK obtains state as part of normal dispatch and includes current state in ordinary operation output. `browser_list_tabs` is derived from state and can be disabled, but successful read/action outputs can still carry state. The public driver guide explicitly warns that disabling `list_tabs` does not hide state returned by other successful operations.

**Consequence:** `members=["read_page"]` is a function-tool allowlist, not a guarantee that only page content is disclosed. If `state()` returns all browser tabs, their titles, origins and active flags may be disclosed with a read result even when the list-tabs tool is not exposed.

**Factory rule:**
- Return only tabs created and owned by the current isolated task session.
- Do not enumerate or attach borrowed tabs, personal profile tabs, extension tabs or tabs belonging to another task.
- Sanitize titles and URLs before state projection; never include credentials, path/query/fragment or private identifiers by default.
- Enforce tab-count and state-byte budgets in the driver; the SDK does not supply the Factory budget.
- Do not use a disabled `list_tabs` method as evidence that tab metadata is hidden.

## 3. Finding B — read approval context has no prior state

When `confirm_reads` / `confirmReads` is configured for a selected read member, the SDK calls the confirmation callback before invoking `driver.state()`. The callback receives a read context with `phase="before_read"` and `state=None`. A refusal returns a fixed refusal without exposing page state/content.

**Consequence:** The callback cannot bind consent to the current origin, tab/document generation or current page state from its own context. A generic approval alone is insufficient to authorize disclosure from whichever page happens to be active later.

**Factory rule:**
1. Treat the callback as a user-consent gate, not the origin/data-policy enforcement point.
2. After approval, resolve the explicit session-owned tab and obtain fresh state.
3. Enforce origin, task/attempt/fencing, document generation and data-class policy in trusted driver/host code immediately before reading.
4. Never rely on an ambient active tab; reject null `tab_id` for Factory reads.
5. If the read is sensitive, bind the consent record to the requested task/profile/data class and then verify the actual target origin after approval. If the target differs, reject and require new approval.

## 4. Finding C — pre-read and post-read observations can straddle navigation

A normal dispatch obtains state, invokes the driver read, validates the result and obtains state again for the tool output. A page may navigate, reload, replace a frame, or mutate its controls during the read. The SDK's state/observation sequence does not itself provide a Factory document-generation lock or prove that the returned content and final state came from the same document.

**Factory rule:**
- Capture a driver-owned document/navigation generation and canonical origin immediately before the read.
- Bind every element ref and text observation to that generation.
- After the read, re-check origin, tab ownership and generation before returning content.
- If the generation changes, origin becomes disallowed, or the read cannot be tied to one coherent document snapshot, discard the content and return a typed stale/unknown result. Do not combine old content with new state.
- A driver may use a narrowly scoped page snapshot or serialization mechanism, but must not expose arbitrary script execution as a model capability merely to implement this check.

## 5. Conformance cases — designed, not executed

1. **Hidden tab-list metadata:** Configure `members=["read_page"]`; seed the browser provider with one task-owned tab and one borrowed/personal tab. Verify the returned state contains only the task-owned tab.
2. **State metadata budget:** Exceed the profile tab-count or state-byte limit. Verify fail-closed behavior or explicit bounded omission; no silent overflow.
3. **Pre-read callback context:** Configure `confirm_reads=["read_page"]`; verify the callback receives `state=None` and `phase="before_read"`, and cannot authorize an unknown origin based on stale state.
4. **Origin changes after approval:** Approve a read, then navigate the task tab to a disallowed origin before driver content access. Verify the driver rejects before reading/returning content.
5. **Document changes during read:** Start a delayed read, trigger reload/navigation/document replacement, then release the read. Verify the adapter discards the old result and reports stale/unknown.
6. **Cross-tab ref confusion:** A target ref from tab A is presented with tab B or a different document generation. Verify rejection without fallback.
7. **Post-read state mismatch:** Driver returns content for generation N while final state reports generation N+1. Verify no mixed observation is exposed to the model.
8. **Read refusal:** Refuse pre-read consent. Verify neither state metadata nor page content is returned by the refused read path.

Acceptance target: no borrowed-tab metadata disclosure; no page content from a disallowed or changed origin; no mixed-generation observation; no ref crossing session/tab/document boundaries. These cases are test plans only.

## 6. Contract and compatibility implications

The vendor-neutral contract already assigns session ownership, origin policy, observation freshness, target generation and data budgets to the host. This audit makes the following requirements explicit for a future BrowserToolset driver:
- `state()` is a privacy-sensitive output and must be scoped to the current session.
- `members` is not a data-redaction control.
- `confirm_reads` is not an origin authorization control.
- Read observations need before/after generation consistency.
- A failed consistency check yields stale/unknown, never a partial success.

No OpenAI SDK defect is asserted. These are host integration obligations arising from the documented call sequence and state/output behavior.

## 7. Evidence limits

This is static documentation/source review against a moving upstream SDK `main` branch, not a pinned package or installed version. No SDK code was executed; no Playwright browser was launched; no adapter or tests were implemented. The eight conformance cases are DESIGNED — NOT EXECUTED.

No production code, runtime dependency, API key, browser session, network operation, SQL migration or main-branch change is included.
