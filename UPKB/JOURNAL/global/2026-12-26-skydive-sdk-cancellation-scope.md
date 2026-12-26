# Skydive SDK cancellation scope follow-up — 2026-12-26

Compared official OpenAI Python tags v3.74.1, v3.75.0 and v3.76.1. Exact blob hashes show BrowserToolset `browser.py` and `_tool_lifecycle.py` unchanged across all three tags. Responses tool runner and retry files changed in 3.75.0 and remain at the same blobs in 3.76.1.

Upstream commit `2e6187e21368ab838aa9d866517fe7908d441644` fixes ResponsesToolRunner retry cancellation: a stop during backoff now prevents a subsequent POST. This is distinct from BrowserToolset post-handler cancellation; it does not roll back an already-dispatched browser action or provide a missing final browser state.

Research note: `research/SKYDIVE/BROWSERTOOLSET_SDK_3_74_1_TO_3_76_1_CANCELLATION_SCOPE_0.1.md`.

Verification: static source/tag comparison and upstream commit diff only. No package installation, SDK runtime, browser, Playwright, API key or live API request. PR #79 remains Draft/research-only.
