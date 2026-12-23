# DRR Dynamic-Arrival and Waiting-Time Experiment — 2026-12-20

**Status:** isolated deterministic research experiment; no production integration.
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Workload

Three projects use DRR quanta A:B:C = 1:2:4. Over 500 ticks:
- A receives one task of cost 5 every 7 ticks.
- B receives three tasks of cost 1 every tick (continuous overload).
- C receives a burst of eight tasks of cost 2 every 10 ticks.
- The global service budget is four tasks per tick.
- The experiment compares per-project visit caps 1, 2, 4 and 8. Projects are visited in a rotating order. All costs and slots are abstract units, not milliseconds.

## Results

| Visit cap | B completed | B queued | B p95 wait | B max wait | C p95 wait |
|---:|---:|---:|---:|---:|---:|
| 1 | 500 | 1,000 | 317 ticks | 333 ticks | 7 ticks |
| 2 | 992 | 508 | 161 ticks | 169 ticks | 3 ticks |
| 4 | 974 | 526 | 166 ticks | 175 ticks | 3 ticks |
| 8 | 974 | 526 | 166 ticks | 175 ticks | 3 ticks |

The visit cap of 2 nearly doubles B's completed work versus cap 1 and halves its p95 wait in this scenario. Increasing the cap to 4 or 8 is not better: C's burst can consume more of the four global slots during its visit, leaving less service for B. This is a deterministic interaction between per-visit burst size, global slot budget and rotating order.

A's arrivals are sparse enough to be almost fully serviced (71/72) under every cap. C's full 400 tasks complete in every case. B is intentionally overloaded (1,500 arrivals) and accumulates backlog under all caps.

## Interpretation

- A per-project visit cap is not merely a throughput knob; it controls burst monopolization of shared global capacity.
- A larger cap is not monotonically better.
- Per-project wait tails and queue growth matter more than a single aggregate throughput figure.
- A production policy may need a small bounded visit quantum plus global fair rotation, aging/deadline rules and explicit overload/backpressure behavior.
- Do not infer the best cap from this one synthetic workload.

## Reproduction

```bash
python -m unittest -v test_drr_dynamic_arrivals_experiment.py
```

Local authoring-environment result: **5 tests passed**. The UPKB CI workflow does not yet execute this standalone test file. No real worker runtime, elapsed-time benchmark or production latency guarantee is claimed.
