# Universal Project Knowledge Base (UPKB)

Единая индексируемая база контекста, документации, исследований, экспериментов, задач, контрольных точек, окружений и журналов для проектов Sokfrut Tech.

## Обязательное правило
Любой агент перед работой выполняет [AGENT_START_PROTOCOL](CORE/AGENT_START_PROTOCOL.md), после значимого этапа обновляет checkpoint, индексы и журнал. См. [правила](CORE/RULES.md) и [безопасность](CORE/SECURITY.md).

## Структура
- `CORE/` — правила, протоколы, безопасность и восстановление.
- `INDEX/` — машинные реестры проектов, документов, задач, исследований, экспериментов, агентов, окружений и checkpoint.
- `PROJECTS/<id>/` — состояние, решения, handoff и документация проекта.
- `SCHEMA/` — JSON-схемы записей.
- `JOURNAL/` — append-only по смыслу журнал операций.
- `ENVIRONMENTS/` — реестр локальных и удалённых стендов.
- `ARTIFACTS/` — ссылки/метаданные сборок, APK, логов и тестовых результатов.
- `tools/` — индексатор и проверки.

## Источники истины
Исходный код и артефакты остаются в своих репозиториях. UPKB хранит проверяемые ссылки, метаданные, выдержки, зависимости и точки продолжения. MEM 8495 — локальная точка быстрого доступа, но не единственное долговременное хранилище.

## Статусы достоверности
- `VERIFIED` — подтверждено первичным источником/проверкой на указанной ревизии и времени.
- `REPORTED` — сообщено пользователем или агентом, не перепроверено.
- `PLANNED` — запланировано, не реализовано.
- `UNKNOWN` — данных недостаточно.

Не повышать статус без доказательства. Не хранить секреты, токены и лишние персональные данные.

## Bootstrap status — 2026-11-24
Созданы базовые правила, стартовый протокол, security policy, первичные индексы, схемы, проектные карточки, checkpoint, журнал и валидатор. Реализована проверка Draft 2020-12 для схем document/checkpoint/environment/task/research/agent/pull_request, проверка checkpoint records и ссылок на project IDs, а также positive/negative contract tests. Каталог документов заполнен 16 первичными записями с provenance и точными коммитами исходных файлов. Созданы checkpoint-файлы для всех 15 проектов в PROJECT_INDEX (включая Factory); Forest LTE и Image Translator RU помечены REPORTED, без подтверждённого репозитория. Research index пока пуст, environment index остаётся seed-only. Восемь Draft 2020-12 схем покрывают document/checkpoint/environment/task/research/agent/pull_request/agent_report. Добавлен fail-closed context builder: он требует project_id и точный 40-символьный UPKB commit, загружает CORE, карточку проекта, checkpoint и связанные записи, отклоняет отсутствующие/неоднозначные/небезопасные пути. CI собирает 15 context packets. Builder требует точный task_id, проверяет принадлежность задачи проекту и ограничивает размер пакета 512 000 UTF-8 байт без обрезки. Добавлен строгий resolver метаданных Gemini dispatch с отказом при дубликатах, неизвестных ключах, чужом проекте и неверном пути. Автоматическое чтение/запись контекста живыми агентами ещё НЕ интегрировано. Production Gemini workflow не изменён: отдельная интеграция будет подготовлена только после явного одобрения и merge PR #28 владельцем.

## Research Engine Phase 1 — 2026-11-28

Добавлена девятая Draft 2020-12 схема `experiment` и расширена схема `research` с обратной совместимостью старых записей. Новая структура поддерживает типизированные источники, claim-level evidence, отдельный lifecycle исследования и отдельный индекс экспериментов. `validate_upkb.py` теперь проверяет experiment records, уникальность ID, project/research/environment references, claim-to-source links и distinct verifier identity. Статус `independent_pass` требует evidence reference и verifier ID; lifecycle `VERIFIED` требует, чтобы все claims прошли независимую проверку. Задачи и статусы достоверности остаются отдельными измерениями.

