# Event Intelligence — checkpoint / continuation handoff

- checkpoint_id: `FACTORY_EVENT_INTELLIGENCE_E0_2026-11-30`
- project_id: `UNIVERSAL_AI_FACTORY`
- updated_at: `2026-11-30T21:00:00+03:00`
- updated_by: `GPT`
- verification_status: `PLANNED`
- branch: `research/event-intelligence-e0`
- base_commit: `8376e443d8ad2e42db99da12779aeb53a93cbc05`

## Purpose
Создать независимое исследовательское ядро Event Intelligence: извлекать проверяемые временные закономерности из событий Factory, а позднее — при соблюдении privacy boundaries — использовать результаты в Jarvis и AVTOY KOREA.

## Durable decisions
- Event Intelligence — read-only аналитический слой, не агент автоматического изменения проектов.
- E0 начинается только с синтетических данных и ground truth.
- Разделять predictive correlation и causal claim.
- Обязательны temporal holdout, отрицательные контроли, baseline, false-discovery accounting и воспроизводимость.
- Никаких production writes, деплоев, rollback, автоматических действий на телефоне или live-интеграции без отдельного разрешения.
- Личные события Jarvis не синхронизировать в общую Factory память по умолчанию.
- Существующие проектные пайплайны не переписывать.

## Current state
- Research brief and technical specification authored in this branch.
- Open-source source/license audit completed at repository source level: `research/EVENT_INTELLIGENCE/OPEN_SOURCE_AUDIT_2026-11-30.md`.
- E0 implementation plan and proposed minimal environment recorded: `research/EVENT_INTELLIGENCE/E0_IMPLEMENTATION_PLAN.md`, `research/EVENT_INTELLIGENCE/pyproject.proposed.toml`.
- First prototype slice committed under `research/EVENT_INTELLIGENCE/e0_prototype/`: canonical schema, deterministic generators for three scenarios, separate evaluator-only truth, chronological split, README and unit tests.
- Added explicit tests for empty negative-control ground truth, one graph-level direct-effect edge, and event-time versus ingest-time ordering; path assertions are platform-independent.
- Static source review only; tests have not been executed.
- Preliminary E0 recommendation: custom JSONL/event-motif harness; TimeGraph as scenario reference; `ruptures` and HawkesPyLib as optional permissive-license experiments; Tigramite/IDTxl kept in separate GPL-3.0 research environments; no package installed or executed.
- No implementation, benchmark, tests, or live integration performed.
- GitHub repository UPKB start protocol, rules, security policy, schemas and Factory checkpoint were read before recording this handoff.
- Existing Factory UPKB indexes currently show an empty research index; the new research entry is intended to populate it after the spec is committed.

## Files
- `research/EVENT_INTELLIGENCE/TECHNICAL_SPEC_E0.md`
- `UPKB/PROJECTS/UNIVERSAL_AI_FACTORY/EVENT_INTELLIGENCE_CHECKPOINT_2026-11-30.md`

## Next actions
1. Perform a static code review of the prototype and correct any issues found.
2. Obtain an isolated test run for the prototype; record exact command, exit code and environment. Do not trigger resource-consuming CI without checking the owner's runner/budget constraints.
3. Add explicit assertions that the negative-control scenario has no causal edge and that the delayed-effect scenario has one graph-level edge.
4. Extend generator coverage for late/out-of-order ingestion, missing events, duplicates and regime shifts.
5. Pre-register thresholds and metrics before opening held-out test data.
6. After E0 is validated, request separate approval for read-only export of selected Factory operational events.

## Constraints
- Do not use PC or local workstation actions.
- Do not change main or production branches.
- Do not merge this research branch automatically.
- Do not claim tests passed: none were run.
- Do not infer availability of local runners or physical devices from historical UPKB notes.
- No credentials, tokens, personal data or customer content in the repository.


## 2026-11-30 continuation — observation faults and regime shifts

- Added a fourth scenario, `regime_shift`, in which the source-to-target relationship becomes active at a configurable fraction of the event horizon. Ground truth records the active interval.
- Added deterministic missing-event and duplicate-event injection controls. Duplicates preserve the payload fingerprint while receiving a new event ID and a later ingestion timestamp.
- Metadata now reports generated, observed, missing and duplicate event counts; hidden causal truth remains in the evaluator-only output.
- Added tests for deterministic fault injection, duplicate payload fingerprints, regime activation timing and invalid fault parameters.
- Updated prototype README.

**Verification remains pending:** no Python package installation, test execution, GitHub Actions run, live Factory integration or production change has occurred. The repository source has been inspected after writing, including confirming JSONL newline literals are correct.

### Current risks / next steps

1. Run a low-cost isolated test command and record exact environment and exit code; do not start a paid/resource-consuming GitHub runner without checking budget.
2. Consider block-correlated missingness, type-dependent loss and repeated regime switching only after the current tests are green.
3. Build the first transparent discovery baseline and measure false alerts on negative controls before using any real operational history.


## Additional review — prevent evaluation leakage

A source review identified two leakage risks and both were corrected:

- The regime-change timestamp was removed from public metadata. It remains only in evaluator ground truth; the test now asserts that discovery metadata does not expose it.
- Temporal splitting now keeps events with identical event timestamps in the same partition. This prevents duplicate/tied observations from being split across train, validation and test boundaries.

Added a regression test for tied-timestamp partitioning. The prototype now contains 13 test functions. This is a source-level count only: tests have still not been executed.
