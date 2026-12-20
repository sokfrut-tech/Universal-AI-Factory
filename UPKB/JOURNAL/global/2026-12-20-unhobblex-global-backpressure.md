# UPKB Research Checkpoint — Global queue backpressure hysteresis — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

Added a deterministic global gate model tracking outstanding task count and bytes, including active tasks. Admission pauses at either high watermark; resume requires both count and bytes to be at/below low watermarks. Hard limits are separate. Queue→active movement does not release outstanding capacity; completion does.

Synthetic 200-tick workload: 3 incoming tasks/tick, 2 completions/tick, high=12 tasks/120 bytes, hard=16/160. Narrow low=11 tasks/110 bytes caused 381 pause/resume transitions, accepted 410 tasks and had 0 fully paused ticks. Wider low=4 tasks/40 bytes caused 43 transitions, accepted 408 tasks and had 64 paused ticks. Both maxed at 12 outstanding tasks. Wider hysteresis reduced control chatter by ~89% with two fewer accepted tasks in the finite window.

This supports separate high/low watermarks and active-work accounting, not specific production thresholds. The model omits real producer protocols, per-project fairness, cancellation, persistence and distributed coordination. Five local tests passed; the UPKB workflow does not run this standalone test file.

Evidence:
- `research/UNHOBBLEX/GLOBAL_QUEUE_BACKPRESSURE_HYSTERESIS_2026-12-20.md`
- `research/UNHOBBLEX/simulator/global_backpressure_experiment.py`
- `research/UNHOBBLEX/simulator/test_global_backpressure_experiment.py`

Next: attempt-scoped reservation IDs and release-race tests across worker retry, cancellation and coordinator restart.


## Prior UPKB CI result

Run [50614555332](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50614555332) for the preceding branch head `23d84718424badc0227c516235207a863a381414` completed successfully. It validates UPKB indexes, context packets and schema/context/Ollama mock contracts; it does not run the standalone simulator tests in this checkpoint.
