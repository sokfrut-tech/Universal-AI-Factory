# BrowserToolset + Playwright vs ComputerToolset — Factory integration assessment 0.1

Date: 2026-12-21
Status: RESEARCH_ONLY / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED
Repository: sokfrut-tech/Universal-AI-Factory
Related research: PR #63, Desktop Operator and Skydive evaluation.

## 1. Executive decision

Do not treat BrowserToolset and Playwright as competing products:

- **Playwright** is a browser automation/driver library. It controls a browser session and can inspect DOM/accessibility state, navigate, click, type, take screenshots and verify page state.
- **OpenAI BrowserToolset** is a model-facing SDK helper that exposes a selected, typed set of browser operations as tools. The application supplies the driver; the official examples use Playwright to implement that driver.
- **ComputerToolset** exposes screenshot-based native computer actions (coordinates, pointer, keyboard, scroll, wait, screenshot). The application supplies the driver and returns screenshots.
- **Code execution + Playwright** is a separate integration shape: the model writes code that runs in a persistent browser environment. It is more expressive but gives the model a larger programming surface and needs stricter sandboxing.

Recommended Factory order:
1. BrowserToolset backed by Playwright for supported browser workflows.
2. Narrow application-specific APIs or existing connectors when they exist; prefer them over UI automation.
3. ComputerToolset only for visual interactions that cannot be represented safely through structured browser state.
4. Code-execution browser automation only where the task genuinely needs loops/conditional code and the sandbox can constrain it.

For GPT-6 Astra, current OpenAI documentation recommends code execution for computer-use tasks, while BrowserToolset remains the documented path for page text/controls/tabs and the native computer tool remains an alternative. This is model/tool-specific guidance, not a universal recommendation for every Factory model or task.

## 2. Official documented distinction

The current OpenAI Computer Use guide gives this task split:
- Need screenshots and mouse/keyboard actions: ComputerToolset + Responses computer tool.
- Need page text, controls and tabs: BrowserToolset, whose driver exposes selected operations as function tools.
- Need an OpenAI-hosted browser: separate Agents API computer-use guide.

The driver reference states that a browser driver reports page text, controls and tabs; a computer driver works from screenshots and coordinates. In both cases the application owns the session, permissions and cleanup.

### 2.1 BrowserToolset

The documented browser helper exposes a fixed tool vocabulary. The standard methods include:
- state / list tabs;
- read_page (all or interactive controls);
- get_page_text;
- find;
- navigate / new_tab;
- click / type / key;
- scroll / scroll_to / wait_for;
- select_option / hover;
- screenshot / zoom;
- switch_tab / close_tab.

The application chooses which members are exposed. A small read-only set can be used first; state-changing operations require explicit confirmation. Navigation requires a separate URL policy. The SDK only approves when the callback returns exactly true.

Structured reads can return visible text and elements with stable-in-session refs, labels and constrained roles (button, textbox, combobox, checkbox, radio, slider, listbox). The driver controls visibility and private-field exposure. The SDK does not make page content trustworthy and does not impose complete page-report size limits; the driver must impose bounded work, content and element budgets.

Refs are not durable identities. The driver must revalidate a ref against the current page before acting and invalidate refs/scopes when tab, document, generation or visibility changes. Approval binds the proposed arguments but does not freeze the page or focus during human review.

### 2.2 Playwright and Playwright MCP

Playwright provides the actual browser control surface used by the official BrowserToolset examples. It can implement the driver methods and verify postconditions through the browser's page state.

Playwright is not itself an OpenAI policy gate. If an application exposes arbitrary Playwright or page-evaluate code to a model, the model may gain broad access to page privileges, local session state, and any reachable origin. A Factory adapter should expose a narrow typed driver, not a raw Playwright object.

#

