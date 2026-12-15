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


## Verifier Run Manifest v1 — declared evidence contract

Added `SCHEMA/verifier_run_manifest.schema.json` and the offline semantic validator `tools/validate_verifier_run_manifest.py`. The v1 manifest binds task/project/repository, base and tested commits, source-tree digest, expected artifact digests, required checks, timestamps, evidence URI metadata, and declared executor/verifier/runner identities. The coordinator must supply all expected identities, revision values, artifact digests, check IDs and evidence-host allowlists independently of the manifest.

**Trust limitation:** v1 is deliberately `DECLARED_ONLY`. Runner attestation is fixed to `UNAUTHENTICATED`; isolation booleans and artifact/evidence digests are self-reported declarations. Different principal/trust-domain strings do not authenticate separate processes or trust domains. The validator does not fetch evidence, recompute remote digests, persist replay state, or upgrade a run to authenticated independence. Replay detection is only possible when the coordinator supplies trusted previously-seen run IDs/nonces. A future trusted collector and CI-isolated verifier adapter are required before authenticated status can be claimed.

Positive/negative tests cover context and digest mismatch, missing/duplicate checks, principal and trust-domain collisions, self-asserted authentication, noncanonical/untrusted URIs, replay inputs, chronology and schema failure. CI discovers the tests through `python -m unittest discover -s UPKB/tests -p "test_*.py" -v`.


## GitHub Actions Evidence Collector v1 — 2026-12-15

Добавлены read-only сборщик `tools/collect_github_actions_evidence.py` и схема отчёта `SCHEMA/github_actions_evidence.schema.json`. Сборщик сверяет payload события `workflow_run` с GitHub Actions REST API: репозиторий, ID запуска, тип события, branch, точный checkout SHA, SHA head/base PR, состояния jobs и обязательные job names. Checkout SHA и source-branch SHA хранятся отдельно, поскольку PR workflow может тестировать синтетический merge commit.

Сборщик может по точному имени загрузить артефакт из того же workflow run, проверить GitHub digest (если опубликован) и пересчитать SHA-256 ZIP и каждого regular-file member в памяти. Архивы ограничены по размеру/числу файлов; traversal, symlink, special entries, encrypted ZIP и дубликаты отклоняются. Файлы не распаковываются на диск и не исполняются. GitHub redirects разрешены только по HTTPS к allowlisted storage host; bearer token не пересылается на storage host.

Workflow `.github/workflows/trusted-evidence-collector.yml` запускается по `workflow_run` после UPKB validation и Factory Core tests, использует default branch, не checkout-ит код PR и имеет только `actions: read` / `contents: read`. Fork-origin runs пропускаются. Сформированный report загружается как отдельный artifact.

**Границы доверия:** `COLLECTED` означает, что metadata получены и согласованы, а не что runner аутентифицирован или verifier независим. Статус job не доказывает семантическое качество теста. SHA-256 подтверждает байты, полученные сборщиком, но не истинность их содержимого. Никаких production provider dispatch, ledger writes, permissions expansion или main-branch changes эта интеграция не выполняет.

Положительные и отрицательные контрактные тесты запускаются общим `python -m unittest discover -s UPKB/tests -p "test_*.py" -v`.


## Independent read-only verifier job v1 — 2026-12-15

В observer workflow добавлен отдельный job `verify` на другом GitHub-hosted runner. После загрузки collector report он независимо повторно запрашивает source run, полный список jobs, observer run и его jobs через GitHub Actions REST API. Он сверяет все source job IDs/names/status/conclusion/runner IDs с report и проверяет точный checkout SHA отдельно от PR source/base SHA.

Verifier требует три присутствующих и попарно различных platform-reported `runner_id`: у обязательного source CI job, collector job и verifier job. Collector и verifier имеют только `actions: read` / `contents: read`, работают отдельными jobs, checkout-ят только default branch и не исполняют source PR code или содержимое artifacts.

