# UPKB Research Checkpoint — DRR dynamic arrivals and waiting time — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

Synthetic 500-tick workload, DRR quanta A:B:C=1:2:4, global capacity 4 tasks/tick:
- A: one cost-5 task every 7 ticks.
- B: three cost-1 tasks every tick (overloaded).
- C: eight cost-2 tasks every 10 ticks (bursty).
- Compare per-project visit caps 1/2/4/8 with rotating project order.

B completed/queued/p95 wait:
- cap 1: 500 / 1000 / 317 ticks;
- cap 2: 992 / 508 / 161 ticks;
- cap 4: 974 / 526 / 166 ticks;
- cap 8: 974 / 526 / 166 ticks.

C completed all 400 tasks in each scenario; its p95 wait was 7 ticks at cap 1 and 3 ticks at caps 2/4/8. A completed 71/72 in all cases. Cap 2 performed best for B in this scenario; cap 4/8 were worse because C's burst could consume more global slots in one visit. Thus a larger visit cap is not monotonically better. This is a model-specific result, not a universal tuning recommendation.

Five local unittest cases passed. Tests are not yet part of UPKB CI. No real worker runtime or elapsed-time benchmark is modeled.

Evidence:
- `research/UNHOBBLEX/DRR_DYNAMIC_ARRIVALS_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/drr_dynamic_arrivals_experiment.py`
- `research/UNHOBBLEX/simulator/test_drr_dynamic_arrivals_experiment.py`

Next: global high/low watermarks, queue age under sustained overload, and attempt-scoped reservation release races.