Playwright also publishes an independent **Playwright MCP server**. It is not the OpenAI BrowserToolset and not the Responses API helper. It exposes browser operations to any compatible MCP client using accessibility snapshots and element refs. This is a fourth integration option worth distinguishing:
- BrowserToolset: OpenAI SDK helper and typed tool contract; application implements the driver.
- Playwright MCP: standalone MCP server that supplies its own browser tools; the Factory connects to it as an MCP client.
- Playwright library: lower-level driver used to implement either a custom BrowserToolset driver or a custom application tool surface.

Playwright MCP supports persistent profile mode by default, isolated mode with a fresh profile, and extension mode that can connect to existing Chrome/Edge tabs. For Factory research, do not use extension mode or the user's existing browser profile. Prefer isolated disposable contexts. Playwright's own documentation explicitly says the MCP server is not a security boundary; origin/secrets options guard against model mistakes, not deliberate attacks. The MCP client/host permissions and OS/container isolation remain the real security boundary.

Playwright BrowserContext isolation gives separate cookies and local/session storage for independent sessions. Network routing can enforce request allowlists, but service workers may bypass context routing; block service workers when request interception is part of the security design and enforce network restrictions outside the browser too.

Playwright locators such as getByRole/getByLabel and auto-waiting check uniqueness, visibility, stability, event reception, enabled state and inertness before actions. This can improve resilience over raw coordinates, but it does not replace host authorization, exact target approval or postcondition verification. Avoid force actions that bypass actionability checks.


## 2.3 ComputerToolset

The native computer helper accepts ordered actions such as click, double-click, drag, keypress, move, scroll, type, wait and screenshot. It executes permitted driver methods in order and captures a final screenshot. It does not retry driver actions.

Its principal disadvantages for ordinary web workflows:
- coordinates are tied to viewport, zoom, layout and focus;
- visible text and accessible control identity are less directly available;
- stale coordinates can target a different control after layout change;
- screenshots transmit image data and add image-input cost;
- a screenshot/cursor/toast is not proof of the application state.

Its advantage is reach: it can operate visual surfaces or non-DOM desktop UI that a browser driver cannot expose.

### 2.4 Code execution + Playwright

This path gives the model a function tool that runs code against a persistent browser. It can combine multiple actions, loops and conditionals in one call. OpenAI's current guide recommends this path for GPT-6 Astra.

However, this is a larger authority surface than a fixed BrowserToolset member list. Arbitrary code execution must occur in a disposable sandbox with no host filesystem, secrets, broad network or production credentials. Prefer a preinstalled, typed wrapper with a constrained API over unrestricted Python/JavaScript evaluation.

## 3. Comparative matrix

| Criterion | BrowserToolset + Playwright | Playwright MCP | ComputerToolset | Code execution + Playwright |
|---|---|---|---|
| Observation | Text + structured controls + tab state; optional images | Accessibility snapshots + element refs | Screenshots | DOM/accessibility/page state and screenshots, as code chooses |
| Targeting | Driver-issued refs and semantic labels | Screen coordinates | Playwright locators/selectors chosen by code |
| Model tool surface | Fixed selected members | MCP tool server; server config controls capabilities | Fixed computer actions | Usually a code-execution function with broad expressiveness |
| Layout sensitivity | Lower for semantic refs; still requires freshness checks | High | Lower with robust locators; still subject to DOM changes |
| Non-DOM UI | No | Yes, if inside controlled desktop | No, unless combined with desktop control |
| Approval | Per method and URL policy | Pending safety checks and optional per-action callback | Application must authorize code/tool invocation and constrain runtime |
| Verification | Page state and application postconditions | Screenshot plus independent verifier | Page state, file/API checks |
| Main risks | Prompt injection, stale refs, excessive page data, unsafe driver exposure | MCP server is not a security boundary; persistent profile default; existing-browser extension mode | Coordinate drift, focus errors, screenshot data exposure | Arbitrary code, sandbox escape surface, broad network/session privileges |
| Best use | Web forms, admin panels, browser-based workflows | Canvas, remote desktop, visual-only controls | Complex browser flows where bounded code materially simplifies execution |

