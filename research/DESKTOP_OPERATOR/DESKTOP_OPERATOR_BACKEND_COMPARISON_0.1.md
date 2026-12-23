# Desktop Operator backend comparison — 0.1

Date: 2026-12-20
Status: documentation research; no backend selected or implemented.

## 1. Decision summary

Do not build one universal desktop driver. Keep the Desktop Operator contract stable and add narrow, platform-specific adapters only where a documented API exists and the use case cannot be handled more reliably through a service API or CLI.

Preliminary backend order by surface:
1. Web application: Playwright, when the target is an owned/testable browser context and DOM access is allowed.
2. Android app / Android TV: ADB for device management plus UI Automator / instrumentation for UI tests; not a general desktop operator.
3. Windows native desktop: Microsoft UI Automation (UIA), subject to provider support and process/session boundaries.
4. macOS native desktop: Accessibility API / AXUIElement, subject to app accessibility support and OS permission.
5. Linux desktop: AT-SPI2, subject to accessibility bus/session availability and toolkit implementation.
6. Visual-only fallback: supervised human-visible interaction. Do not silently downgrade from a semantic API to coordinates.

This ordering is a starting point, not a benchmark or universal ranking.

## 2. Backend comparison

| Backend | Best scope | Semantic targeting | Important constraints | Factory fit |
|---|---|---|---|---|
| Playwright | Web pages in supported browser contexts | Role, label, text, placeholder, test ID; CSS/XPath available | DOM/web only; selectors may be ambiguous or unstable; browser permissions and origin scope still needed | Strong candidate for controlled web tests |
| Android UI Automator | UI tests across Android apps/system UI | Predicate/selector-based UI element discovery | Current modern 2.4 API is under development; test framework, not unrestricted production control; device/OS compatibility must be tested | Strong for UFB/Jarvis test automation |
| ADB | Device shell, install, logs, file transfer, state inspection | Device/package/process-level commands, not semantic UI selectors | Powerful device control; host capability must strictly allowlist commands and targets; destructive commands denied by default | Authoritative device test/diagnostic channel, not a generic GUI adapter |
| Windows UI Automation | Native Windows controls | Accessibility tree, control type/name/properties and patterns | Apps may expose incomplete providers; UIA does not communicate between processes started by different users via Run as | Best documented native Windows candidate |
| macOS AXUIElement | Native macOS accessible apps | Accessibility object hierarchy, properties and actions | Requires appropriate user permission; app may return NotImplemented or expose incomplete accessibility tree | Native macOS candidate with permission gating |
| Linux AT-SPI2 | Linux desktop apps exposing accessibility | Accessible object tree, roles, names, states, events and actions | Separate accessibility D-Bus; depends on session and toolkit support; not all apps expose full semantics | Candidate for supported GNOME/GTK desktop sessions |

## 3. What the official docs establish

### Playwright
The official locator guidance recommends user-facing semantic locators such as role and label, and explicit test IDs. Locators are resolved at action time, helping tolerate re-rendering. Before actions, Playwright checks uniqueness, visibility, stability, event reception, enabled state and inertness; timeout causes the action to fail rather than blindly continue.

Important limits:
- Auto-waiting is not proof of the business postcondition.
- Role/text selectors can still be ambiguous; require exactly one intended target.
- CSS/XPath tied to DOM structure can be brittle.
- The backend operates on web content, not arbitrary native desktop windows.
- Browser context, origin, downloads, file upload and authentication state need separate capability restrictions.

Factory conclusion: preferred web UI test adapter where API is unavailable, but API/connector remains preferred for business operations and verification.

### Android UI Automator and ADB
Android's current UI Automator documentation describes UI Automator 2.4 as a modern Kotlin-friendly DSL for UI tests, with predicate-based element finding and explicit app-state control. The documentation labels this API as under development and recommends it for new UI tests. It can interact with app and system UI from outside the target app process.

Android's accessibility testing documentation describes inspecting semantics trees and selectors. This supports stable semantic test targets when the app exposes accessibility semantics.

ADB is a separate device-management channel, not an accessibility selector framework. Its power means the host must expose narrow typed operations rather than arbitrary shell access.

Factory conclusion:
- Use UI Automator/instrumentation for repeatable Android UI tests.
- Use ADB for device identity, package state, logs, controlled install/test deployment and file/checksum verification.
- Do not let a generic desktop task translate arbitrary text into adb shell commands.
- For UFB, verify transferred bytes by hashes and receiver state through app/device evidence; a success toast is insufficient.
- For Jarvis, test Compose semantics, VoiceInteractionService/AccessibilityService behavior and logs on the real OPPO device; desktop operator is not the mobile runtime.

### Windows UI Automation
Microsoft documents UIA as an accessibility framework providing programmatic access to most desktop UI elements, used by assistive technologies and automated test scripts. The framework maps different UI toolkits to a common automation view. A documented boundary: UIA does not enable communication between processes started by different users through Run as.

Factory conclusion:
- Resolve app identity, process/session and window before selecting controls.
- Treat missing providers, custom-drawn controls and cross-user/elevated windows as unsupported unless separately tested.
- Never fall back to blind keystrokes or coordinates after UIA cannot resolve a control.

### macOS Accessibility
Apple documents AXUIElement as the reference to an accessible UI object. Accessibility objects expose hierarchy, location, properties and supported actions; they can also send notifications for state changes. The API can return errors including NotImplemented when an application does not support a requested accessibility operation.

