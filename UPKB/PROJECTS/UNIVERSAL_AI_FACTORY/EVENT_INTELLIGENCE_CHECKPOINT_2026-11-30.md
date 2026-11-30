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
- Preliminary E0 recommendation: custom JSONL/event-motif harness; TimeGraph as scenario reference; `ruptures` and HawkesPyLib as optional permissive-license experiments; Tigramite/IDTxl kept in separate GPL-3.0 research environments; no package installed or executed.
- No implementation, benchmark, tests, or live integration performed.
- GitHub repository UPKB start protocol, rules, security policy, schemas and Factory checkpoint were read before recording this handoff.
- Existing Factory UPKB indexes currently show an empty research index; the new research entry is intended to populate it after the spec is committed.

## Files
- `research/EVENT_INTELLIGENCE/TECHNICAL_SPEC_E0.md`
- `UPKB/PROJECTS/UNIVERSAL_AI_FACTORY/EVENT_INTELLIGENCE_CHECKPOINT_2026-11-30.md`

## Next actions
1. Review/approve the proposed E0 scope and minimal environment; exact lock and compatibility remain unverified.
2. After explicit authorization, implement schema + deterministic seed utilities and three starter scenarios: independent negative control, delayed direct effect, latent common cause.
3. Add reproducibility, ground-truth isolation and temporal split tests.
4. Pin resolved dependency versions only after an isolated install/import check.
5. Pre-register thresholds and metrics before opening held-out test data.
6. Run E0 only in isolation and report commands, exit codes, seeds, metrics and artifacts.
7. After E0 passes, request separate approval for read-only export of selected Factory operational events.

## Constraints
- Do not use PC or local workstation actions.
- Do not change main or production branches.
- Do not merge this research branch automatically.
- Do not claim tests passed: none were run.
- Do not infer availability of local runners or physical devices from historical UPKB notes.
- No credentials, tokens, personal data or customer content in the repository.
