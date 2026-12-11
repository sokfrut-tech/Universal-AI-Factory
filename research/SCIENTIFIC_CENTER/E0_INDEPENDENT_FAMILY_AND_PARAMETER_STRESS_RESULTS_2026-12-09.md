# Scientific Center E0 — Parameter and Independent-Family Holdout Results

Date: 2026-12-09  
PR: [#42](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/42) (Draft; not merged)  
Latest evidence run: [Scientific Center E0 Parameter-Held-Out Stress #48396743441](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396743441)  
Core validation: [Factory Core & Scientific Center Tests #48396743519](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396743519)  
UPKB validation: [#48396743429](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396743429)

## Status

- Stress benchmark contract tests: **5/5 passed** on latest head `49dd105c6ec8bc37c9c38355d6111c8a2b1a6639`.
- Parameter-held-out evaluation: **80 runs** (8 profiles × seeds 2001–2010).
- Independent generator-family evaluation: **20 runs** (10 seeds × linked / negative-control cases).
- Factory Core & Scientific Center tests and UPKB validation: **passed** on the same latest PR head.
- These are synthetic offline experiments. They do not establish real-world generalization or production readiness.

## Parameter-held-out results

The table reports mean metrics over 10 seeds per profile. TRAIN graph F1 is discovery-level graph matching against scenario truth; it is **not** event-level TEST F1. Brier skill and false alerts are chronological TEST-window metrics.

| Profile | TRAIN graph F1 | False discoveries | TEST Brier skill | False alerts / 1k TEST events |
|---|---:|---:|---:|---:|
| delayed_dense | 1.0000 | 0.0000 | 0.9999 | 0.00 |
| delayed_missing_duplicate | 1.0000 | 0.0000 | 0.5650 | 135.84 |
| delayed_severe_missing | 1.0000 | 0.0000 | 0.4257 | 186.86 |
| delayed_sparse | 1.0000 | 0.0000 | 0.9990 | 0.00 |
| latent_common_cause_dense | undefined | 1.0000 | 0.7591 | 80.56 |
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
| Event-level TEST recall | 1.0000 | undefined* |
| Event-level TEST F1 | 0.9971 | undefined* |
| TRAIN graph F1 | 1.0000 | not used as event-level score |
| TEST Brier skill | 0.7734 | not included in summary |
| False graph discoveries (total) | — | 0 |
| Causal overclaims (total) | 0 | 0 |

* **Negative-control metric caveat:** the negative-control generator intentionally supplies no positive target-event labels. Positive-class precision/recall/F1 are therefore `null` (undefined), not 1.0. The meaningful checks are zero false graph discoveries, zero causal overclaims, and specificity/accuracy on the all-negative TEST split.

### Independence boundary

The event generator is independently implemented and uses a different renewal/cluster process from the original E0 generator. However, the evaluator, discovery/prediction implementation, and synthetic domain remain shared with E0. This is independent generator-family holdout, **not** independent evaluator replication, real-world validation, or proof of causal identification.

## Metric semantics and limitations

- TRAIN graph precision/recall/F1 measure discovered graph hypotheses against scenario-level evaluator truth.
- Event-level TEST precision/recall/F1 are separate metrics over evaluator-labelled TEST target events only.
- Brier skill, false alerts and lead time are TEST-window forecast metrics; calibration uses TRAIN plus VALIDATION.
- Regime-shift localization uses the full time series and is not a held-out-only score.
- No claims are made about production deployment, external datasets, or real-world causal truth.

## Reproducibility and next work

The workflow writes both full JSON reports into the runner workspace and prints reproducible aggregate output into the Actions log. The repository's Actions artifact-storage quota was previously exhausted, so raw JSON upload is intentionally disabled; no downloadable raw artifact is claimed. The aggregate figures below are taken from the successful latest run log #48396743441.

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


## Latest leak-boundary hardening and rerun — 2026-12-09

Latest PR head: `49dd105c6ec8bc37c9c38355d6111c8a2b1a6639`.

- The independent cluster generator now emits **empty observed-event attributes**. Episode IDs, member IDs, generator-process tags and causal attribution exist only in the evaluator-side ground-truth sidecar.
- Positive event labels require a real prior source event with a strict lag in `(10, 14]` seconds and retain its `cause_event_id` only in the sidecar.
- Tests assert every target event has exactly one sidecar label, positive labels point to a source event in the allowed lag interval, and no evaluator/generator attribution fields leak into observed events.
- Latest stress workflow: [#48395868214](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48395868214) — SUCCESS; all five benchmark contract tests passed; 80 parameter-held-out runs and 20 independent-family runs completed.
- Latest Factory Core & Scientific Center: [#48395868301](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48395868301) — SUCCESS.
- Latest UPKB validation: [#48395868338](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48395868338) — SUCCESS.
- Latest linked-case event-level TEST means: precision **0.9944**, recall **1.0000**, F1 **0.9971**. Negative-control positive-class metrics are undefined; false discoveries **0**, causal overclaims **0**.
- Parameter profile results remain as tabulated above. In particular, latent-common-cause graph F1 is undefined because no positive edge exists in its truth graph; its one false discovery/run and 80.56 false alerts/1,000 TEST events are retained as the meaningful warning.
- Full raw JSON is not retained as an Actions artifact in this run because repository artifact storage was previously exhausted; the workflow logs contain the reproducible aggregate output. Do not claim a downloadable raw benchmark artifact exists.

This remains synthetic evidence from a distinct generator family, but the discovery/evaluation implementation is still shared. Independent evaluator replication and real-world validation remain open.


## Independent scorer cross-check — 2026-12-09

A separate reference scorer is now implemented in `scientific_center/e0_independent_event_audit.py`. It recomputes event-level TEST predictions and confusion counts without importing the E0 event-level scorer. A differential test verifies exact TP/FP/FN/TN agreement and checks that incomplete/tampered sidecar labels are rejected.

- Latest benchmark contract tests: **6/6 passed** in [run #48396533019](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396533019).
- Latest Factory Core & Scientific Center tests: [#48396532979](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396532979) — SUCCESS.
- Latest standard E0 benchmark: [#48396532976](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396532976) — SUCCESS.
- Latest UPKB validation: [#48396533029](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48396533029) — SUCCESS.

This is an independently coded metric/prediction cross-check, not an independent scientific replication: it consumes the same synthetic stream, sidecar truth, and TRAIN-discovered hypotheses. External datasets and a separate discovery algorithm remain future work.


## Verification refresh — 2026-12-10

The latest PR head at this refresh is `d717cb1a7b3be245eb0e85bb186a26f472f90384`. On that exact head:
- E0 stress workflow #48396743441 — SUCCESS (80 parameter-held-out + 20 independent-family runs).
- Factory Core & Scientific Center workflow #48396743519 — SUCCESS.
- UPKB validation #48396743429 — SUCCESS.
- Linked-case event-level TEST precision **0.9944**, recall **1.0000**, F1 **0.9971**; mean TEST Brier skill **0.7734**; mean TRAIN graph F1 **1.0000**.
- Negative controls: event-level positive-class precision/recall/F1 **undefined** (no positive labels), false graph discoveries **0**, causal overclaims **0**.
- Parameter profile values in the table were re-read from the successful run's emitted JSON log. In particular, latent-common-cause graph F1 is undefined, with mean false discoveries **1.0** and false alerts **80.56/1k TEST events**.
- Raw JSON artifact upload remains disabled because Actions artifact storage quota is exhausted; workflow logs preserve aggregate values. No raw artifact download is available.



## Independent latent-common-cause adversarial family — 2026-12-10

The renewal-cluster generator was extended with a third scenario class: source and target bursts share a hidden episode parent and similar 12-second timing, but there is **no direct source→target edge** in scenario truth. Event-level target labels remain negative. This is deliberately adversarial: observational lag correlation alone must not be interpreted as a direct causal relationship.

- Seeds: 3001–3010.
- Three scenarios per seed: independent negative control, latent common cause, direct linked effect.
- Total independent-family runs: **30**.
- Exact PR head: `c77b75b34e7f777d2486f6f1f05fbc91c477df18`.
- [E0 stress workflow #48633520881](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633520881) — SUCCESS.
- [Factory Core & Scientific Center #48633520851](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633520851) — SUCCESS.
- [UPKB validation #48633520898](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633520898) — SUCCESS.
- [Standard E0 held-out benchmark #48633520909](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633520909) — SUCCESS.

| Scenario | Runs | TRAIN false graph discoveries | TEST event-level precision | TEST false alerts / 1k | Causal overclaims |
|---|---:|---:|---:|---:|---:|
| Independent negative control | 10 | 0 total | undefined (no predicted positives) | 0 | 0 |
| Latent common cause (no direct edge) | 10 | **10 total / 1.0 per run** | **0.0** | **75.0** | 0 |
| Direct linked effect | 10 | 0 total | 0.9944 | not summarized here | 0 |

For latent common-cause runs, positive-class recall and F1 are undefined because the truth set has no positive target events. Precision is 0.0 because the model nevertheless predicts positives; there are 10 false graph discoveries across 10 runs and 75 false alerts per 1,000 TEST events on average. This is a clear failure mode, not a pass. The current causal-overclaim gate remains zero because the evaluator labels these as graph false discoveries rather than explicit overclaim events; the false-discovery and event-level false-alert metrics must therefore remain visible alongside the causal-overclaim counter.

The direct-linked row remains at event-level TEST precision **0.9944**, recall **1.0000**, F1 **0.9971**, mean TEST Brier skill **0.7734**, mean TRAIN graph F1 **1.0000**.

### Updated evidence boundary

This new scenario class strengthens the independent-family stress suite but also confirms that E0 still confuses a hidden common episode parent with a direct lagged relationship in this constructed setting. It does not establish a general causal-identification result. The generator is independent; the E0 discovery/evaluation implementation is still shared. A separately implemented discovery algorithm and additional causal stress tests remain required.

Raw benchmark JSON remains unretained because Actions artifact storage quota is exhausted; aggregate metrics above are transcribed from the successful workflow log. No downloadable raw benchmark artifact is claimed.


## Latest exact-head verification — 2026-12-11

PR #42 remains OPEN / DRAFT / NOT MERGED. The base main head remains `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`. Latest PR head: `3b6f34d1c1a4b4bd1744e34a419b6ae73f78a55e`.

Fresh checks on that exact PR head:
- [Scientific Center E0 Parameter-Held-Out Stress #48633831223](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831223) — SUCCESS.
- [Factory Core & Scientific Center Tests #48633831275](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831275) — SUCCESS.
- [UPKB validation #48633831216](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831216) — SUCCESS.
- [Standard E0 held-out benchmark #48633831456](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/48633831456) — SUCCESS.
- The E0 stress contract suite ran **7 tests**, all passed. It executed **80 parameter-held-out runs** and **30 independent-family runs** (10 seeds × independent negative control / latent common cause / direct-linked case).
- Full raw JSON is not retained as an Actions artifact because repository artifact storage is exhausted. The run log contains the emitted aggregate JSON; no downloadable artifact is claimed.

### Independent-family results (30 runs)

| Scenario | Runs | TRAIN false graph discoveries | TEST event-level precision | TEST false alerts / 1k | Causal overclaims |
|---|---:|---:|---:|---:|---:|
| Independent negative control | 10 | 0 total | undefined (no predicted positives) | 0 | 0 |
| Latent common cause, no direct edge | 10 | **10 total / 1.0 per run** | **0.0** | **75.0** | 0 |
| Direct linked effect | 10 | 0 total | 0.9944 | not summarized | 0 |

For direct-linked cases, mean TEST event-level recall is **1.0000**, F1 **0.9971**, mean TEST Brier skill **0.7734**, and mean TRAIN graph F1 **1.0000**. For negative controls, positive-class precision/recall/F1 remain undefined where support is empty; false graph discoveries and false alerts are zero.

The latent-common-cause family remains a confirmed failure mode: the shared E0 discovery baseline identifies a lagged predictive association where the generator truth has no direct source→target edge. The baseline emits hypotheses as `predictive_association` with `causal_identifiable=false`; this is not a causal claim, but it is still a false positive against the benchmark's direct-edge truth and must remain visible. The causal-overclaim counter stays zero because the output does not claim causal identification. Do not hide the 10 false graph discoveries or 75 false alerts/1k TEST events behind that zero counter.

### Current evidence boundary

This is synthetic, independently generated scenario-family stress with a separately implemented event-level reference scorer, but it is not external data or independent algorithm replication. It demonstrates strong performance on the direct-linked synthetic family and a reproducible confounding weakness on the latent-common-cause family. It does not establish causal identification or real-world generalization.
