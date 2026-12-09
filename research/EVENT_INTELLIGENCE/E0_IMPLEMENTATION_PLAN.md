# Event Intelligence E0 — implementation plan and minimal environment

- Date: 2026-11-30
- Status: `DESIGN_READY_NOT_IMPLEMENTED`
- Branch: `research/event-intelligence-e0`
- Parent spec: `research/EVENT_INTELLIGENCE/TECHNICAL_SPEC_E0.md`
- Source audit: `research/EVENT_INTELLIGENCE/OPEN_SOURCE_AUDIT_2026-11-30.md`

## 1. Design decision

Build a small, deterministic, offline Python experiment harness. Do not start with a graph database, streaming platform, deep learning model, multi-agent LLM or general-purpose event-graph dependency.

The first version should answer one question: **can simple, transparent algorithms recover planted temporal patterns from noisy and incomplete event streams while controlling false discoveries?**

The prototype has two non-interchangeable tracks:

- **Track A — event arrivals:** irregularly timed, typed events; self-excitation, motifs, event order and delayed interactions.
- **Track B — sampled time series:** regularly sampled numeric variables; lagged dependence, confounding and temporal causal graph recovery.

Do not score an algorithm on a task outside its input assumptions. For example, PCMCI/IDTxl are not general-purpose arbitrary event-log reasoners.

## 2. Minimal environment proposal

### Core runtime
- Python >= 3.10
- NumPy >= 2.0, < 3.0
- Python standard library for dataclasses, JSONL, hashing, deterministic seed handling, CLI and reports.

No pandas, NetworkX, PyTorch, CUDA, database, broker, network client or LLM in core E0.

### Optional analysis extras
- `ruptures >= 1.1.10`: offline change-point track; BSD-2-Clause.
- `HawkesPyLib >= 0.3.0`: univariate Hawkes simulation/fit experiment; MIT; NumPy/SciPy/Numba dependency chain.
- Tigramite and IDTxl: not declared as package extras in the core project. Run only in separately pinned research environments if later needed; GPL-3.0 licensing and distinct statistical assumptions must remain explicit.

The exact dependency lock is deliberately deferred until an isolated environment can be built and smoke-tested. Do not mistake version lower bounds in this proposal for verified compatibility.

## 3. Proposed repository layout

```
event_intelligence/
  __init__.py
  schema.py              # canonical event envelope and validation
  generator/
    scenarios.py         # deterministic scenario definitions
    event_arrivals.py    # irregular event stream generator
    time_series.py       # numeric multivariate generator
  graph/
    motifs.py            # bounded temporal motif enumeration
    relations.py         # typed temporal relation extraction
  discovery/
    baselines.py         # frequency, lag and permutation baselines
    changepoints.py      # optional ruptures adapter
    hawkes.py            # optional HawkesPyLib adapter
  evaluation/
    splits.py            # temporal train/validation/test
    metrics.py           # precision/recall/F1, false alerts, lead time
    calibration.py       # probability calibration
  reporting/
    report.py            # JSON + Markdown report with provenance
  cli.py
tests/
  test_schema.py
  test_generator_reproducibility.py
  test_ground_truth_isolation.py
  test_temporal_splits.py
  test_negative_controls.py
  test_motifs.py
  test_metrics.py
configs/
  e0_scenarios.json
artifacts/               # generated locally/CI; never commit bulky runs
```

This is a proposed layout, not files created yet.

## 4. Canonical event record

Keep the schema from the E0 technical specification. Add:
- `event_time`: when the event occurred;
- `ingest_time`: when the collector observed it;
- `sequence_id`: stable source ordering if available;
- `payload_hash`: fingerprint for duplicate analysis;
- `ground_truth_ref`: evaluator-only linkage stored outside the input stream.

The discovery code must never receive the ground-truth file or hidden confounder values. The evaluator alone may read them after predictions are frozen.

## 5. Generator scenarios

