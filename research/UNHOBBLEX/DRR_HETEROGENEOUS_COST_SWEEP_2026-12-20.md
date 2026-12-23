# DRR heterogeneous-cost sweep — 2026-12-20

**Status:** isolated deterministic research result; no production integration.
**Harness:** `research/UNHOBBLEX/simulator/drr_fairness_experiment.py`

## Workload

Three continuously backlogged projects use DRR quanta A:B:C = 1:2:4. Task costs repeat deterministic patterns:

- A: 1, 1, 1, 1
- B: 3, 1, 2, 3
- C: 5, 2, 4, 1

The harness runs 1,000 rounds and compares per-visit task caps 1, 2, 4, 8 and 16. Costs are abstract integer service units, not milliseconds.

## Results

| Max tasks / visit | A service | B service | C service | Shares A/B/C |
|---:|---:|---:|---:|---|
| 1 | 1,000 | 1,998 | 2,999 | 16.68% / 33.32% / 50.01% |
| 2 | 1,000 | 1,998 | 3,996 | 14.30% / 28.57% / 57.13% |
| 4 | 1,000 | 1,998 | 3,996 | 14.30% / 28.57% / 57.13% |
| 8 | 1,000 | 1,998 | 3,996 | 14.30% / 28.57% / 57.13% |
| 16 | 1,000 | 1,998 | 3,996 | 14.30% / 28.57% / 57.13% |

The configured ideal share is 1/7, 2/7, 4/7. In this pattern, a one-task visit cap leaves C below its intended share because its head packet often costs more than one quantum and unused accumulated credit cannot be spent on a second packet in the same visit. A cap of two is sufficient for this specific pattern; larger caps do not improve the measured share further.

Maximum no-service streaks were A=0, B=1, C=1 rounds in this particular pattern. This is not a general starvation bound.

## Interpretation

This supports a bounded multi-packet DRR visit as an experiment candidate, but it does not identify a universally correct cap. The cap must be tested against packet-cost distributions, queue arrivals, resource-blocked tasks, CPU slot saturation and latency objectives. A larger cap can improve credit utilization while increasing per-visit monopolization; both throughput share and wait-time tails must be measured.

## Limits

No real workers, execution durations, OS scheduling, CPU contention, resource admission, queue arrivals, cancellation or persistence are modeled. These are deterministic model observations, not production benchmarks or guarantees.
