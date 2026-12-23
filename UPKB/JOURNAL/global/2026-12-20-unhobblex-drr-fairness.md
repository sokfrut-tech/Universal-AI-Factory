# UPKB Research Checkpoint — DRR weighted service fairness — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`
- **Scope:** research-only deterministic experiment; no production executor changes.

## Finding

The coordinator prototype's one-task-per-project-per-tick cap can erase configured DRR weight ratios for small equal-cost tasks. A separate deterministic harness compared quanta 1:2:4 over 100 rounds with continuously backlogged unit-cost queues:

- one task per visit: service units A/B/C = 100/100/100 (equal thirds);
- up to eight tasks per visit: service units = 100/200/400 (shares 1/7, 2/7, 4/7).

This establishes a bounded counterexample in the abstract model, not a real-world performance or latency result.

## Evidence

- `research/UNHOBBLEX/DRR_WEIGHTED_FAIRNESS_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/drr_fairness_experiment.py`
- `research/UNHOBBLEX/simulator/test_drr_fairness_experiment.py`

Five local unittest cases passed in the authoring environment. The UPKB CI workflow has not yet run these new tests.

## Limitations

No real workers, elapsed execution time, CPU slot contention, dynamic arrivals, resource admission, cancellation, durable state, or distributed races are modeled. DRR throughput share is not a latency bound. Do not copy this harness into production scheduling without additional mixed-cost, starvation, resource and recovery experiments.

## Next step

Sweep bounded visit caps against heterogeneous task costs and measure service shares, maximum no-service streak, waiting rounds, and residual deficits. Then test global queue high/low watermarks and attempt-scoped reservation release races separately.


## CI validation update

UPKB validation workflow run [50614066083](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50614066083) completed successfully for head `9292e6b0a83c2857553bc6c69d2e268dd4a09e27`. Index/schema validation, all checkpoint context-packet builds, positive/negative schema and context contract tests, and local Ollama mock-transport contracts passed. This workflow does **not** execute `test_drr_fairness_experiment.py`; the five DRR harness tests remain local-only evidence.
