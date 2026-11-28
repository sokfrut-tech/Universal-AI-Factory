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

Добавлены positive/negative contract tests для legacy research compatibility, новых research/experiment records, неверных hash/enum/timestamps и нарушенных cross-index references. **Эти новые тесты пока не запускались; CI не запускался.** До выполнения тестов изменения остаются в feature branch и не считаются прошедшими проверку. Research и experiment indexes пока не содержат seed records.

## Проверка
GitHub Actions UPKB validation runs #43/#44 завершились SUCCESS на commit `1f02f1cfb2a99c1f31a9a866ac507b1f90c1ded8`. Inventory runs #45–#56 завершились SUCCESS; run #56 проверил source-backed document index на commit `78e9115c792aa05a652100c76fb1f71dc3d962e7`. Run #65 завершился SUCCESS на commit `ae9ff40b1b7f71f7263f75f2e7587fc257107487` после добавления четырёх новых схем и контрактных тестов. Run #70 завершился SUCCESS на checkpoint commit `1aa307619d154792e57b25c4435a36444b924aa1`. После добавления восьми проектных checkpoint run #89 (push) и #90 (pull_request) завершились SUCCESS на commit `ff0e2e8224e7b44cebdb65466697ea40de63890e`: 15 проектов, 51 индексированная запись, 7 схем и 9 positive/negative contract tests. Run #116 SUCCESS: 15 проектов, 57 записей, 15 context packets, 19 тестов. Run #140/#141 SUCCESS на commit `dbbc267b79e5e0675ee515357a6c5634187d93f1`: 15 проектов, 59 индексированных записей, 7 схем, 15 context packets и 28 тестов. Runs #147/#148 SUCCESS на commit `c821b048de739ef542d8fc3cb94865f05e062ea8`: 8 схем, 15 context packets, 29 тестов; добавлен контракт метаданных execution report. Между ними runs #138/#139 выявили неверный regex для `.md` пути в новом resolver; исправление подтверждено зелёными #140/#141. Это подтверждает builder и контракты CI, но не означает полноту исходной инвентаризации или интеграцию живых агентов.
