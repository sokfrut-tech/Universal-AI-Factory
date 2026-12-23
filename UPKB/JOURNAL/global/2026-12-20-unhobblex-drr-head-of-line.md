# UPKB Research Checkpoint — DRR head-of-line blocking — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`
- **Scope:** isolated deterministic model; no production executor changes.

Two continuously active projects receive one service opportunity per tick. Project A's first task requires an unavailable provider slot; later tasks are independent and require an available provider. Project B's tasks are available. Across 100 ticks:
- Strict FIFO: A completes 0, B completes 100; A queue grows to 100 and blocked head age reaches 99 ticks.
- Bounded scan depth 2/4/8 with dependency-lane protection: A completes 99, B completes 100; A retains only the blocked head, whose age still reaches 99 ticks.
- When all A tasks share the same ordering lane, bypass is prevented and A completes 0, even with scan depth 8.

Finding: bounded bypass can prevent resource head-of-line blocking for independent work, but does not solve the blocked task itself. It must not bypass tasks in the same dependency/ordering lane. Production policy would need explicit dependency lanes, bounded scan, age/reason telemetry and terminal handling for persistent resource ineligibility.

Five local unittest cases passed in the authoring environment. The UPKB CI workflow does not yet execute this experiment. No real workers, elapsed-time benchmark or production scheduler behavior is claimed.

Evidence:
- `research/UNHOBBLEX/DRR_HEAD_OF_LINE_BLOCKING_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/drr_head_of_line_experiment.py`
- `research/UNHOBBLEX/simulator/test_drr_head_of_line_experiment.py`

Next: test dynamic arrivals, aging and bounded starvation under mixed costs; then global high/low watermarks and attempt-scoped reservation release races.


## Prior UPKB CI update

Workflow run [50614206689](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50614206689) for the preceding head `2af2a6477c6b4be8bc433e9223f5d3864cc55e02` completed successfully. It validates UPKB indexes, context packets and contract tests; it does not execute this new head-of-line experiment's five tests.
