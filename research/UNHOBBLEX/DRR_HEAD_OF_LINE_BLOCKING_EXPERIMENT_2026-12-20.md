# DRR Head-of-Line Blocking and Bounded Bypass Experiment — 2026-12-20

**Status:** isolated deterministic research experiment; no production integration.
**Branch:** `research/unhobblex-adaptive-execution-2026-12-20`
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Question

Can one task blocked on an unavailable provider slot prevent later independent tasks in the same project from using otherwise available resources? If bounded bypass is permitted, can it preserve FIFO order within a dependency lane?

## Model

- Two continuously active projects, A and B; one task arrives per project per tick.
- Each project receives one service opportunity per tick; two CPU service slots are available.
- Project A's first task requires provider `offline`, whose capacity is zero. Later A tasks and all B tasks require provider `available`.
- The model compares a strict FIFO scan depth of 1 with bounded scans of 2, 4 and 8.
- Each task has an `ordering_key`. A later task may bypass an earlier blocked task only if no earlier task shares its ordering lane.
- All service costs are one abstract unit. No real worker or elapsed-time execution is modeled.

## Results (100 ticks)

| Policy | A completed | B completed | A queued | Old blocked-head age |
|---|---:|---:|---:|---:|
| FIFO scan 1 | 0 | 100 | 100 | 99 ticks |
| Bypass scan 2 | 99 | 100 | 1 | 99 ticks |
| Bypass scan 4 | 99 | 100 | 1 | 99 ticks |
| Bypass scan 8 | 99 | 100 | 1 | 99 ticks |

For independent tasks, bounded bypass removes the head-of-line blockage and allows A to use its service opportunities. It does **not** resolve the blocked task itself: its age still reaches 99 ticks. That task needs explicit timeout, operator intervention, provider recovery or terminal failure policy.

When all A tasks share the same ordering key (serial dependency lane), even scan depth 8 completes zero A tasks. This is intentional: bypass must not reorder dependent operations.

## Interpretation and guardrails

- Strict FIFO is safe but can cause resource head-of-line blocking.
- Blind queue scanning is unsafe when tasks have ordering or side-effect dependencies.
- A production design should use explicit independent lanes / dependency keys, bounded scan depth, age metrics and a terminal policy for tasks that remain resource-ineligible.
- Do not silently drop, skip or indefinitely retain a blocked head. Expose reason, age, required resource and last eligibility check.
- This experiment is a scheduler-policy counterexample, not proof of throughput improvement in a real concurrent system.

## Reproduction

From this directory:

```bash
python -m unittest -v test_drr_head_of_line_experiment.py
```

Local authoring-environment result: **5 tests passed**. This file is not yet included in UPKB CI; no CI result is claimed.
