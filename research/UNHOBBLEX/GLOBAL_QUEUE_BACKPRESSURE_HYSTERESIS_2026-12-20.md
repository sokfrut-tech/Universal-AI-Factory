# Global Queue Backpressure Hysteresis Experiment — 2026-12-20

**Status:** isolated deterministic research experiment; no production integration.
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Model

A global admission gate tracks outstanding tasks and bytes, including active work. It has separate high/low watermarks for task count and bytes, plus independent hard limits. Admission pauses when either high watermark is reached. Resume requires **both** count and bytes to be at or below their low watermarks. Moving a task from queued to active does not reduce outstanding usage; only completion releases capacity.

The synthetic workload produces three tasks per tick and completes two active tasks per tick. The high threshold is 12 tasks / 120 bytes; the hard limit is 16 tasks / 160 bytes. Compare a narrow low watermark (11 tasks / 110 bytes) with a wider low watermark (4 tasks / 40 bytes) over 200 ticks.

## Results

| Low watermark | Pause/resume transitions | Accepted | Paused ticks | Max outstanding |
|---|---:|---:|---:|---:|
| 11 tasks / 110 B | 381 | 410 | 0 | 12 |
| 4 tasks / 40 B | 43 | 408 | 64 | 12 |

The wider hysteresis band reduced pause/resume chatter by about 89% while accepting two fewer tasks over the test window. The narrow band repeatedly resumed after a small completion and immediately paused again; it produced 381 transitions and no full paused tick. The wider band held admission until the queue drained to the low watermark.

Both policies stayed at or below 12 outstanding tasks in this model. The hard limit remains a separate last-resort guard; it is not the normal flow-control mechanism.

## Design implications and caveats

- Count and byte dimensions must be tracked independently; resuming when only one is low can violate the other resource budget.
- Active tasks must remain in outstanding accounting until completion/confirmed termination. Moving work from queue to worker does not free capacity.
- A global pause should propagate upstream as backpressure, not silently convert every rejected submission into an unbounded retry queue.
- Hysteresis reduces oscillation but may reduce admission slightly and increase producer pause duration.
- Real systems need per-project fairness while global admission is paused, producer retry contracts, cancellation semantics and bounded upstream buffers.
- This is a deterministic toy model, not a production benchmark or recommended threshold calibration.

## Reproduction

```bash
python -m unittest -v test_global_backpressure_experiment.py
```

Local authoring-environment result: **5 tests passed**. The UPKB CI workflow does not yet execute this standalone test file.
