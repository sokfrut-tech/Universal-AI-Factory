# Skydive BrowserToolset file-effect receipts — 2026-12-26

Pinned v3.76.1 source review found a closed `BrowserFileOutcome` union for opt-in upload/download: valid pairs completed/completed, refused/none, unknown/unknown, interrupted/none or interrupted/unknown, plus independent cleanup state. File methods require a task-scoped caller-issued grant and separate approval. SDK docs explicitly say file completion does not prove a later business action.

This provides a useful narrow receipt shape for Factory's effect ledger, but not a general exactly-once mechanism. Preserve effect and cleanup independently; unknown remains reconcile-required; subsequent business action needs its own receipt/postcondition.

Also re-confirmed cooperative cancellation: driver calls may continue/effect state after cancellation; `draining` requires awaiting the original call. SDK source accepts keyword-only or positional-or-keyword cancelled parameters, while docs recommend keyword-only; Factory should use the stricter keyword-only contract.

Details: `research/SKYDIVE/BROWSERTOOLSET_FILE_EFFECT_RECEIPTS_AND_CANCELLATION_0.1.md`. Static source/docs review only, no SDK runtime.
