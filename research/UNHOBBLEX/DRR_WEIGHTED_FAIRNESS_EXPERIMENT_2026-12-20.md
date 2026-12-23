# DRR weighted fairness experiment — 2026-12-20

**Status:** isolated research experiment; no production integration.
**Branch:** `research/unhobblex-adaptive-execution-2026-12-20`
**Parent research PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Question

Does the current simulator's one-task-per-project-per-tick dispatch preserve configured DRR weights when projects have equal-cost, continuously backlogged work?

## Method

A separate deterministic standard-library harness models abstract integer service units. It compares a one-task-per-visit cap with a bounded multi-task visit cap. Three continuously backlogged projects use quanta 1:2:4; every task costs one service unit; 100 rounds are executed. This deliberately isolates the service-credit/visit-cap interaction. It does not model real workers, elapsed time, CPU contention, or resource admission.

## Results

| Policy | A service | B service | C service | Observed shares |
|---|---:|---:|---:|---|
| Max 1 task/visit | 100 | 100 | 100 | 1/3 : 1/3 : 1/3 |
| Max 8 tasks/visit | 100 | 200 | 400 | 1/7 : 2/7 : 4/7 |

The one-task cap masks the configured weights for unit-cost tasks: every continuously backlogged project receives one task per visit regardless of its accumulated deficit. Allowing a bounded number of tasks per visit restores the intended service ratio in this controlled case.

## Interpretation and limits

- This is a deterministic counterexample to treating the current one-task-per-project/tick loop as a demonstrated weighted-throughput scheduler.
- It does not prove that multi-task visits are the correct production policy. A visit cap is still needed to bound monopolization and preserve fairness under heterogeneous task costs.
- The model is single-threaded and instantaneous. It does not model CPU slot occupancy, task duration, resource-blocked heads, queue arrivals, deadlines, cancellation, leases, or real starvation latency.
- The service-share result is not a latency guarantee. DRR throughput fairness and maximum waiting-time guarantees remain separate questions.
- Next: sweep visit caps and heterogeneous costs; measure max no-service streak and waiting rounds; then combine with resource admission and global watermarks only after this isolated behavior is understood.

## Reproduction

From this directory:

```bash
python -m unittest -v test_drr_fairness_experiment.py
```

Local authoring-environment result: **5 tests passed**. This experiment's test file has not yet been added to the repository's CI workflow; no CI result is claimed.
