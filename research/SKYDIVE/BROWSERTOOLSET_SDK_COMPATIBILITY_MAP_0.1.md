# BrowserToolset SDK Compatibility Map — 0.1

Date: 2026-12-21  
Status: RESEARCH_MAP_ONLY / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED  
Maps: `BROWSERTOOLSET_ADAPTER_CONTRACT_0.1.md` to the currently published OpenAI Responses SDK BrowserToolset driver documentation.  
Source snapshot checked 2026-12-21: OpenAI Python SDK `docs/browser.md` blob `e6ed115eda4167fa967fb9d384c37273cc03d8d2`; implementation `src/openai/lib/browser.py` blob `6b7688938b7c5d94196f21511296ca21889955ab` (both from the moving `main` branch, not an installed/pinned package version).
Scope: research branch PR #63.

## 1. Decision and boundary

OpenAI `BrowserToolset` is a helper that turns methods from an application-supplied browser driver into Responses function tools. It is not a native browser tool type, is not Skydive, does not install a browser, does not access browser profiles, and does not own the browser session. The application remains responsible for session creation, permissions, isolation, network controls, cleanup, and postcondition verification.

This map is a compatibility guide, not an implementation. SDK method names and argument shapes are vendor-specific at this layer; they MUST remain behind the vendor-neutral Factory contract. No public Skydive SDK/API is implied.

## 2. Contract-to-SDK method map

| Factory contract operation | OpenAI SDK member / wire name | Compatibility / adapter rule |
|---|---|---|
| `list_tabs` | `list_tabs` (wire name `browser_list_tabs`), derived from `state()` | Do not implement a driver method named `list_tabs`. Implement `state()` with stable, session-owned tab IDs and bounded/sanitized title + URL metadata. Expose the derived member only when the profile needs it. |
| `read_page` | `read_page(filter, tab_id)` | Direct mapping. Use `filter="interactive"` for a narrow first read unless the task needs the broader `all` view. |
| `get_page_text` | `get_page_text(tab_id)` | Direct read-only mapping; structured result must contain an empty `elements` array. |
| `find` | `find(query, tab_id)` | Direct read-only mapping. Refs returned from a read are valid only in the current session/tab/document generation and must be re-resolved before a mutation. |
| `wait_for` | `wait_for(text, timeout_ms, tab_id)` | Direct read-only mapping. SDK requires nonempty normalized text up to 256 UTF-8 bytes and timeout 1–30,000 ms. Factory may impose tighter ceilings. |
| `screenshot` | `screenshot(tab_id)` | Direct mapping to native `input_image`; only enable where separately budgeted and permitted by the data/retention profile. Screenshot is supplementary evidence, never authority for business success. |
| `click` | `click(target, tab_id)` | Later reversible-action profile only. SDK calls `confirm`; driver re-resolves the exact target after approval and rejects stale/ambiguous refs. |
| `type` | `type(text, target, tab_id)` | Later profile only. SDK permits `target=null` (current focus); Factory MUST reject null and require an explicit session-bound target ref. Apply field data-classification, length and redaction controls. |
| `select_option` | `select_option(target, values, tab_id)` | Later profile only; exact target and allowlisted values required; confirm and revalidate. |
| `scroll_to` | `scroll_to(target, tab_id)` | Later profile only. SDK requires confirmation; reread the current page before any subsequent control action. |
| `navigate` | `navigate(url, tab_id)` | Disabled in the read-only PoC. Future opt-in requires both `urlPolicy`/`url_policy` and `confirm`. Factory classifies navigation as potentially effectful/unknown unless an exact host policy says otherwise. URL callback is not the network security boundary. |

The SDK also accepts `tab_id=null` for most methods to target the active tab. The Factory adapter MUST reject null tab IDs and require an explicit tab ID owned by the current isolated session. This avoids dependence on ambient focus/current-tab state. The same applies to screenshot and read calls.

## 3. SDK state and structured-read mapping

### 3.1 Driver state

The driver implements `state()`. Current documentation describes a `tabs` array with `id`, `title`, `url`, and `active`. IDs must be unique; when tabs exist, exactly one is active. The SDK derives the wire tool `browser_list_tabs` from this state and returns current state after ordinary operations, including failures. Driver methods are exposed using wire names `browser_<member>` (for example `browser_read_page`, `browser_click`); the member names in `members` omit that prefix.

The SDK optionally accepts `BrowserObservationV1` alongside tabs: `version`, monotonic `sequence`, `dropped_changes`, `title_truncated`, and a bounded ordered `changes` list (tab opened/closed/switched, navigation refused, dialog dismissed, download). This does **not** supply the Factory contract's `session_id`, `task_id`, `attempt_id`, fencing token, policy digest, observation timestamp/freshness deadline, per-document generation, or action/approval digest. Those are host/driver envelope fields and must be maintained outside the SDK state report.

