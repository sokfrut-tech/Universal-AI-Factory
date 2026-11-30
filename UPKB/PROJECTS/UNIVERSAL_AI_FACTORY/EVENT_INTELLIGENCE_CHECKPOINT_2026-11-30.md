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
- Preliminary E0 recommendation: custom JSONL/event-motif harness; TimeGraph as scenario reference; `ruptures` and HawkesPyLib as optional permissive-license experiments; Tigramite/IDTxl kept in separate GPL-3.0 research environments; no package installed or executed.
- No implementation, benchmark, tests, or live integration performed.
- GitHub repository UPKB start protocol, rules, security policy, schemas and Factory checkpoint were read before recording this handoff.
- Existing Factory UPKB indexes currently show an empty research index; the new research entry is intended to populate it after the spec is committed.

## Files
- `research/EVENT_INTELLIGENCE/TECHNICAL_SPEC_E0.md`
- `UPKB/PROJECTS/UNIVERSAL_AI_FACTORY/EVENT_INTELLIGENCE_CHECKPOINT_2026-11-30.md`

## Next actions
1. Review the source-level audit and decide the minimal dependency profile; do not treat source inspection as runtime verification.
2. Inspect/adapt TimeGraph-inspired scenarios only after file-by-file audit; keep event-native irregular-arrival and numeric time-series tracks separate.
3. Create deterministic synthetic event generator with planted causal patterns, confounders, delays, missing events, duplicates, self-excitation and regime shifts.
4. Pin dependencies and record licenses; keep GPL-3.0 tools out of the core environment.
5. Pre-register thresholds and metrics before opening held-out test data.
6. Only after an explicit implementation/run go-ahead, execute E0 in isolation and report commands, exit codes, seeds, metrics and artifacts.
7. After E0 passes, request separate approval for read-only export of selected Factory operational events.

## Constraints
- Do not use PC or local workstation actions.
- Do not change main or production branches.
- Do not merge this research branch automatically.
- Do not claim tests passed: none were run.
- Do not infer availability of local runners or physical devices from historical UPKB notes.
- No credentials, tokens, personal data or customer content in the repository.