Успех получает статус `PLATFORM_METADATA_RECHECK_AND_RUNNER_SEPARATION`. Это подтверждает повторную проверку GitHub API metadata и различие runner IDs, сообщённых GitHub. Это НЕ криптографическая аттестация runner/process и не доказательство семантической корректности тестов. При недоступном или повторяющемся runner ID verifier отказывает, а не понижает требование.


## Task Verification Evidence v2 — independent verifier binding

Добавлена отдельная Draft 2020-12 схема SCHEMA/task_verification_evidence_v2.schema.json и чистый семантический валидатор tools/validate_task_evidence_v2.py. V2 сохраняет поля Task Evidence v1 и добавляет полный результат независимой проверки GitHub Actions плюс ссылку и SHA-256 артефакта результата.

Валидатор требует отдельный trusted coordinator context, переданный вне payload. Он должен быть построен по свежим GitHub API ответам и SHA-256 фактически скачанных байтов отчёта, а не скопирован из самого проверяемого payload. Контекст связывает source/observer run IDs, source/collector/verifier job IDs, три runner IDs, PR source SHA, фактический checkout SHA, base SHA, required job, canonical run URI и hash артефакта. Без контекста, при несовпадении идентификаторов/коммитов/хеша/URI или повторяющихся job/runner IDs проверка отклоняется.

**Граница внедрения:** v1 не меняется. Ledger runtime, переходы, reducer и исторические JSONL записи не изменены. В текущем этапе v2 — только схема и pure/offline validator; реальное получение verifier artifact и построение trusted context будущий coordinator adapter должны выполнить отдельно. Нельзя считать v2 принятой записью ledger до появления этого адаптера и проверки реального observer workflow. GitHub platform metadata остаются негарантированным криптографически источником; PASS не доказывает семантическую достаточность тестов.


## Task Evidence v2 — GitHub trusted-context builder

Добавлен read-only coordinator adapter tools/build_task_evidence_v2_context.py и третий job context в trusted-evidence-collector workflow. Adapter скачивает только два ожидаемых JSON member из collector/verifier artifacts выбранного observer run, проверяет ZIP-пути/тип файлов/лимиты, пересчитывает ZIP/member SHA-256 и сравнивает GitHub artifact digest, если он опубликован. Затем валидирует independent-verification result по схеме и повторно запускает независимую проверку по исходному workflow_run event и свежим GitHub API данным.

На выходе формируется отдельный trusted_context для Task Evidence v2: source/observer run IDs, source/collector/verifier job IDs, три различных runner IDs, source/checkout/base SHAs, required source job, canonical observer run URI и пересчитанный SHA-256 verifier-report bytes. Workflow сохраняет файл как task-evidence-v2-context-{source_run_id}. Контекст нельзя строить из самого payload; он строится из API и артефактов именно выбранного observer run.

**Граница:** adapter не пишет в Task Ledger, не меняет transition/reducer и не переписывает журналы. V2 пока не включён в runtime ledger. GitHub platform metadata не являются криптографической аттестацией, SHA-256 подтверждает байты, но не истинность теста. Для v2 сейчас обязательны PR source/base/checkout SHAs; push без base SHA отклоняется, а не угадывается.


## Task Ledger opt-in Task Evidence v2 gate

factory_runner/task_ledger.py теперь экспортирует VerificationContextV2 и принимает необязательные аргументы verification_context_v2 / require_v2_evidence. Для события task.verification_passed с contract_version=2 Ledger требует корректный v2 payload и отдельный trusted context. Он проверяет payload до lock и повторно под lock. На task.completed последний v2 verification event повторно проверяется тем же контекстом под lock; без него завершение блокируется. Неполные v2 claims также fail-closed.

Контекст VerificationContextV2 содержит обычный VerificationContext и defensive immutable copy полей independent verification, полученных доверенным coordinator adapter. Ledger не запрашивает GitHub и не загружает артефакты; caller должен передать контекст отдельно от проверяемого payload. Контекст нельзя строить из payload. Audit без контекста возвращает verification_unproven; с совпадающим контекстом — v2_verified; с несовпадающим — verification_invalid.

