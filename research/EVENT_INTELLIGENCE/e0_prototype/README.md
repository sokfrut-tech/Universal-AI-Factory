# Event Intelligence E0 prototype

This is an isolated, standard-library-only prototype for deterministic synthetic event generation and chronological splitting.

## Current scope

- Canonical event envelope with timezone-aware timestamps and validation.
- Four scenarios:
  - independent negative control;
  - delayed direct effect;
  - latent common cause;
  - regime shift where a known relationship becomes active at a specified time.
- Configurable missing-event and duplicate-event injection.
- Separate input and evaluator-only ground-truth output directories.
- Distinct event time and ingestion time, including deliberately late duplicate arrivals.
- Chronological train/validation/test splitting that keeps identical event timestamps in a single partition.
- Unit tests for deterministic output, schema validation, ground-truth separation, negative controls, duplicate detection, regime-shift truth isolation and tied-timestamp split boundaries.

## Run locally in an isolated research environment

From this directory:

```bash
python -m pip install -e ".[test]"
python -m pytest -q
```

These commands are instructions only. No package has been installed and no tests have been run as part of this checkpoint.

## Important boundary

Discovery code must receive only the events from input/events.jsonl and public metadata. It must not read evaluator_only/ground_truth.json. The latter is opened only after predictions are frozen. Do not connect this prototype to live Factory, Jarvis or AVTOY data.