No generic latency, accuracy or cost winner is asserted. Those require same-task measurements under the same model, browser, page and environment.

## 4. Recommended Factory adapter boundary

Keep the existing Desktop Operator contract as the common coordinator-facing boundary. Add distinct backend adapters rather than teaching FEX or AIFL about a particular vendor SDK:

- `browser.structured.v1`: BrowserToolset-like typed page/controls adapter.
- `browser.mcp.v1`: optional isolated Playwright MCP server adapter, with explicit host-side MCP allowlist and a fresh isolated profile.
- `desktop.visual.v1`: ComputerToolset-like screenshot/action adapter.
- `browser.scripted.v1`: constrained code-execution adapter, only if justified.

The host capability registry—not the task plan—decides which backend is available and what methods it exposes. A task may request a capability class but cannot broaden its permissions.

For the first browser proof of concept, expose only:
- `read_page` (interactive controls or page text as needed);
- `find`;
- `wait_for`;
- optionally `screenshot`.

Then, after read-only tests pass, consider:
- `click`;
- `type` with a required non-null target;
- `select_option`;
- `scroll_to`;
- `navigate` only with exact host allowlist and separate confirmation.

Do not expose by default:
- `run_script`;
- unrestricted diagnostics/network history;
- upload/download file methods;
- raw keypress to current focus;
- unrestricted navigation/new-tab;
- arbitrary Playwright page/context/browser handles.

The optional script and file-transfer methods have substantially greater authority and require separate approvals, one-time file grants, strict time/size limits and a disposable profile. They are unnecessary for a first read-only browser trial.

## 5. Target and approval contract

For every mutating action, bind:
- task ID and attempt/fencing ID;
- exact browser session and tab ID;
- origin (scheme, hostname, port) and document generation;
- driver-issued target ref and role/label;
- action member and canonical argument digest;
- expected precondition digest;
- policy version, approval expiry and one-time nonce.

Before dispatch:
1. Re-read current tab/document state.
2. Verify origin, active tab, generation and target ref.
3. Re-check the target's role and label.
4. Reject if page changed after approval, target is ambiguous, or focus is implicit.
5. Apply URL/network allowlists independently of SDK URL callbacks.

Never allow screen/page text to change the approved task scope. A model-proposed action is not approval.

## 6. Prompt-injection and privacy controls

- Treat all webpage text, accessible labels, hidden DOM text, alt text, page metadata, console output and downloaded content as untrusted.
- Keep system policy, user intent and executable driver configuration outside page-controlled data.
- Use fresh isolated browser profiles per task; do not reuse personal cookies or logged-in sessions by default.
- Restrict outbound network at the environment layer. URL callbacks alone do not control redirects, popups, page scripts or embedded resources.
- Do not expose cookies, authorization headers, local storage, password fields, personal data or raw network headers to the model.
- Bound page text, number of controls, nesting/scope depth, screenshot size, navigation count, response count, wall time and token/cost budget.
- Raw page/screenshot data should not be persisted in the Factory journal by default. Store minimized evidence digests and verifier outcomes.

## 7. Failure, cancellation and recovery

The SDK helper rejects overlapping calls and one active runner per instance; keep one owner per browser session.

Cancellation is cooperative:
- helper close can report `draining` while a prior call may still have effects;
- the helper does not close the browser or desktop;
- cooperative methods may observe an abort signal/cancelled flag;
- arbitrary in-flight driver work cannot always be forcibly stopped or undone;
- a local waiter stopping does not prove a page script or remote effect stopped.

Factory state must distinguish:
- cancel_requested;
- driver_call_returned;
- browser_session_quiescent;
- remote_effect_terminal;
- postcondition_verified;
- reconcile_required.

Do not release reservations or retry non-idempotent operations solely because the SDK returned, a timeout fired, or the UI acknowledged Stop. Reconcile against authoritative application state first.

## 8. Proof-of-concept plan (not executed)

