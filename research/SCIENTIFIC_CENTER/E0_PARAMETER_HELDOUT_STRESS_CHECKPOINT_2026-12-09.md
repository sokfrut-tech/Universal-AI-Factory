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


## Independent synthetic family holdout added (2026-12-09)

A second, separately implemented generator family is now included in the benchmark module:

- Family: `stratified_renewal_episode_clusters_v1`.
- Unlike the original E0 generator's Poisson inter-arrival process, this generator uses stratified renewal episode centers, clustered source/target bursts, and independent uniform background arrivals.
- Includes a linked delayed-effect case and an independent negative-control case.
- Uses the existing evaluator without modifying its discovery algorithm.
- Ground truth remains separated from observed Event attributes and is passed only to the evaluator.
- New functions: `generate_clustered_family_scenario()` and `build_family_heldout_report()`.
- New tests check family identity, separated ground truth, real evaluator execution, zero negative-control false discoveries, and absence of causal overclaims.
- The CI workflow now runs 10 independent-family seeds (20 scenario runs) and uploads both the parameter-held-out and independent-family JSON reports as a 30-day artifact.

## Current verification boundary

The independent-family code and tests have been pushed to Draft PR #42. GitHub Actions runs for the latest benchmark commits are in progress; numeric metrics and test verdicts are intentionally pending until the latest head completes. The family is independent at the generator/process level only: it is still synthetic and uses the same E0 baseline/evaluator. This is not real-world validation and does not provide event-level TEST precision/recall/F1.


## Numerical results from GitHub Actions (run 48300770487)

The 80-run parameter-held-out matrix completed successfully. These values are means across 10 seeds unless noted:

| Profile | TRAIN graph F1 | False discoveries / run | TEST Brier skill | False alerts / 1k TEST events |
|---|---:|---:|---:|---:|
| delayed_sparse | 1.000 | 0.000 | 0.9990 | 0.00 |
| delayed_dense | 1.000 | 0.000 | 0.9999 | 0.00 |
| delayed_missing_duplicate | 1.000 | 0.000 | 0.5650 | 135.84 |
| delayed_severe_missing | 1.000 | 0.000 | 0.4257 | 186.86 |
| latent_common_cause_dense | 0.000 | 1.000 | 0.7591 | 80.56 |
| negative_control_dense | 1.000* | 0.000 | 0.0000 | 0.00 |
| regime_shift_early | 1.000 | 0.000 | 0.8337 | 0.00 |
| regime_shift_late | 0.100 | 0.000 | 0.0503 | 0.00 |

* For the negative control, F1=1.0 is the evaluator's correct empty-graph convention when no hypothesis is discovered and no ground-truth edge exists; it must not be interpreted as positive-edge detection accuracy.

Additional observations:
- Causal overclaims: **0 across all 80 runs**.
- Negative-control false discoveries: **0**.
- Both regime-shift profiles had a **1.0 detection rate**, but late regime-shift graph recovery was weak (mean TRAIN graph F1 0.10).
- Missing/duplicate corruption preserves graph discovery in this synthetic setup but causes a substantial false-alert burden in TEST windows.
- The dense latent-common-cause family produces one false discovery per run on average. This is a material confounding weakness, not a pass.
- The Brier skill for negative control is 0 because there are no discovered hypotheses to forecast; not a model-quality score.

## Independent generator-family results (run 48300770487)

A separate renewal-cluster generator was evaluated on 10 seeds (3001–3010), 20 runs:
- Negative-control false discoveries: **0**.
- Negative-control causal overclaims: **0**.
- Linked-case mean TRAIN graph F1: **1.000**.
- Linked-case mean TEST Brier skill: **0.7734**.
- Causal overclaims across both conditions: **0**.

This is a genuine generator/process-family holdout relative to the original Poisson generator, but remains synthetic and uses the same E0 baseline/evaluator. It is not external data validation.

## Workflow artifact storage correction

The first run with result artifacts failed only at the upload step because the GitHub Actions artifact storage quota was exhausted; both benchmark commands and tests had completed successfully. The workflow now writes concise tables and metrics to `$GITHUB_STEP_SUMMARY` and no longer requires artifact storage. A later run on the next head is used to verify this correction.


