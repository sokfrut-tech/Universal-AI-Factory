# Pinned OpenAI BrowserToolset SDK and isolated adapter-test plan — 0.1

Date: 2026-12-22  
Status: SOURCE_REVIEW_PINNED / TEST_TARGET_SELECTED / NOT_INSTALLED / NOT_RUNTIME_VERIFIED  
Scope: PR #63 research only. No Factory runtime dependency or adapter is introduced.

## 1. Selected reproducible SDK target

Selected for the next isolated adapter experiment:

- Distribution: `openai==3.74.1`
- Upstream repository: https://github.com/openai/openai-python
- Tag: `v3.74.1`
- Tag commit: `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`
- Release date: 2026-12-18
- `pyproject.toml` version: `3.74.1`
- Declared Python floor: `>=3.10`; classifiers include Python 3.13.
- `src/openai/lib/browser.py` blob: `6b7688938b7c5d94196f21511296ca21889955ab`
- `tests/lib/test_browser.py` blob: `4d05211cc23b54aae0b0a7f7f5975db6f64678f5`
- `pyproject.toml` blob: `3522b0f7f68489cb7c15c9fef45b451420df8003`

The BrowserToolset source blob is byte-identical to the moving-main source snapshot used in the earlier compatibility/cancellation audit. The pinned tag therefore removes the moving-branch ambiguity for the reviewed BrowserToolset implementation. The release notes for 3.74.1 list performance improvements, not a BrowserToolset API redesign.

Official references:
- Release: https://github.com/openai/openai-python/releases/tag/v3.74.1
- Pinned source: https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py
- Pinned tests: https://github.com/openai/openai-python/blob/v3.74.1/tests/lib/test_browser.py
- Pinned package metadata: https://github.com/openai/openai-python/blob/v3.74.1/pyproject.toml
- Browser driver guide: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- Pinned SDK browser example: https://github.com/openai/openai-python/blob/v3.74.1/docs/browser.md

## 2. Confirmed API and lifecycle behavior in v3.74.1

### Imports and package boundary

The pinned example imports:
- `AsyncBrowserToolset` from `openai.lib.browser`;
- `AsyncResponsesToolRunner` from `openai.lib.responses_tool_runner`;
- the application implements the driver protocol.

The helper is not a native Responses browser tool and does not create, install, own or clean up the browser. The application owns the browser session, permissions, isolation, network controls and cleanup.

### Capability selection

The pinned implementation confirms:
- `members=[...]` is an explicit selected-member allowlist.
- `additional_members=[...]` extends the SDK default members; it is not a restrictive allowlist.
- `members` and `additional_members` cannot be used together.
- The selected members are snapshotted at construction.
- `list_tabs` is derived from `state()`; do not implement it as a driver method.
- Current tab state is attached to ordinary operation results. Hiding the list-tabs tool does not hide state metadata on other outputs.
- Mutating members require an exact-true confirmation callback; navigation additionally requires URL policy.

### Read approval and state

In the pinned sync and async dispatch paths:
1. A selected member in `confirm_reads` calls the confirmation callback with `phase="before_read"` and `state=None`.
2. After approval, the SDK obtains the current driver state.
3. It then dispatches the read method.
4. It obtains a final state after the method returns.

Therefore, the read-consent callback is not the origin authorization point. The driver must resolve an explicit task-owned tab and revalidate origin, session, data class and document generation immediately before returning content.

The SDK validates the tab-state envelope and projects URL information:
- legacy state strips userinfo, path, query and fragment from HTTP(S) tab URLs; `about:blank` is preserved and other schemes are reduced to the scheme;
- observation-v1 state projects HTTP(S) origin only, bounds the projected origin to 2,048 UTF-8 bytes, tab IDs to 128 bytes and titles to 1,024 UTF-8 bytes;
- the driver still owns title/content privacy and task/session scoping.

The SDK validates BrowserReadV1 field shapes and per-field limits, but the reviewed implementation does not impose a total page-text/report-byte ceiling or a general element-count ceiling. The host driver must enforce total serialized report bytes, element count, option count, per-task output budgets and private-field redaction before returning the report.

### Cancellation ordering

Pinned source sequence:
- driver method is invoked;
- its result is passed through `_action_result`;
- `_action_result` performs a cancellation check in a `finally` block;
- only then does the SDK obtain final state and construct the function-call output.

The pinned upstream test `test_browser_post_handler_cancel_precedes_output_validation` exercises both sync and async helpers. Its synthetic screenshot driver sets the cancellation predicate before returning; the helper raises `BrowserCancelledError` and emits an action/cancelled diagnostic instead of a normal output.

This is direct evidence for post-handler cancellation ordering. The upstream test uses screenshot, not a mutating click/type. The conclusion that the same generic `_action_result` ordering can hide a completed mutation is supported by the shared dispatch path, but must be confirmed by our own local mutation test before runtime adoption.

