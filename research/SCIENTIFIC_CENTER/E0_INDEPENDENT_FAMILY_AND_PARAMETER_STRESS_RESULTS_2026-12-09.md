# Scientific Center E0 — Parameter and Independent-Family Holdout Results

Date: 2026-12-09  
PR: [#42](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/42) (Draft; not merged)  
Evidence run: [Scientific Center E0 Parameter-Held-Out Stress #48305339967](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48305339967)  
Core validation: [Factory Core & Scientific Center Tests #48305339910](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48305339910)

## Status

- Stress benchmark contract tests: **5/5 passed**.
- Existing parameter-held-out evaluation: **80 runs** (8 profiles × seeds 2001–2010).
- Independent generator-family evaluation: **20 runs** (10 seeds × linked / negative-control cases).
- Factory Core, Event Intelligence E0 pytest, UPKB contract tests: **passed** on the same PR merge checkout.
- These are synthetic offline experiments. They do not establish real-world generalization or production readiness.

## Parameter-held-out results

The table reports mean metrics over 10 seeds per profile. TRAIN graph F1 is discovery-level graph matching against scenario truth; it is **not** event-level TEST F1. Brier skill and false alerts are chronological TEST-window metrics.

| Profile | TRAIN graph F1 | False discoveries | TEST Brier skill | False alerts / 1k TEST events |
|---|---:|---:|---:|---:|
| delayed_dense | 1.0000 | 0.0000 | 0.9999 | 0.00 |
| delayed_missing_duplicate | 1.0000 | 0.0000 | 0.5650 | 135.84 |
| delayed_severe_missing | 1.0000 | 0.0000 | 0.4257 | 186.86 |
| delayed_sparse | 1.0000 | 0.0000 | 0.9990 | 0.00 |
| latent_common_cause_dense | 0.0000 | 1.0000 | 0.7591 | 80.56 |
| negative_control_dense | undefined | 0.0000 | 0.0000 | 0.00 |
| regime_shift_early | 1.0000 | 0.0000 | 0.8337 | 0.00 |
| regime_shift_late | 0.1000 | 0.0000 | 0.0503 | 0.00 |

### Interpretation

1. Missingness/duplication materially degrades TEST forecasting despite perfect TRAIN graph matching in these generated cases: Brier skill falls to 0.5650 / 0.4257 and false-alert rates rise to 135.84 / 186.86 per 1,000 TEST events.
2. The latent-common-cause profile produces one mean false graph discovery per run and 80.56 false alerts per 1,000 TEST events. This is a key confounding failure mode, not a pass.
3. Late regime shift is a weak case: mean TRAIN graph F1 0.10 and TEST Brier skill 0.0503. The full-series change-point diagnostic detected all 10 shifts, but its localization diagnostic is not held-out-only.
4. Dense/sparse delayed profiles score highly under this synthetic generator. That must not be generalized beyond this family.

## Independent scenario-family evaluation

A second generator was implemented independently of the original E0 Poisson-style scenario generator. It creates stratified renewal episode clusters, short event bursts, delayed linked target bursts, independent negative-control target episodes, and independent uniform background events.

- Seeds: 3001–3010.
- Runs: 20 (10 linked, 10 negative controls).
- Generator family: `stratified_renewal_episode_clusters_v1`.
- Ground-truth event labels are evaluator-only sidecar records; they are not added to observed event attributes or supplied to discovery/prediction.
- The evaluator's event-level TEST metrics are computed only over target events in the chronological TEST split. Predictions require a TRAIN-discovered source→target hypothesis and a prior observed source event in its learned lag interval.

| Metric | Linked cases (mean over 10) | Negative controls (mean over 10) |
|---|---:|---:|
| Event-level TEST precision | 0.9944 | undefined* |
| Event-level TEST recall | 0.9938 | undefined* |
| Event-level TEST F1 | 0.9939 | undefined* |
| TRAIN graph F1 | 1.0000 | not used as event-level score |
| TEST Brier skill | 0.7734 | not included in summary |
| False graph discoveries (total) | — | 0 |
| Causal overclaims (total) | 0 | 0 |

* **Negative-control metric caveat:** the negative-control generator intentionally supplies no positive target-event labels. With no positive class, the evaluator's empty-set convention returns precision/recall/F1 = 1.0 for the all-negative case. This is not evidence of positive-event detection accuracy and must not be presented as a perfect classifier. The meaningful negative-control checks here are zero false graph discoveries and zero causal overclaims.

### Independence boundary

The event generator is independently implemented and uses a different renewal/cluster process from the original E0 generator. However, the evaluator, discovery/prediction implementation, and synthetic domain remain shared with E0. This is independent generator-family holdout, **not** independent evaluator replication, real-world validation, or proof of causal identification.

## Metric semantics and limitations

- TRAIN graph precision/recall/F1 measure discovered graph hypotheses against scenario-level evaluator truth.
- Event-level TEST precision/recall/F1 are separate metrics over evaluator-labelled TEST target events only.
- Brier skill, false alerts and lead time are TEST-window forecast metrics; calibration uses TRAIN plus VALIDATION.
- Regime-shift localization uses the full time series and is not a held-out-only score.
- No claims are made about production deployment, external datasets, or real-world causal truth.

## Reproducibility and next work

The current workflow emits the full parameter and independent-family JSON reports as a downloadable Actions artifact on the next PR run. Until that run completes, the numeric summaries above are transcribed from the successful run log #48305339967; the full raw per-run JSON was not attached to that earlier run.

Next technical work:
1. Preserve all raw benchmark JSON in Actions artifacts and record the artifact digest.
2. Add independent evaluator/metric implementation to check evaluator coupling.
3. Add a stronger negative-control metric contract that reports positive-class support and marks empty-positive-class precision/recall/F1 as undefined rather than 1.0.
4. Test lag-boundary label consistency and verify that evaluator event attribution cannot leak into observed inputs.
5. Keep real-world validation as a separate gate; do not describe synthetic results as deployment evidence.


## Empty-positive-class metric correction and CI follow-up

A code review of the evaluator identified that returning precision/recall/F1 = 1.0 for a negative-control TEST split with zero positive labels was mathematically vacuous and easy to misread. The evaluator now returns `null` for positive-class precision, recall and F1 when positive support is zero, while preserving specificity and accuracy. It also exposes explicit positive/negative support and predicted-positive support. The family-summary aggregator now excludes undefined values rather than averaging them as zero.

- Evaluator fix: commit `c67896bae7f1aeaaf0382d608493e233723d4875`.
- Summary and tests: `3d2d84d89f4cd3fbaacc3d98ba8f4a115de6ff4f`, `fb951426b5151807caddfc6c9044f460b56b13f6`.
- On the first post-fix run, the contract tests and Factory Core tests passed, but the workflow's optional artifact-upload step failed because GitHub Actions artifact storage quota was exhausted. The raw JSON was generated and the summary was printed to the run log before that upload failure.
- The upload step has been removed so the benchmark itself remains green when repository Actions storage is full. Numeric summary remains in the workflow log and this committed report; the full raw per-run output is regenerated by the workflow but is not retained as an artifact until storage quota recovers.

The negative-control row's undefined metrics are intentional: zero positive labels and zero predicted positives make positive-class precision/recall/F1 undefined. Specificity and accuracy were 1.0 in this synthetic negative-control run; this is a limited negative-control sanity check, not evidence of performance on positive events.


## Graph-level empty-positive-class correction

The same empty-class convention has now been applied to TRAIN graph discovery metrics. When scenario truth contains no positive edges (the negative-control profile), TRAIN graph precision/recall/F1 are now `null`, not vacuous 1.0; `false_discoveries` remains the relevant negative-control metric. The parameter profile table above reflects the corrected interpretation. Regression tests assert that the negative-control graph F1 summary has zero defined samples (`n=0`) and a null mean.

This avoids reporting perfect precision/recall/F1 for an empty graph truth set. It does not change the linked-case event-level TEST metrics or the false-discovery count.