## Final CI and repository handoff update

The workflow was corrected after two infrastructure issues:
1. GitHub Actions artifact storage quota was exhausted. Result JSON uploads were removed; benchmark metrics are now written directly to the Actions job summary and logs.
2. The independent-family report was initially written with an escaped literal newline, which made the follow-up JSON reload invalid. The workflow now emits the family summary directly from the in-memory report.

Latest full verification on commit `de4cf705676342af5aea02fbca9b2b0fe3f09f2b`:
- [E0 parameter stress + independent family holdout — SUCCESS](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48300944093); both contract tests and both benchmark commands passed.
- [Standard E0 held-out benchmark — SUCCESS](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48300944196).
- [Factory Core & Scientific Center Tests — SUCCESS](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48300944304).

The subsequent PR commits only updated checkpoint documentation and UPKB indexes. Current PR #42 head is `9ca8e71aaaf079db74e074e32262182f34192892`, still OPEN / DRAFT / NOT MERGED. Base main remains `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`.

The UPKB Factory project checkpoint and CHECKPOINT_INDEX now reference this benchmark checkpoint. No production pipeline code or main-branch files were changed.


## Latest numeric rerun and CI diagnosis (2026-12-09 12:24 UTC)

The latest E0 stress run at PR head `1df32ff7345af0487ae9a919e592c7e38c172740` completed successfully:
- [Parameter stress / independent-family run 48301267815](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48301267815).
- 80 parameter-held-out runs (seeds 2001–2010; 8 profiles) and 20 independent-family runs (seeds 3001–3010; linked + negative-control conditions).
- Independent family: negative-control false discoveries 0; negative-control causal overclaims 0; linked-case mean TRAIN graph F1 1.0000; linked-case mean TEST Brier skill 0.7734; causal overclaims 0 across both conditions.

The latest 80-run profile summary from the workflow log:

| Profile | TRAIN graph F1 | False discoveries / run | TEST Brier skill | False alerts / 1k TEST events |
|---|---:|---:|---:|---:|
| delayed_dense | 1.0000 | 0.0000 | 0.9999 | 0.00 |
| delayed_missing_duplicate | 1.0000 | 0.0000 | 0.5650 | 135.84 |
| delayed_severe_missing | 1.0000 | 0.0000 | 0.4257 | 186.86 |
| delayed_sparse | 1.0000 | 0.0000 | 0.9990 | 0.00 |
| latent_common_cause_dense | 0.0000 | 1.0000 | 0.7591 | 80.56 |
| negative_control_dense | 1.0000* | 0.0000 | 0.0000 | 0.00 |
| regime_shift_early | 1.0000 | 0.0000 | 0.8337 | 0.00 |
| regime_shift_late | 0.1000 | 0.0000 | 0.0503 | 0.00 |

`regime_shift_late` detection rate was 1.0, but its TRAIN graph F1 was only 0.10 (mean); localization error averaged 14.64 seconds. This confirms detection is not equivalent to accurate graph recovery. `latent_common_cause_dense` generated one false discovery per run on average. Missing/duplicate corruption produced 135.84 and 186.86 false alerts per 1,000 TEST events in the two corrupted profiles. These are concrete failure modes and remain open.

`negative_control_dense` TRAIN graph F1=1.0 uses the evaluator's empty-graph convention; it is not positive-edge detection accuracy. Its TEST Brier skill of zero is not a model-quality score because there are no discovered hypotheses.

### CI regression and repair

The benchmark workflows passed at the same PR head, but two separate CI checks failed:
- Factory Core & Scientific Center Tests run [48301267894](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48301267894).
- UPKB validation run [48301267890](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48301267890).

Root cause from the actual job logs: `UPKB/INDEX/CHECKPOINT_INDEX.json` pointed the checkpoint record at the Markdown narrative report. The UPKB validator loads checkpoint-index targets as JSON and validates them against `checkpoint.schema.json`; this caused the index validation failure and one fixture test failure. No E0 algorithm/test failed.

Repair applied on this Draft PR branch:
- Added schema-valid JSON checkpoint at `UPKB/PROJECTS/UNIVERSAL_AI_FACTORY/E0_PARAMETER_HELDOUT_STRESS_CHECKPOINT_2026-12-09.json`.
- Updated the CHECKPOINT_INDEX record to point to that JSON file.
- The detailed Markdown report remains a supporting research document, not a schema checkpoint.