### Close/draining behavior

The pinned `ToolLifecycle.close()` marks the helper closed to new calls and returns:
- `closed` if no call is active;
- `draining` if a call is active.

It does not terminate the browser, cancel arbitrary driver code, prove local quiescence, or reconcile an application effect. The host must await the original execute call, obtain supervisor/session quiescence evidence, and reconcile effects separately before releasing guards or retrying.

## 3. Dependency target for an isolated test only

The v3.74.1 package metadata pins Playwright in both optional browser extras:
- `provider-browser = ["playwright==1.65.3"]`
- `browser-demo = ["playwright==1.65.3"]`

The pinned `docs/browser.md` quickstart still says `playwright==1.64.1`. This is a documentation/package-metadata version mismatch. For a reproducible package-aligned adapter experiment, use the exact optional-extra pin `playwright==1.65.3`; record the docs example discrepancy rather than silently mixing versions.

Test target:
- `openai==3.74.1`;
- `playwright==1.65.3`;
- Chromium installed in the same isolated environment;
- Python 3.10 or later.

The SDK package declares:
- `httpx2>=2.12.0,<3`
- `pydantic>=1.10.13,<3` (with listed exclusions)
- `typing-extensions>=4.14,<5`
- `anyio>=4.10.0,<5`
- `sniffio`
- `jiter>=0.16.0,<1`

No package was installed and no browser binary was downloaded in this research step. These are proposed experiment pins, not Factory dependencies.

## 4. Proposed adapter-level test sequence

Use a disposable virtual environment and a browser launched by the test process. Never use a personal browser profile.

### Phase A — read-only SDK boundary

- Construct `AsyncBrowserToolset` with `members=["get_page_text"]`.
- Implement only `state()` and `get_page_text()`.
- Use a synthetic local HTML fixture created with Playwright `page.set_content()`; no external navigation or provider.
- Construct a `ResponseFunctionToolCall` locally and call `browser.execute()` directly. This tests the SDK helper without an OpenAI API request, API key or model call.
- Verify selected-member enforcement, refusal behavior, state projection, page text, per-task output limits and session cleanup.

### Phase B — read TOCTOU and target freshness

- Approve a read, then change the synthetic page to a disallowed local fixture state before the driver reads content; verify zero content reads.
- Change document generation while extracting content; verify stale output is discarded.
- Change document generation after content extraction but before final state projection; verify the driver refuses a mixed-generation result.
- Reuse a ref across tabs and across generations; verify rejection.
- Verify borrowed tabs and private state never appear in the model-visible state projection.

### Phase C — post-handler cancellation mutation

- Enable only one reversible local-fixture mutation, such as clicking a button that changes a DOM marker and a fixture-owned state value.
- The driver performs the click and sets a deterministic cancellation flag immediately before returning.
- The SDK cancellation predicate observes the flag after the driver method returns.
- Expected: `BrowserCancelledError` / no normal function-call output, while the local fixture's mutation is independently observable.
- The host harness must classify this as an ambiguous outcome until the independent fixture state confirms the effect; it must not retry the click.
- Repeat for sync and async helpers if both are candidates.

### Isolation controls

- Keep Chromium sandbox enabled; do not use `--no-sandbox`.
- Use only the synthetic local fixture. Enforce loopback-only egress outside the browser process as well as browser routing; URL callbacks alone are not a network boundary.
- No user profile, cookies, credentials, personal data, external sites, provider calls, API key or Responses API request.
- Bound page text, tabs, state bytes, action count, run duration and browser process resources.
- Close the browser context/process in a `finally` path and verify it is quiescent.

## 5. Acceptance gates

Do not implement a Factory adapter until all are met:
1. Exact SDK and Playwright pins are installed in a disposable environment and package/import versions are recorded.
2. Read-only direct-execute test passes with no API call.
3. Origin-change, document-generation, cross-tab-ref and state-privacy tests fail closed.
4. A local mutation-after-handler cancellation test reproduces the ambiguous output boundary for sync/async as applicable.
5. The host preserves action/dispatch identity, blocks retry while unknown, and uses an independent fixture system-of-record to reconcile.
6. Browser sandbox and loopback-only egress are verified from the host environment.
7. Process cleanup and no-profile/no-secret invariants are verified.

## 6. Evidence limits and decision

- Pinned source/docs/tests were inspected at tag `v3.74.1`; no package installation, import execution, pytest run, Playwright launch or browser test was performed.
- Upstream unit tests provide direct evidence for the helper's generic post-handler cancellation ordering on a screenshot path; they do not prove a real click/type side effect occurred.
- The synthetic host-boundary harness remains a separate model-level test. Its PASS does not certify SDK behavior.
- Decision: pin `openai==3.74.1` and `playwright==1.65.3` as the next disposable adapter-test target only. Do not add either to Factory runtime requirements or production images yet.
- No production code, runtime dependency, API key, browser session, network operation, SQL migration, main branch or unrelated PR changed.