Factory conclusion:
- Require explicit OS permission and exact target app identity.
- Treat unsupported accessibility attributes/actions as capability unavailable.
- Use a separate verifier for file hashes, app state, API result or test output.

### Linux AT-SPI2
GNOME documents AT-SPI2 as a D-Bus accessibility interface used by assistive technologies to inspect UI and perform actions; the accessibility bus is separate from the ordinary session bus. The availability and completeness of exposed objects depend on the session and toolkit integration.

Factory conclusion:
- Detect accessibility bus and app support before admitting a task.
- Restrict adapter to the active user session and approved app.
- Do not assume every toolkit/app exposes a complete or stable semantic tree.
- Treat unsupported objects and missing actions as fail-closed, not a reason to use global input injection.

## 4. Cross-backend common denominator

A common contract should expose only these operation classes:
- observe_target;
- inspect_accessible_tree;
- resolve_target;
- activate_control;
- set_text (only in approved fields; secret values handled by separate secure input channel);
- select_option;
- scroll_within_target;
- navigate_within_allowlist;
- capture_minimized_evidence (off by default);
- request_cancel;
- query_action_state.

Do not expose a generic `execute(command)`, `run_script(source)`, `send_keys(arbitrary)`, or unrestricted filesystem operation.

Every adapter must report:
- exact platform/backend/version;
- app identity and session/window identity;
- resolved target identity and uniqueness;
- action request/acknowledgement state;
- last known in-flight operation;
- cancellation capability and evidence of quiescence;
- observation/evidence references;
- unsupported or ambiguous conditions.

## 5. Backend-specific failure tests

### Playwright
- element matches 0, 1 or 2+ nodes;
- page re-render between resolution and action;
- overlay intercepts click;
- navigation redirects outside allowlist;
- download/upload dialog appears unexpectedly;
- click returns but backend state does not change;
- lost acknowledgement after a form submission.

### Android
- device disconnects during UI action;
- activity/process restarts between observation and action;
- system permission dialog appears;
- UI hierarchy omits a custom Compose view;
- rotation, density or display size changes;
- ADB transport reconnects and stale serial is reused;
- package install succeeds but app fails to launch;
- transfer reports success but file digest differs.

### Windows
- app uses custom-drawn control with no UIA provider;
- UIA element becomes stale;
- elevated window belongs to another user/session;
- modal dialog changes focus;
- app hangs while provider call is in progress;
- process exits but a child process remains.

### macOS
- permission revoked during task;
- target app lacks an accessible action;
- AX element becomes invalid after re-render;
- app is sandboxed or remote and not visible to the accessibility client;
- user switches Spaces or display arrangement.

### Linux
- accessibility bus is absent or restarts;
- application does not register with AT-SPI;
- object tree changes during action;
- toolkit exposes incomplete roles/actions;
- session locks or user switches;
- D-Bus timeout leaves action state uncertain.

Across all backends, cancellation must be tested after dispatch and before acknowledgement. If quiescence cannot be proven, return reconcile_required and retain the reservation.

## 6. Proposed implementation sequence

No implementation is authorized by this research note. If later approved, use this order:

1. Contract conformance harness with a fake adapter and deterministic crash/interrupt injection.
2. Playwright adapter for a controlled non-production web fixture; validate correlation, target uniqueness, approvals and independent postconditions.
3. Android test adapter for UFB/Jarvis test environment using UI Automator + narrowly scoped ADB; never arbitrary shell execution.
4. One native desktop adapter selected by actual need (Windows UIA or macOS AX), not both by default.
5. Linux AT-SPI only if a supported Factory host requires it.
6. Visual operator only as an explicit supervised fallback, with separate approval and reconciliation semantics.

Acceptance criteria before production:
- capability denial tests pass for every backend;
- no generic command/script escape hatch;
- cancellation/uncertain-state tests pass on real platform;
- no duplicate non-idempotent side effect on acknowledgement loss;
- verifier evidence is independent from action acknowledgement;
- platform/version support matrix documented;
- privacy and permission behavior tested;
- resource and action bounds enforced.

## 7. Research limitations

- No backend was installed, built, benchmarked or run against a real desktop/device in this task.
- API documentation establishes intended interfaces, not complete behavior for every app, toolkit or OS version.
- Playwright auto-waiting, Android UI Automator, Windows UIA, macOS AX and Linux AT-SPI do not share identical semantics; the common contract must preserve backend-specific capabilities rather than pretend they are interchangeable.
- No conclusion is made about relative speed, memory footprint or reliability. That requires a same-task benchmark and failure-injection suite.

## 8. Official references

- Playwright locators: https://playwright.dev/docs/locators
- Playwright actionability / auto-waiting: https://playwright.dev/docs/actionability
- Playwright navigation: https://playwright.dev/docs/navigations
- Android UI Automator 2.4: https://developer.android.com/training/testing/other-components/ui-automator
- Android accessibility testing / UI Automator Viewer: https://developer.android.com/guide/topics/ui/accessibility/testing
- Microsoft UI Automation overview: https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-uiautomationoverview
- Apple AXUIElement: https://developer.apple.com/documentation/applicationservices/axuielement_h
- GNOME AT-SPI2 API: https://docs.gtk.org/atspi2/
- GNOME AT-SPI bus architecture: https://github.com/GNOME/at-spi2-core/blob/main/bus/README.md