The fix has been pushed, but the new validation/Core CI runs must pass before this issue can be marked VERIFIED.


## Event-level TEST label contract and metrics (2026-12-09)

A versioned evaluator-only sidecar contract was added for the independent renewal-cluster family:
- Contract version `1.0.0`, label unit `target_event`, target type `target.y`.
- Every observed target event has exactly one boolean label in `ground_truth.event_label_contract.labels`.
- Linked cluster target events carry a sidecar `cause_event_id` pointing to a prior source event in the same generated episode; background targets are negative. Negative-control target events are all negative.
- Labels are stored only in `ScenarioBundle.ground_truth`; no label fields are added to observed Event attributes. The discovery algorithm and prediction rule never receive the sidecar labels.
- Hypotheses are discovered on TRAIN only. For each chronological TEST target event, the predictor emits positive if an observed prior source event falls in the TRAIN-discovered hypothesis lag interval `(lag_low, lag_high]`. TEST labels are read only after predictions are fixed.
- The evaluator validates exact target-label coverage and rejects duplicate/unknown event IDs or unsupported label contracts.
- Event-level TEST confusion matrix and precision/recall/F1 are now reported separately from TRAIN graph metrics and trigger-level Brier scores.

Initial 10-seed independent-family run [48305059551](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48305059551), 20 total scenarios:
- Linked cases: mean event-level TEST precision **0.9944**, recall **0.9938**, F1 **0.9939**.
- Linked-case mean TRAIN graph F1: 1.0000; mean TEST Brier skill: 0.7734.
- Negative controls: zero false discoveries and zero causal overclaims.
- Negative-control event-level precision/recall/F1 are all 1.0 under the empty-positive-class convention because there are no positive labels and no positive predictions. These values must **not** be read as positive-class detection accuracy; the evaluator now emits explicit `empty_positive_class` and `empty_positive_prediction_set` flags.
- Both conditions had zero causal overclaims.

This is a held-out event-level metric within a separately implemented synthetic generator family, not external/real-world validation. The labels are generated by the simulator's known parent-episode mechanism. The same E0 discovery/evaluator implementation is used; independent algorithm/evaluator replication remains future work.

### Verification status

The initial event-level metric run and contract tests passed on an earlier implementation head. The empty-class flags and explicit tests for their semantics were added afterwards; full Core/Scientific Center, UPKB and benchmark CI on the latest PR head is still pending. Do not mark the new event-level checkpoint VERIFIED until those latest checks pass.


## Continuation checkpoint — 2026-12-09 20:17 UTC