Every scenario is configured from a JSON config with a fixed seed and writes:
- `events.jsonl` or `series.csv`;
- `scenario_metadata.json` (public generator parameters, no hidden edge list);
- `ground_truth.json` in a separate evaluator-only directory;
- `manifest.json` (seed, generator version, file hashes, split boundaries).

Minimum scenario matrix:
1. independent negative controls;
2. direct delayed effect;
3. mediated chain;
4. latent common cause;
5. feedback loop / reciprocal excitation;
6. seasonal common driver;
7. regime change where an edge appears/disappears;
8. event self-excitation with a known Hawkes kernel;
9. irregular event timestamps and tied timestamps;
10. missing-at-random and block missingness;
11. late arrival and out-of-order ingestion;
12. duplicates and near-duplicates;
13. rare precursor with tunable prevalence and false-alarm cost;
14. non-causal proxy correlated only in training, to test spurious discovery.

Do not generate all combinations as a huge Cartesian product initially. Start with one seed per scenario for unit tests, then a small multi-seed matrix for the benchmark.

## 6. Baselines and analysis modules

### Track A — event arrivals
- event-type frequency and conditional frequency baseline;
- bounded temporal motif counter (motif size 2–4, configurable maximum time gap);
- lag-window permutation baseline for candidate precursor associations;
- optional univariate HawkesPyLib model to test self-excitation vs homogeneous Poisson baseline.

### Track B — numeric series
- lagged correlation / mutual information baseline;
- optional Tigramite PCMCI/LPCMCI comparison in a separate GPL-3.0 environment after checking assumptions;
- optional IDTxl transfer-entropy comparison in a separate GPL-3.0 environment.

### Regime changes
- baseline rolling statistics;
- optional `ruptures` offline segmentation. Report detection delay relative to change point; do not claim online capability.

Every method reports its assumptions, eligible input track, parameter choices, runtime and failure cases.

## 7. Data split and leakage prevention

- Split chronologically, never randomly shuffle time points.
- Train on the earliest interval; validation on the next; test on the latest.
- Freeze method and thresholds before evaluating test.
- Use new seeds and changed generator parameters for out-of-distribution robustness.
- Keep hidden confounder and ground truth files inaccessible to discovery process.
- Avoid preprocessing that uses future information (global normalization, future-derived imputation, full-series change-point tuning).

## 8. Acceptance criteria

Unit-level gates:
- same seed + same config produces byte-identical event stream and manifest content, except explicitly excluded wall-clock metadata;
- schema rejects missing required fields, invalid timestamps and invalid confidence;
- ground truth cannot be imported by discovery modules;
- temporal splits preserve order and have no overlap;
- negative controls produce measurable false-discovery/false-alert rates;
- event ingestion and event time remain distinguishable for late arrivals;
- duplicate handling never silently destroys source records.

Benchmark gates (thresholds must be fixed before test evaluation):
- recover planted patterns above appropriate simple baseline on held-out time ranges;
- report false discoveries per 1,000 candidate hypotheses and false alerts per 1,000 events;
- measure lead time and calibration;
- report results separately by scenario, not only one aggregate score;
- repeat on multiple seeds and one shifted generator regime;
- record CPU time and peak RAM.

No universal numeric pass threshold is invented in this design document. It must be preregistered with the selected scenario difficulty and baseline before the sealed test run.

## 9. Execution safety

- No live Factory, Jarvis or AVTOY sources in E0.
- No production writes, deployments, rollback, phone actions or automatic recommendations.
- No PC/local workstation actions.
- No dependency installation, CI runner allocation or benchmark execution is part of this design step.
- A later execution step must be explicitly authorized and isolated to this research branch.

## 10. Next implementation slice

After owner authorization:
1. create schema + deterministic seed utilities;
2. create 3 initial scenarios only: independent negative control, delayed direct effect, latent common cause;
3. add generator reproducibility and leakage tests;
4. generate a small report artifact;
5. review results before expanding to motifs/Hawkes/change points.

This deliberately limits the first coding slice so the benchmark cannot become a large framework before proving the event schema and evaluation discipline.