URL projection has two modes. With observation metadata, SDK accepts only HTTP(S) or `about:blank`, projects HTTP(S) values to canonical origins, strips credentials/path/query/fragment, truncates titles at 1,024 UTF-8 bytes and constrains tab IDs to 128 bytes; it does not cap tab count. Without observation metadata, it preserves `about:blank`, projects HTTP(S) to origin and reports only the scheme for other URL schemes (e.g. `data:`, `file:`) under a 2,048-byte limit. Factory must still apply its stricter origin and egress policy; these projection rules are not network authorization.

Factory requirements stricter than the SDK defaults:

- IDs are stable only within the host-owned session and cannot refer to a personal/default profile or extension-connected tab.
- Tab count and state payload size are bounded by the host profile; the SDK does not impose a tab-count limit.
- Titles and URLs are sanitized. Do not expose credentials, paths, query strings, fragments, or sensitive identifiers in state unless explicitly permitted.
- Any tab/document replacement increments the relevant generation and invalidates all prior target refs.
- A state-read failure is unknown; do not silently fall back to another tab or a different browser profile.

### 3.2 BrowserReadV1

`read_page`, `find`, and `get_page_text` may return `BrowserReadV1`:

- `version: 1`
- visible `text`
- `elements[]`
- `omitted[]`

The supported element roles are exactly: `button`, `textbox`, `combobox`, `checkbox`, `radio`, `slider`, and `listbox`. Each element has a unique `ref` and nonempty `label`. Optional `value` and `options` fields are only returned when the driver allows the model to see them. Checkbox/radio may report boolean `checked`; listbox options may report boolean `selected`.

The SDK documents 256-byte limits for refs and labels and a 512-byte limit for values. Its `omitted` vocabulary includes `report_limit`, `text_limit`, `target_limit`, `work_limit`, `frame_limit`, `unsupported_root`, `unsupported_control`, `remote_action`, `private`, `value`, and `name_limit`.

Important limit: the SDK does **not** cap the number of elements/options, page text size, or total structured report size. Driver-side byte, element, nesting, frame, text and observation budgets are mandatory. Any omitted/truncated content is unknown, not evidence that a control, warning or secret is absent.

The SDK accepts a `null`/`None` read result to provide only updated state; an empty string is the valid representation for a completed read with no text. A normal string is not automatically parsed into `BrowserReadV1`.

## 4. Method selection and read-only PoC

The SDK's `members` argument is the primary method allowlist. It exposes only selected, implemented methods, uses a fixed SDK tool order, and rejects disabled calls before reading state or requesting consent. Pass an explicit `members=[...]` list in Factory v0.1; do not omit it. If omitted, the SDK exposes its broad default member set (including navigation, click/type, key, scroll, select, hover, screenshot/zoom and tab management where implemented). `additional_members` is a different mechanism: it adds opt-in members to the defaults and is not a restrictive allowlist. `additional_members` MUST NOT be combined with `members`.

Recommended first PoC configuration:

- A disposable Linux browser session with no personal account, credentials, extension, default profile or external origin.
- A read-only member set limited to the exact reads required by the fixture. The minimum documented example is `read_page`; a narrow Factory fixture may choose `get_page_text` only. Add `list_tabs` only if explicit tab enumeration is required, and add `screenshot` only when text/controls are insufficient.
- No `navigate`, `click`, `type`, `select_option`, `scroll_to`, `key`, `scroll`, `hover`, `zoom`, `new_tab`, `switch_tab`, or `close_tab` in the first read-only profile.
- Explicit finite `max_steps`/`maxSteps`. The current runner default is 20 requests; the final allowed request cannot start new effects. A PoC should use a smaller host-chosen limit where practical.
- A single owner for each browser session. The helper rejects overlapping calls and the runner rejects a second active run on the same instance.

If a task reads a private page or data class, use `confirmReads`/`confirm_reads` as a separate pre-read approval gate. That callback receives a `before_read` phase with no prior state. Refusal returns no page content or state. Do not treat ordinary post-read action confirmation as consent to disclose a private page.

## 5. Approval, navigation and target-race mapping

- `confirm` must return exactly `true` in Node or `True` in Python. Anything else denies the action.
- The callback receives detached context containing the member, validated arguments, prior state and call ID. The prior state is an observation, **not a document/focus lock**.
- SDK navigation additionally needs `urlPolicy`/`url_policy`. It validates the requested URL before `confirm`, but does not govern redirects, popups, page scripts or embedded resources. Maintain independent VM/container egress rules.
- The driver MUST reject `type` with a null target and MUST reject null `tab_id` for Factory actions. Disable `key`, which uses current focus. Never silently switch to another tab or similar element.
- Recheck origin, tab/document generation, target uniqueness, role, label, enabled/visible state and action precondition immediately before dispatch.
- Approval/URL callbacks do not replace the coordinator's durable single-use nonce consumption and exact action-digest binding from the Factory contract.