- Latest PR #42 head at code verification: `49dd105c6ec8bc37c9c38355d6111c8a2b1a6639`; report-only follow-up commit: `3cc50c20e4e3ebb6a3d4c325c582194fa9709535`.
- PR #42 remains OPEN / DRAFT / NOT MERGED. Factory main remains `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`.
- Latest stress workflow [#48395868214](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48395868214) SUCCESS: 5/5 benchmark tests, 80 parameter-held-out runs and 20 independent-family runs.
- Latest Factory Core & Scientific Center [#48395868301](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48395868301) SUCCESS; UPKB validation [#48395868338](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48395868338) SUCCESS.
- Independent-family linked TEST target-event metrics after label hardening: precision 0.9944, recall 1.0000, F1 0.9971 (means over 10 seeds). Negative control: positive-class precision/recall/F1 undefined because zero positive labels; false graph discoveries 0; causal overclaims 0.
- Observed event attributes are now empty. Episode/member/process metadata and causal attribution remain only in the evaluator-side ground-truth sidecar. Positive labels require a prior source event with lag strictly in (10,14] seconds.
- Parameter matrix findings: 80 runs; latent common-cause profile has undefined positive graph F1 and 1 false graph discovery/run, plus 80.56 false alerts/1,000 TEST events; missing/duplicate profiles have 135.84 and 186.86 false alerts/1,000 TEST events; late regime-shift profile mean TRAIN graph F1 0.10 and TEST Brier skill 0.0503.
- Full raw benchmark JSON artifact was not retained due Actions artifact storage exhaustion; reproducible aggregates are present in workflow logs and committed report `research/SCIENTIFIC_CENTER/E0_INDEPENDENT_FAMILY_AND_PARAMETER_STRESS_RESULTS_2026-12-09.md`.
- Next work: independent evaluator implementation; test event-label tampering/coverage and strict lag boundary; strengthen correlated-confounder and missing-data profiles. No real-world validation claims.



## Independent reference scorer checkpoint — 2026-12-09 20:20 UTC

- Added `scientific_center/e0_independent_event_audit.py`, a separate reference implementation that recomputes TEST target-event predictions and confusion metrics from the sidecar labels, TRAIN-discovered hypotheses and observed history. It does not import or call the E0 evaluator's event-level scorer.
- Added a differential test that compares independent TP/FP/FN/TN and precision/recall/F1/specificity/accuracy against E0 on a held-out linked cluster-family scenario; it also removes one sidecar label and verifies strict label-coverage rejection.
- First run failed only because test import order referenced `event_intelligence` before the benchmark module inserted the prototype source path. Fixed in commit `ed8ea18acda65a0a37293029f135d6d82f710350`; no evaluator algorithm change was required.
- Latest stress run [#48396533019](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396533019): SUCCESS, **6/6 tests**, 80 parameter-held-out runs and 20 independent-family runs.
- Latest Factory Core & Scientific Center [#48396532979](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396532979): SUCCESS.
- Latest E0 standard benchmark [#48396532976](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396532976): SUCCESS.
- Latest UPKB validation [#48396533029](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396533029): SUCCESS.
- Latest linked-case event TEST means unchanged: precision 0.9944, recall 1.0000, F1 0.9971; negative-control positive-class metrics undefined, zero false graph discoveries and zero causal overclaims.
- Current code verification head: `ed8ea18acda65a0a37293029f135d6d82f710350`. Subsequent changes, if any, must trigger fresh checks before claiming latest head green.


## Final branch readback — 2026-12-09 20:21 UTC

- Latest code-tested head: `ed8ea18acda65a0a37293029f135d6d82f710350`; all four workflows passed on that exact head: stress #48396533019, Factory Core #48396532979, standard E0 #48396532976, UPKB #48396533029.
- Latest PR head after report/checkpoint documentation-only commits: `8628fe08ec7733826858fb9a5fa1dea90af79b1a`. No source code changed after the green code-tested head.
- PR #42 remains open Draft and unmerged. Main unchanged at `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`.


## Exact PR-head verification refresh — 2026-12-11

- PR #42 latest verified head before this checkpoint append: `3b6f34d1c1a4b4bd1744e34a419b6ae73f78a55e`; PR remains OPEN / DRAFT / NOT MERGED.
- Base main remains `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`.
- E0 parameter/family stress [#48633831223](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831223): SUCCESS; **7/7 tests**, 80 parameter-held-out runs and 30 independent-family runs.
- Factory Core & Scientific Center [#48633831275](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831275): SUCCESS.
- UPKB validation [#48633831216](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831216): SUCCESS.
- Standard E0 held-out [#48633831456](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831456): SUCCESS.

### Independent family, 30-run summary

- 10 independent negative controls: 0 false graph discoveries; 0 causal overclaims; no positive-class TEST metrics because there are no positive labels or predictions.
- 10 latent common-cause cases: 10 false graph discoveries total (1.0/run), TEST event-level precision 0.0, 75.0 false alerts per 1,000 TEST events, zero explicit causal-overclaim counter.
- 10 direct-linked cases: mean TEST event-level precision 0.9944, recall 1.0000, F1 0.9971; mean TEST Brier skill 0.7734; mean TRAIN graph F1 1.0000.
- The latent-common-cause failure is retained as a visible limitation. The baseline outputs a predictive association with `causal_identifiable=false`; it does not make a causal claim, but its direct-edge benchmark false discovery is real and must not be hidden.

The UPKB JSON checkpoint and `CHECKPOINT_INDEX.json` were refreshed to this exact-head evidence. Raw JSON files are still not uploaded because the repository Actions artifact quota is exhausted; all aggregate values above were parsed from the successful run log.