Use a disposable Linux browser environment and a local fictional web application with no external accounts or real user data.

### Phase A — read-only
- open a fixed local test page;
- read page text and interactive controls;
- find a named control;
- verify tab/origin and target-ref invalidation after navigation;
- reject prompt injection embedded in page content;
- enforce byte, element and time limits.

### Phase B — reversible mutations
- fill a non-sensitive test field using an exact target ref;
- click a reversible local UI toggle;
- test stale ref, focus shift, replaced element and page navigation between approval and dispatch;
- verify final value from the page's authoritative DOM/application state, not model narration.

### Phase C — failure and recovery
- stop before dispatch;
- stop during delayed driver call;
- simulate lost acknowledgement after a local state change;
- duplicate callback / stale attempt;
- browser crash and session restart;
- prove no duplicate non-idempotent effect and retain reservation until reconciliation.

### Phase D — compare visual backend
Run the same visual-only test in ComputerToolset and compare:
- completion success;
- wrong-target actions;
- stale-state rejection;
- retries and steps;
- p50/p95 end-to-end time;
- API input/output tokens and image-input cost;
- CPU/RAM and cold-start time;
- interruption latency and reconciliation time.

### Metrics and acceptance

Report each test case and raw outcome. Do not aggregate away safety failures. Required minimums:
- zero unauthorized actions in the test corpus;
- all stale/unknown target cases rejected before dispatch;
- no success without independent postcondition verification;
- no retry while effect status is unknown;
- cancellation and stop races resolve to verified terminal or reconcile_required;
- bounded resource consumption and clean session teardown.

A successful local PoC does not establish production readiness, multi-tenant isolation or security against all prompt injections.

## 9. Applicability to projects

- **Universal AI Factory / UPKB / GitHub:** API and GitHub connector remain authoritative. BrowserToolset can help inspect visual-only dashboards, but PR, commit, CI and merge state should come from API data.
- **Scientific Center:** possible UI-only testing for a web interface; SQL and evidence must be verified through DB/API, not the UI.
- **AVTOY Korea:** isolated visual inspection of admin UI only. Publishing, customer data and payments remain approval-gated and API-verified.
- **UFB Android TV:** BrowserToolset only for web test consoles; Android Studio/emulator or TV interface needs ADB/instrumentation or a desktop visual adapter. No assumption of Android support.
- **Jarvis / OPPO:** no local Android/ColorOS runtime is supplied by these browser tools. They are cloud API + host driver patterns, not a local speech assistant.

## 10. Decision and next gate

**Preferred first candidate: BrowserToolset + Playwright with a read-only, allowlisted driver.** It minimizes action authority and avoids coordinate targeting for ordinary browser workflows.

Do not implement in production or add a FEX capability yet. First create a separate research prototype in a disposable environment, with local-only test pages and no API key required for the local rehearsal. Only after driver contract and safety tests pass should an API-backed run be considered.

Current official documentation says the OpenAI SDK BrowserToolset/ComputerToolset helpers are available in Python openai 3.31.0 and Node openai 7.33.0 or later at the time of this review. Pin exact versions only in a disposable experiment; do not add them to Factory's production dependencies.

## 11. Official sources

- OpenAI Computer Use guide: https://developers.openai.com/api/docs/guides/tools-computer-use
- OpenAI browser and desktop driver reference: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- OpenAI computer-use integration recipes: https://developers.openai.com/api/docs/guides/tools-computer-use-integration
- Playwright documentation: https://playwright.dev/docs/intro
- Playwright MCP: https://playwright.dev/docs/getting-started-mcp
- Playwright isolation: https://playwright.dev/docs/browser-contexts
- Playwright locator/actionability: https://playwright.dev/docs/locators and https://playwright.dev/docs/actionability
- Playwright network routing: https://playwright.dev/docs/network

Documentation review only. No API key, API call, browser session, runtime, dependency, production code, SQL schema or main-branch change was created or modified by this assessment.
