# REPORT: Jarvis Early Token / Inference Crash Fix

- **Status:** `NEEDS_DEVICE_TEST`
- **Target Repo & Branch:** verified APK source is `sokfrut-tech/Gemeni`, base `feat/jarvis-drawer-ui-and-ogam-features` at `3b49e19e59e10eee05a54b33179f0400336fee78`; fix branch `fix/jarvis-oppo-early-inference-crash-2026-12-03` (head `88aae61bf25bd2f917c3d37baeb638596060dac2`), Draft PR #188
- **Factory Sync:** `sokfrut-tech/Universal-AI-Factory`; no matching Jarvis early-token task was present in `coordination/claude/inbox/`. No inbox file was overwritten. This report is saved at `coordination/claude/outbox/REPORT_jarvis_early_token_crash.md`.

## Affected Files
- `app/src/main/cpp/jarvis_llama_jni.cpp`
- `app/src/main/java/com/jarvis/breeno/assistant/core/LlamaCppReasoningProvider.kt`
- `app/src/main/java/com/jarvis/breeno/assistant/core/JarvisDiagnostics.kt`
- `app/src/main/java/com/jarvis/breeno/assistant/ui/JarvisRuntimeController.kt`
- `app/src/main/java/com/jarvis/breeno/assistant/core/JarvisCognitiveKernel.kt`
- `app/src/test/java/com/jarvis/breeno/assistant/core/JarvisCognitiveKernelTest.kt`

## Root Cause
- The supplied APK was identified exactly: SHA-256 `dfba7e4728783e0d98e40170502b9aea0c21228477ef0d2d6415ae1784a0ff97` matches `Build Jarvis #342`, branch `feat/jarvis-drawer-ui-and-ogam-features`, commit `3b49e19e59e10eee05a54b33179f0400336fee78`. This is the verified APK source; the named `RussSearchOPPO` repository was not the source of this exact artifact.
- **Confirmed retry defect:** the local generation deadline was surfaced as a generic `IllegalStateException`. The runtime controller's generic kernel-error fallback could invoke the same local llama provider again, repeating the expensive inference attempt. The earlier proposed no-retry change in PR #170 was closed without merge and was absent from the verified APK branch.
- **Likely native contributor, not yet proven on PGEM10:** the verified APK allowed configurable Vulkan GPU layers. Its CPU fallback covered model/context initialization failure, not a later device-driver failure during graph execution. The abort callback is intended for CPU graph execution; Vulkan offload can prevent the deadline from interrupting a problematic in-flight decode. The supplied report has no crash signal or native stage trace, so the exact signal (`SIGSEGV`, `SIGABRT`, `SIGILL`, or OOM kill) cannot be asserted.
- **Confirmed diagnostics defect:** `JarvisDiagnostics` kept events only in process memory and did not persist/flush them. Therefore an app process exit could leave the exported report with `events_count=0`, even when events had been recorded.
- The existing UI bridge already marshals token/status updates to the Android main thread. The fix additionally makes the provider callback references visible across threads.

## Changes Made
- Forced the Android llama.cpp path to `n_gpu_layers=0` pending physical-device Vulkan validation. This is a conservative stability setting, not a claim that Vulkan is permanently unsupported.
- Kept `n_batch=128` and `n_ubatch=128`; added a reduced-`n_ctx` retry when context allocation fails, after the existing FlashAttention/Q8 KV attempt and F16 fallback.
- Kept the native abort callback on the target context and added it to the speculative draft context. Added a native-entry stage marker; native prefill/decode/first-token stage timing remains available in logcat.
- Added `LocalInferenceTimeoutException` and `LocalInferenceResourceException`; the controller no longer retries the same local provider after a deadline, model/context allocation failure, or OOM. Direct fallback is restricted to COOL/WARM device states so it cannot bypass the resource guard while HOT/CRITICAL. Added unit tests for timeout, resource/OOM no-retry, thermal gating, and recoverable fallback.
- Made token/status/stall callback references volatile for cross-thread visibility.
- Added an app-private, bounded diagnostic event log. Critical events are flushed and `fd.sync()` is called before JNI generation entry and when the first token callback arrives. The diagnostic report now includes recent events and the requested device/build fields.
- No local workstation paths or secrets were added. Existing build workflow and Factory inbox files were not modified.

## Verification & Device Checks (`OPPO PGEM10`)
- Baseline exact APK Build Jarvis #342 completed successfully: APK build, JVM tests, native compatibility checks, and Android emulator smoke passed. This did not run real GGUF inference on PGEM10.
- Fix is in Draft PR #188. Fresh exact-head CI run #345 is in progress for head `88aae61bf25bd2f917c3d37baeb638596060dac2` ([Build Jarvis #345](https://github.com/sokfrut-tech/Gemeni/actions/runs/47149212402)); secret scanning passed, CodeQL and Android build/tests are still running. No merge or release readiness is claimed.
- Physical test required on `PGEM10`, Android SDK 36:
  1. Install the APK artifact from the successful PR #188 build.
  2. Keep CPU-safe mode active; select a verified small GGUF and use a conservative context (1024–1536 tokens).
  3. Send a short text request such as `Привет`.
  4. Export diagnostics and confirm `generation.native_enter` is present; if generation succeeds, confirm `generation.first_token` and `generation.native_return`.
  5. If the process exits, capture `adb logcat -b crash -d` and ordinary `JarvisLlama` logcat around the same attempt. A persisted `generation.native_enter` without `generation.first_token` narrows the failure to the native prefill/decode path.
  6. Repeat with a second short prompt and confirm no duplicate local attempt follows a timeout.
- **Acceptance gate:** no device-level `DONE` until the above test passes on the physical PGEM10 and the crash buffer contains no new Jarvis native crash.


## 2026-12-03 — OPPO crash-isolation follow-up (PR #189)

Physical-device report from OPPO PGEM10 / Android SDK 36 / arm64-v8a, app 0.54:
- Persistent diagnostics show provider/model verification/load, history/memory/documents lookup and prompt build all complete.
- Last event is `generation.native_enter` at 20:32:41.794 (+846487 ms); no `generation.first_token` or `generation.native_return` is recorded.
- A new diagnostics session begins at 20:34:10.674, about 89 seconds later. This is consistent with the app process restarting while the synchronous native call is active; the report alone does not distinguish native crash from OS kill.
- Selected model shown in app status: Dolphin 3.0 Qwen2.5 0.5B (Быстрая). Free RAM at report time: 5072 MB; temperature level 0. This snapshot is after restart, not necessarily peak inference memory.

Created diagnostic-only draft PR: https://github.com/sokfrut-tech/Gemeni/pull/189 (base: PR #188 fix branch; 2 files changed).
- Disable draft/speculative model loading for isolation (single target GGUF).
- Reduce llama context n_batch/n_ubatch and generation batch cap from 128 to 32.
- Add native log markers immediately before/after first prefill decode and first sampler call.
- No production merge and no claim of fix. CI run had not appeared at checkpoint time; physical OPPO validation still required.