### Playwright sandbox contract refinements

Pinned official Playwright Python documentation was reviewed for the proposed 1.65.3 test target:

- Use `browser.new_context()`, not a persistent context or the user's existing profile. Playwright documents that a new context does not share cookies/cache with other contexts; non-persistent contexts do not write browsing data to disk.
- Create the context explicitly, then create the page from it. Close the context gracefully before closing the browser; do not rely on `browser.close()` alone as the normal cleanup path.
- Set `service_workers="block"` for this synthetic network-isolated test. Playwright documents that context/page route interception does not intercept requests handled by Service Workers; disabling them is the recommended routing configuration.
- If request interception is used, prefer `browser_context.route()` over page-only routing for the context. Playwright notes that page routing does not intercept the first request of a popup. The first test phase should simply use `about:blank` + `page.set_content()`, with no navigation and no remote resources.
- Browser routing is defense in depth, not the egress security boundary. Redirects can be followed by the browser without a second route callback, and the SDK URL callback does not govern popups, page scripts or embedded resources. Keep an OS/container-level egress deny policy as the authoritative boundary; allow loopback only if a local HTTP fixture becomes necessary.
- Keep Chromium sandbox enabled. If the sandbox cannot start in the environment, fix the unprivileged/container setup rather than passing `--no-sandbox`.
- Disable downloads and do not supply `storage_state`, user-data-dir, extension mode, cookies or credentials.

Official Playwright references:
- Browser contexts and cleanup: https://playwright.dev/python/docs/api/class-browser
- Context isolation: https://playwright.dev/python/docs/browser-contexts
- Context routing and Service Worker caveat: https://playwright.dev/python/docs/api/class-browsercontext
- Network routing and redirects: https://playwright.dev/python/docs/network
- Service Worker blocking: https://playwright.dev/python/docs/service-workers
- `page.set_content()`: https://playwright.dev/python/docs/api/class-page

This is documentation-based sandbox design, not an executed isolation proof. A later test must verify that the host egress rule is active and that the browser process cannot reach any non-loopback destination.


## 7. Superseding currency and execution update — 2026-12-29

This section supersedes the v3.74.1 package target in Sections 1 and 3 for any experiment started after this date. The earlier v3.74.1 audit remains historical evidence and is not the current install target.

### Current pinned target

- Distribution: `openai==3.76.1`; upstream tag: `v3.76.1`.
- Official release page lists v3.76.1 as the latest published stable release at the time of this check (2026-12-29): https://github.com/openai/openai-python/releases
- PyPI wheel: `openai-3.76.1-py3-none-any.whl`; SHA-256: `7f19d5b371e35f9b95d78b1c2102ce50081dae78ff322d920bdc5b1a9de25eb8`.
- PyPI provenance identifies upstream commit `81c165b9793f72bc6d5f1d55ba318b2adde8a27f`.
- `src/openai/lib/browser.py` blob: `6b7688938b7c5d94196f21511296ca21889955ab`.
- `src/openai/lib/_tool_lifecycle.py` blob: `021a81c55aebf4e830baeba778730234175ed045`.
- `tests/lib/test_browser.py` blob: `4d05211cc23b54aae0b0a7f7f5975db6f64678f5`.
- `tests/lib/test_browser_files.py` blob: `1a4b2fb42f31866847d475096e9421381be56f6f`.
- `pyproject.toml` blob: `b40395128492daa111daba87903daf0a20156251`.
- Package optional extras `provider-browser` and `browser-demo` both pin `playwright==1.65.3`; the v3.76.1 quickstart still says `1.64.1`. For package-aligned Stage B, retain 1.65.3 and record the docs discrepancy.

### Fresh source-level cancellation finding

At v3.76.1, both sync and async dispatch paths call the selected driver handler first, then pass its result through `_action_result`. That function validates/snapshots the result and invokes `_check_cancelled(cancelled)` in a `finally` block. A cancellation observed after the driver has returned can therefore raise `BrowserCancelledError` before normal output/state construction; it does not reverse a browser effect already performed by the handler.

The upstream test `test_browser_post_handler_cancel_precedes_output_validation` (in `tests/lib/test_browser.py`, around lines 1655–1680) covers sync and async screenshot handlers. It does not exercise a click/type mutation. A local reversible mutation-after-handler test remains an explicit Stage A acceptance requirement.

### Execution attempt and status

On 2026-12-29, a direct attempt to download the exact wheel with `python -m pip download --no-deps --only-binary=:all: openai==3.76.1` failed because the execution environment could not resolve the package index hostname (`Temporary failure in name resolution`). No package was installed, no import was run, and no SDK runtime test was executed.

