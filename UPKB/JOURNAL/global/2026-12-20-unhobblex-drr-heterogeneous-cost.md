# UPKB Research Checkpoint — DRR heterogeneous task-cost sweep — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

A deterministic sweep used quanta 1:2:4 and repeating task costs A=[1,1,1,1], B=[3,1,2,3], C=[5,2,4,1] over 1,000 rounds. A one-task-per-visit cap produced service units 1000:1998:2999 (shares 16.68/33.32/50.01%). Caps 2, 4, 8 and 16 produced 1000:1998:3996 (14.30/28.57/57.13%), close to the ideal 1:2:4 share. For this pattern only, cap 2 is sufficient. Max no-service streaks were 0/1/1 rounds; this is not a general latency bound.

Interpretation: limiting each DRR visit to one packet can strand accumulated deficit when the head packet cost exceeds one quantum. Bounded multi-packet service allows credit to be consumed, but the appropriate cap depends on task-cost distribution and must be balanced against waiting-time tails.

Evidence: `research/UNHOBBLEX/DRR_HETEROGENEOUS_COST_SWEEP_2026-12-20.md`. This remains a deterministic abstract model with no real workers or elapsed-time benchmark.