## 6. Cancellation, close and driver ownership

Node operation methods may receive `{ signal }` as a second argument. Python methods may declare the keyword-only `cancelled` predicate. Check cancellation during long-running I/O, including navigation, waits and screenshots. The SDK cannot force-stop an arbitrary driver method or undo an effect.

The helper's `close()` prevents new work. Its status is `closed` when no call remains active or `draining` while a prior call may still have effects. If draining, await the original execute call before closing the driver or transferring session ownership. The helper does not close the browser or desktop; the host owns cleanup. Do not treat `close()`, a cancellation signal, or a returned SDK call as proof that an external application effect is terminal.

For Python, use synchronous `BrowserToolset` with synchronous driver methods, or `AsyncBrowserToolset` with `async def` methods. Node may use synchronous methods or promises. Preserve wrapper/decorator metadata and return annotations where the SDK uses them for mismatch checks.

## 7. Intentionally unsupported SDK members for Factory v0.1

The SDK's default browser vocabulary is broader than the Factory contract. Keep these out of the v0.1 member allowlist:

| SDK member | Reason for exclusion |
|---|---|
| `key` | Depends on current focus; no implicit focus or free-form key dispatch. |
| `scroll`, `hover` | Not needed by the minimal semantic read/reversible-target contract; reconsider only through reviewed capability extension. |
| `zoom` | Visual/cropping capability not required in the read-only semantic baseline; screenshot remains separately budgeted. |
| `new_tab` | Creates new browsing context; navigation and popup containment need a separately reviewed profile. |
| `switch_tab`, `close_tab` | Cross-tab/session confusion and lifecycle authority remain host-owned. |
| `read_page_scoped` | Optional scoped-read extension; not necessary for v0.1 and creates additional scope-ref lifecycle. |
| `click_at`, `drag_path`, `hold_keys`, `hover_at` | Coordinate/pointer or held-key actions are excluded from the semantic target contract. |
| `set_checked` | Optional mutator not present in the v0.1 operation set; requires separate idempotency/approval review. |
| `read_diagnostics` | Console/network history may expose secrets and private information. |
| `run_script` | Arbitrary page-privileged script execution. |
| `upload_file`, `download_file` | File transfer requires separate caller-issued, task-scoped one-time grant and independent approval/cleanup. |

Do not add methods through `additionalMembers` as an implementation convenience. Any addition requires a reviewed contract extension, explicit capability profile, threat assessment and conformance tests.

## 8. Compatibility gaps and implementation gates

The SDK does not implement the Factory contract by itself. The application-owned driver/coordinator still must provide:

1. Session isolation, task/attempt/fencing binding and explicit tab ownership; the SDK `BrowserState` / `BrowserObservationV1` types do not provide Factory task, attempt, fencing, time-freshness or per-document generation identifiers.
2. Current-generation target refs, post-approval revalidation and ambiguity rejection.
3. Atomic single-use approval nonce consumption and deterministic host policy.
4. DNS/IP-aware network egress enforcement outside browser callbacks.
5. Driver-side text, element, tab, frame, action, image, byte, time and turn budgets.
6. Privacy filtering for values/options, page text, titles, URLs and screenshots.
7. Cancellation/drain/reconciliation states; unknown post-dispatch effects are not blindly retried.
8. An independent verifier; DOM/screenshot change and adapter `ok` are not sufficient for external success.
9. Redacted event logging and host-owned teardown after local quiescence.

The SDK's BrowserToolset method list is not the security policy. The Factory profile is the policy; `members`, callbacks and the driver are enforcement components.

## 9. Adoption decision

The published SDK is technically compatible with a narrow read-only browser adapter. This does **not** authorize implementation or personal browser access.

Next evidence gate:

1. Freeze this method map against an explicit SDK version at the time of a future prototype.
2. Build only a local, synthetic, read-only page in a disposable Linux browser.
3. Expose the smallest `members` set and verify denial of all disabled methods before state reads/consent.
4. Test data truncation, omitted fields, stale target refs, null tab/target rejection, cancellation and session teardown.
5. Only after read-only tests pass should a narrow reversible local mutation be considered.

Status remains RESEARCH_MAP_ONLY / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED.

## Sources

- OpenAI API — Browser and desktop drivers: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- OpenAI API — Computer use: https://developers.openai.com/api/docs/guides/tools-computer-use
- OpenAI Python SDK browser driver documentation (source reference): https://github.com/openai/openai-python/blob/main/docs/browser.md
- OpenAI Python SDK BrowserToolset implementation (source snapshot checked 2026-12-21): https://github.com/openai/openai-python/blob/main/src/openai/lib/browser.py
- Playwright browser contexts, locators, actionability and network routing: https://playwright.dev/docs/browser-contexts ; https://playwright.dev/docs/locators ; https://playwright.dev/docs/actionability ; https://playwright.dev/docs/network