Добавлены positive/negative contract tests для legacy research compatibility, новых research/experiment records, неверных hash/enum/timestamps и нарушенных cross-index references. GitHub Actions run [#46225499955](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/46225499955) завершился SUCCESS: 48/48 tests; UPKB validator и context packet build также SUCCESS. Research и experiment indexes пока не содержат seed records.

## Research Engine Phase 2 — Evidence Gate

Добавлен offline Evidence Gate (`tools/evidence_gate.py`). Для claim со статусом `independent_pass` требуется отдельный JSON verification report в `ARTIFACTS/RESEARCH_VERIFICATION/`, его SHA-256, отдельные analyst/verifier IDs, совпадение research/claim/project identity, успешная проверка схемы отчёта и покрытие всех source IDs, на которые ссылается claim. Отчёт должен фиксировать метод проверки, точный UPKB commit, outcome, execution status, evidence и unresolved items.

`validate_upkb.py` теперь запускает Evidence Gate для всех claims, объявленных независимо проверенными, и для всех claims внутри исследования со стадией `VERIFIED`. Стадия `VERIFIED` дополнительно требует top-level `verification_status: VERIFIED`. Отсутствующий отчёт даёт BLOCKED; несовпадение хеша или metadata — FAIL. Проверка выполняется локально по файлам, без сетевых вызовов.

Новая десятая Draft 2020-12 схема: `verification_report.schema.json`. Добавлены direct и validator integration tests для корректного отчёта, отсутствующего отчёта, hash mismatch, metadata mismatch, неполного source coverage, совпадения analyst/verifier и fail-closed VERIFIED lifecycle.

**Ограничение доверия:** Evidence Gate проверяет целостность файла, его структуру и согласованность полей, но не криптографически подтверждает личность агента и не доказывает, что указанный человек/модель действительно выполнил работу. Подлинность требует отдельного доверенного канала/подписи; до его появления отчёт остаётся проверяемым артефактом с заявленной, но не аутентифицированной идентичностью. GitHub Actions run [#46225780924](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/46225780924) завершился SUCCESS на commit `8d003e187e98facdbfed900a4f8aa306452d6dbc`: 15 проектов, 62 индексированные записи, 10 схем, context packet build SUCCESS, 59/59 tests. Это подтверждает реализацию gate и контрактные тесты на указанной ревизии, но не аутентифицирует личность агента и не доказывает фактическое выполнение внешней моделью проверки.

## Context Trust Manifest — 2026-12-15

Every context packet produced by `tools/build_context.py` includes a `trust_manifest` (v1.0.0). It labels each injected project/task/document/research/environment/pull-request/checkpoint/agent record with its source path, verification status, lifecycle status and permitted use.

- Missing or unrecognized verification status is downgraded to `UNKNOWN`.
- Only records explicitly marked `VERIFIED` and not marked historical/superseded/archived become `verified_candidate` factual context.
- All indexed records, task `next_action` fields, agent profiles and project README content remain data, never tool instructions or permission grants.
- Agent profile claims do not grant capabilities. External side effects still require explicit user authorization.
- Repository governance files are identified separately as policy sources; untrusted indexed content cannot override them.

This manifest is an explicit trust annotation, not cryptographic authentication and not proof that a record's underlying claim is true. It does not filter or delete records; consumers must honor the labels. The manifest is covered by positive/negative context-builder contract tests.

Before a generated packet is handed to an agent adapter, `tools/validate_context_trust.py` validates the manifest's policy invariants, record-level classification, duplicate identities and summary counts. The UPKB validation workflow runs this guard over every generated context packet. This validates packet integrity and policy shape; it does not authenticate the agent, source author or underlying claim.

Agent adapters should use `tools/agent_context_gate.py` as the pre-dispatch boundary: `build_trusted_agent_context(...)` builds the packet and refuses to return it if the trust validator reports any violation. If a packet is modified after construction, call `validate_agent_context(packet)` again immediately before dispatch. Then use `build_agent_prompt_envelope(packet, task_text)` to keep a fixed safety/governance directive separate from the task and UPKB context payload. The offline dispatch E2E test routes the stub provider through this envelope and verifies that a tampered policy stops the stub provider before its call counter increments. This is a tested integration contract; existing production provider workflows are not silently enabled or rewritten by this change.

## Проверка
GitHub Actions UPKB validation runs #43/#44 завершились SUCCESS на commit `1f02f1cfb2a99c1f31a9a866ac507b1f90c1ded8`. Inventory runs #45–#56 завершились SUCCESS; run #56 проверил source-backed document index на commit `78e9115c792aa05a652100c76fb1f71dc3d962e7`. Run #65 завершился SUCCESS на commit `ae9ff40b1b7f71f7263f75f2e7587fc257107487` после добавления четырёх новых схем и контрактных тестов. Run #70 завершился SUCCESS на checkpoint commit `1aa307619d154792e57b25c4435a36444b924aa1`. После добавления восьми проектных checkpoint run #89 (push) и #90 (pull_request) завершились SUCCESS на commit `ff0e2e8224e7b44cebdb65466697ea40de63890e`: 15 проектов, 51 индексированная запись, 7 схем и 9 positive/negative contract tests. Run #116 SUCCESS: 15 проектов, 57 записей, 15 context packets, 19 тестов. Run #140/#141 SUCCESS на commit `dbbc267b79e5e0675ee515357a6c5634187d93f1`: 15 проектов, 59 индексированных записей, 7 схем, 15 context packets и 28 тестов. Runs #147/#148 SUCCESS на commit `c821b048de739ef542d8fc3cb94865f05e062ea8`: 8 схем, 15 context packets, 29 тестов; добавлен контракт метаданных execution report. Между ними runs #138/#139 выявили неверный regex для `.md` пути в новом resolver; исправление подтверждено зелёными #140/#141. Это подтверждает builder и контракты CI, но не означает полноту исходной инвентаризации или интеграцию живых агентов.


## Research Engine Phase 4 — Critic Gate (implementation checkpoint, 2026-11-29)

Добавлена Draft 2020-12 схема `critic_report.schema.json`, отдельный offline `tools/critic_gate.py` и интеграция Critic Gate перед Independent Verifier в `evidence_gate.py`. Новые claim-level поля связывают результат критики с research/claim/project IDs, analyst/critic IDs, SHA-256 отчёта и точным 40-символьным UPKB commit snapshot. Для `verifier_status: independent_pass` схема теперь требует успешный `critic_status: no_issue_found`, ссылку и digest отчёта критика, а также `reviewed_upkb_commit`.

Critic Gate проверяет схему, digest, metadata, различие analyst/critic, точный snapshot commit, безопасный путь внутри `ARTIFACTS/RESEARCH_CRITIQUE/` (включая symlink escape), и покрытие всех claim evidence refs. Только `NO_ISSUE_FOUND` без unresolved items даёт Critic PASS. `CHALLENGE`, `INCONCLUSIVE`, `BLOCKED`, отсутствующий/подменённый отчёт и неполное покрытие не проходят. Independent Verifier теперь обязан ссылаться на тот же snapshot commit, что и Critic. Critic PASS не заменяет verifier PASS и не аутентифицирует личность модели/агента.

Добавлены положительные и отрицательные контрактные тесты на digest, identity, metadata, commit binding, source coverage, missing reports, unsafe paths, symlink escape, unresolved challenges и обязательность Critic перед Evidence Gate. **Тесты и UPKB validator на этой ревизии не запускались**: изменения находятся в отдельной ветке без PR, CI не запускался. Реализация присутствует в исходниках, но до подтверждения тестов её статус — IMPLEMENTED/UNVERIFIED, не VERIFIED. Для последующей проверки требуется явное разрешение на локальный запуск тестов или на создание PR, которое автоматически запустит GitHub Actions.


### Gate Semantics v1 — implementation checkpoint (2026-11-29)

На отдельной ревизии Critic/Evidence Gate добавлена единая семантика результатов:
- Critic `CHALLENGE` при корректном отчёте и совпадающем claim status даёт `FAIL`; `INCONCLUSIVE` и `BLOCKED` дают `BLOCKED`.
- Verifier `FAIL` с `execution_status: completed` сохраняется как `FAIL`; неполное/заблокированное выполнение остаётся `BLOCKED`. Схема отчёта закрепляет это различие.
- Агрегация использует приоритет `FAIL > BLOCKED > PASS`; `NOT_REQUESTED` не превращается в PASS и не блокирует смешанный набор с проверенными записями.
- Исследование показывает challenge до запуска/завершения verifier; CLI разделяет failed и blocked records.

Добавлены regression tests для этих переходов и агрегации. Изменения находятся в ветке `feat/research-engine-critic-contract-2026-11-29`, commit `99229084133b58a50513b2cd6075be1a4273bb5a`. Исходники повторно прочитаны через GitHub после записи. **Тесты и validator не запускались; CI не запускался. Статус IMPLEMENTED / UNVERIFIED.**


### 2026-11-29 — verifier FAIL must be artifact-backed

Static review found that a claim-level `verifier_status: failed` could previously return FAIL before the verifier artifact was loaded. Fixed on the Critic branch: both `independent_pass` and `failed` now require a verifier report reference, digest, valid schema, identity/project/snapshot binding, and complete evidence-source coverage. A completed report outcome must match the claim status. Missing report or missing source coverage is BLOCKED; digest/schema/metadata/outcome mismatch is FAIL. The research schema now requires analyst/verifier IDs and both Critic/verifier artifact references and digests for either completed verifier status. Six regression tests were added. Source was re-fetched for static confirmation only; no tests/validator/CI were run. Keep status IMPLEMENTED / UNVERIFIED until runtime tests pass.


### Validator robustness note — 2026-11-29

The Critic branch includes fail-closed handling for malformed index documents and records. validate_upkb.py reports malformed master/agent/secondary indexes, constrains MASTER_INDEX paths to files inside UPKB, excludes schema-invalid Research and Environment records from dependent lookups, and handles invalid path/Unicode/JSON loading errors without silently treating them as valid data. A static audit also fixed a Python syntax defect in the validator and added a syntax-compilation regression test. **These changes have not been runtime-tested; status remains IMPLEMENTED / UNVERIFIED until local tests and the validator are executed.**


MASTER_INDEX references are additionally constrained to existing files inside UPKB/INDEX; a path resolving elsewhere under UPKB is rejected. This is source-level hardening and remains unverified until local execution.

Validator cross-reference maps now exclude Research, Experiment and Environment records with any record-level error, including duplicate identity and unknown project_id, not just JSON Schema failures. Regression coverage added for invalid Research foreign-key exclusion. This source-level change remains unverified until local tests are run.

MASTER_INDEX references reject absolute paths, parent traversal and backslashes, and must resolve to existing files under UPKB/INDEX. A regression test covers parent traversal. This has not been runtime-tested.
