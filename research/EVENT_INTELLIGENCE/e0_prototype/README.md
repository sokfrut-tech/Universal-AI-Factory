# Event Intelligence E0 prototype

This is an isolated, standard-library-only prototype for synthetic event generation and chronological splitting.

## Current scope

- Canonical event envelope with timezone-aware timestamps and validation.
- Deterministic generation for three scenarios:
  - independent negative control;
  - delayed direct effect;
  - latent common cause.
- Separate input and evaluator-only ground-truth output directories.
- Chronological train/validation/test splitting.
- Unit tests for deterministic output, schema validation, separation of ground truth and temporal ordering.

## Run locally in an isolated research environment

From this directory:

```bash
python -m pip install -e ".[test]"
python -m pytest -q
```

These commands are instructions only. No package has been installed and no tests have been run as part of this checkpoint.

## Important boundary

Discovery code must receive only the events from input/events.jsonl. It must not read evaluator_only/ground_truth.json. The latter is opened only after predictions are frozen. Do not connect this prototype to live Factory, Jarvis or AVTOY data.
