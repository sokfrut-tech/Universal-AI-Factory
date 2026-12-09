# E0 parameter-held-out stress checkpoint — 2026-12-09

## Scope

This checkpoint records the first executable parameter-held-out stress pass added to the existing Scientific Center E0 benchmark work. It extends the existing evaluator; it does not create a new FRA specification and does not change production pipeline behavior.

## Implemented on the Draft PR branch

- `scientific_center/e0_stress_benchmark.py`
  - Eight explicit parameter profiles across the existing E0 synthetic scenario families.
  - Sparse and dense event rates.
  - Missing/duplicate observation faults (30% missing + 40% duplicate; separate 45% missing profile).
  - Dense latent-common-cause case.
  - Early and late regime shifts (change fractions 0.30 and 0.70).
  - Reproducible seed input and machine-readable JSON output.
- `tests/test_scientific_center_e0_stress_benchmark.py`
  - Seed parser validation.
  - Profile coverage checks.
  - Real evaluator executions and separation of TRAIN graph metrics from TEST-window forecast metrics.
- `.github/workflows/scientific-center-e0-parameter-stress.yml`
  - Runs the contract tests and a 10-seed matrix (seeds 2001–2010; 8 profiles per seed; 80 total scenario runs).

## Verification evidence

- Parameter stress workflow: run [48278267426](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48278267426), completed successfully.
- Stress benchmark contract tests: passed in that workflow.
- 10-seed / 80-run benchmark command: completed successfully in that workflow.
- Factory Core & Scientific Center Tests: run [48278267234](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48278267234), completed successfully.
- Existing standard 30-seed benchmark: run [48278267255](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48278267255), completed successfully.

The Actions job-level result is available, but its console log/printed numerical profile summary was not retrievable through the connected GitHub read interface during this checkpoint. Therefore this document deliberately records no unverified aggregate metric values. The workflow output remains the source of the numeric results; a later checkpoint should copy those values only after direct log retrieval.

## Metric interpretation and limitations

- `train_graph_metrics` are discoveries made from TRAIN events matched against scenario-level evaluator truth. They are not TEST-window precision/recall/F1.
- `test_window_metrics` (Brier Skill, false alerts per 1,000 TEST events, and lead time) use the chronological TEST partition; calibration uses TRAIN plus VALIDATION.
- Regime-shift detection and localization use the full series and are not held-out-only metrics.
- The experiment is parameter-held-out within the existing deterministic synthetic scenario families. It is not independent scenario-family validation, not real-world validation, and not evidence of production readiness.
- The generator's scenario-level truth currently has no per-event causal attribution map. Genuine event-level TEST precision/recall/F1 requires a separately generated evaluator-only event-label/edge-activity contract and a leakage audit before implementation.

## Repository state at checkpoint

- Base `main`: `ac365f986b9cdae3f18bf32bc68a7d62d19801aa` (unchanged by this work).
- Work remains on Draft PR #42; do not merge without explicit approval.
- No live data, production behavior, task ledger, or main-branch code was changed.