Current status: `SOURCE_AUDITED_PINNED_TARGET / SDK_RUNTIME_BLOCKED_BY_DNS / NOT_RUNTIME_VERIFIED`.

When package access is restored, verify the downloaded wheel against the SHA-256 above, install it in a disposable environment, and run direct `execute()` tests with a fake in-memory driver. Cover read-only dispatch plus a deterministic reversible mutation followed by cancellation for sync and async helpers. Do not call the Responses API or use an API key. Keep Playwright Stage B separate.

No Factory runtime dependency, production adapter, browser session, API key, external provider action, SQL change, or main-branch change is authorized by this update.


### CI completion and retry update — 2026-12-29

- The UPKB validation run for commit `ac2687124afcc6ce693ace9a293b351660e5dfab` completed successfully: run `52595716570`, job `validate`, conclusion `success`. All 29 job steps completed successfully, including UPKB index/schema validation, context packet generation, positive/negative schema/context contracts, worker mock-transport contracts, Desktop Operator prototype compile/contracts, and BrowserToolset synthetic conformance model compile/contracts.
- This run validates the repository's existing synthetic/model contracts and UPKB consistency. It does not install or import the OpenAI SDK and is not evidence of SDK runtime behavior.
- A second exact-package retrieval attempt on this continuation again failed at DNS resolution for the package index. The wheel remains unavailable in the execution environment; SHA-256 verification, installation and direct SDK tests remain NOT RUN.
- PR #79 was re-read after CI completion: OPEN / DRAFT / UNMERGED; branch HEAD remains `ac2687124afcc6ce693ace9a293b351660e5dfab`; base remains `946bc2adc130adf9f5d98818b9a736d071e4aed2`; GitHub reports mergeable=true. No approval or merge action was taken.

Updated status: `REPO_SYNTHETIC_CI_PASS / SOURCE_AUDITED / SDK_RUNTIME_BLOCKED_BY_DNS / NOT_RUNTIME_VERIFIED`.



## PR #79 and main-branch divergence refresh — 2026-12-30

### Exact branch and CI evidence

- PR #79 remains OPEN / DRAFT / UNMERGED; GitHub reports `mergeable=true`. This is metadata, not review approval.
- Research branch: `research/skydive-sdk-runtime-followup-2026-12-25`.
- Exact branch HEAD: `545391759135533307c15689e6e5cd6dcea5bd7b`.
- Exact UPKB validation run: `52602221325`, conclusion `success`, run number 1393. The run is associated with this exact commit and the `pull_request` event.
- This is repository CI evidence for synthetic/model contracts and UPKB validation. It does not install/import the OpenAI SDK and does not verify SDK runtime or Playwright behavior.

### Main-branch divergence

- Current main HEAD: `7ff9787c8b0a239a69be24834d5fd7a040e33f87`.
- Merge base: `946bc2adc130adf9f5d98818b9a736d071e4aed2`.
- Compare status: `diverged`; PR branch is 78 commits ahead and 7 commits behind main.
- The seven main-side commits since the merge base are:
  - `59b4f428055cc05a70e4b94bd13d81cf3e03a023` — W5-S4-A / PR #80.
  - `c7de32dae099be87a17b13b6e00179c97083579d` — W5-S4-B / PR #81.
  - `30c8ead2402b489324abe0734f501d8357583f15` — W5-S5-0 design freeze / PR #86.
  - `de8b7c6df115b1a6b43382a0e360cb193f38e504` — W5-S5-A / PR #87.
  - `467b54b51031b60fffc150633984298184d3fe42` — W5-S5-B / PR #88.
  - `d61138876887b3eea36fe8b7519158dfa8886214` — W5-S5-C / PR #89.
  - `7ff9787c8b0a239a69be24834d5fd7a040e33f87` — W5-S5-D / PR #90.
- The compare endpoint reports 16 files changed on main since the merge base. The PR #79 compare reports 20 changed files; the two changed-file sets have zero exact path overlaps. This lowers the observed direct file-conflict risk but does not prove a clean rebase or semantic compatibility.
- No rebase, merge, base retarget, or conflict resolution was attempted. Keep PR #79 on its current base until a separate reviewed integration decision.

### SDK package retrieval retry

- A fresh `pip download --no-deps --only-binary=:all: openai==3.76.1` attempt on 2026-12-30 again failed because the package index hostname could not be resolved (`Temporary failure in name resolution`).
- No wheel was downloaded or hash-verified; no SDK installation/import or runtime test was performed.
- Status remains `SOURCE_AUDITED / REPO_SYNTHETIC_CI_PASS / SDK_RUNTIME_BLOCKED_BY_DNS / NOT_RUNTIME_VERIFIED`.

No source code, tests, runtime dependencies, SQL, workflows, secrets, main-branch files, or production state were changed by this checkpoint.