**Совместимость:** v1 и legacy режим по умолчанию не меняются, старые JSONL записи не мигрируются и не переписываются. v2 остается opt-in, не включается глобально. Caller обязан быть доверенным координатором. Python context object сам по себе не является криптографической аттестацией, а GitHub runner IDs остаются platform-reported.


## Task Evidence v2 — trusted context consumer

factory_runner/task_evidence_v2_coordinator.py добавляет opt-in потребитель артефакта контекста и wrapper записи verification/completion через Task Ledger. Потребитель принимает только один context artifact с точным именем task-evidence-v2-context-{source_run_id} из выбранного observer run; требует явную привязку artifact.workflow_run.id, отсутствие expiry, completed/success observer run, trusted workflow path и authoritative default branch из GitHub repository API.

Receipt JSON читается только после bounded ZIP проверки и пересчёта ZIP/member SHA-256; GitHub digest сверяется, если опубликован. Встроенный source event payload проверяется по hash, после чего context builder повторно запрашивает GitHub API, заново скачивает source collector/verifier artifacts и пересобирает независимый результат. Сохранённый trusted_context не используется как источник истины: он должен точно совпасть с заново собранным контекстом.

Полученный VerificationContextV2 строится из повторно рассчитанных полей; task VerificationContext обязан совпадать с repository/base/tested checkout commit. append_verified_task_evidence_v2 сравнивает независимую часть task payload с свежим verifier result и делегирует append_event; при task.completed контекст заново собирается и передаётся для повторной проверки предыдущего v2 verification под lock.

**Граница:** адаптер read-only к GitHub, но явно выполняет локальную ledger append операцию только когда его вызывает координатор. Он не подключён к существующему production dispatcher, не запускает provider и не включает v2 глобально. Все старые режимы и журналы остаются прежними.


## Trusted Evidence Observer Workflow — static security contract

Добавлен pure/offline validator tools/validate_trusted_evidence_workflow.py и 12 негативных/положительных регрессионных тестов в tests/test_trusted_evidence_workflow_security.py. Они закрепляют allowlist двух source workflows, completed workflow_run trigger, только actions:read / contents:read, отсутствие pull_request_target/write/id-token и произвольных secrets, три отдельные ubuntu jobs с ограниченным timeout, checkout только default_branch с persist-credentials:false, строгие job dependencies и отсутствие checkout/исполнения source PR.

Context job теперь явно запускается только при `workflow_run.event == 'pull_request'`; collector и verifier остаются доступными для push metadata. Это нужно потому, что Task Evidence v2 требует явный PR base SHA; для push base commit не угадывается.

Ограничение: статический policy validator — это regression guard для reviewed YAML-инвариантов, а не полноценный YAML parser или GitHub Actions supply-chain attestation. Сторонние actions privileged observer закреплены на immutable commit SHA; точные ревизии и проверки описаны выше в Trusted Evidence Workflow Security Contract.


## Independent semantic test evidence — 2026-12-15

Source workflows publish secret-free JUnit summaries:
- Factory Core: factory_runner/Scientific Center, Event Intelligence E0, UPKB contract suites.
- UPKB validation: UPKB contract and local Ollama worker mock-transport suites.

UPKB/tools/run_unittest_report.py emits only test identities, statuses, durations and aggregate counters. It omits assertion values, tracebacks, test output and environment variables. The privileged trusted observer requests one exact source artifact per workflow; its collector hashes the ZIP/member bytes and its separate verifier downloads the artifact again, compares hashes and parses only the reviewed JUnit file set in memory.

The verifier rejects missing/expired/cross-run artifacts, digest mismatch, unexpected/missing files, unsafe ZIP entries, DTD/entity declarations, malformed XML, inconsistent counters, duplicate testcase identities, failures/errors/skips and counts below the reviewed minimum. ZIP/XML payloads are never extracted or executed.

**Trust limitation:** JUnit is a structured report, not a proof of the truth or adequacy of the tests. The PR under test can still modify test code or its report generator. The verifier reports JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED; GitHub runner IDs also remain platform-reported rather than cryptographically attested.
