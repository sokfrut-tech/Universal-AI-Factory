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


## GitHub Actions Evidence Collector v1 — 2026-12-16

Read-only collector UPKB/tools/collect_github_actions_evidence.py and schema SCHEMA/github_actions_evidence.schema.json cross-check the workflow_run event against fresh GitHub Actions API responses: repository, run ID, event, branch, checkout SHA, PR source/base SHAs, source jobs and required job conclusion. Checkout SHA stays separate from PR source SHA because GitHub may test a synthetic merge commit.

The collector runs only from the repository default branch, has actions:read / contents:read permissions, skips fork-origin runs and never checks out or executes source PR code. Its bounded JSON receipt is emitted into the collect job's plain-text log via UPKB/tools/emit_json_logs.py; no Actions artifact is uploaded.

## Independent read-only verifier job v1 — 2026-12-16

The separate verify job independently re-fetches source/observer run and job metadata. It compares all source job IDs/names/status/conclusion/runner IDs with the collector receipt and requires distinct GitHub-reported runner IDs for the required source job, collector and verifier.

Source CI produces minimal JUnit XML for the Factory Core/Scientific Center, Event Intelligence E0 and UPKB suites. Python unittest reports omit assertion values, traceback text, captured output and environment variables. UPKB/tools/emit_junit_logs.py emits approved report files as gzip/Base64 UAI_JUNIT_LOG_V1 chunks in the source job's ordinary plain-text log.

GitHub's Actions endpoint GET /repos/{owner}/{repo}/actions/jobs/{job_id}/logs returns a redirect to a plain-text log file; GitHub says the redirect URL expires after one minute. The verifier follows the HTTPS redirect, bounds the downloaded bytes, requires valid UTF-8 and reconstructs the exact marker chunks in memory. It verifies SHA-256 and exact raw sizes, then validates JUnit counters, unique testcase identities and zero failure/error/skip counts.

Verification class PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK means JUnit summaries were re-read and structurally validated. It does not prove that test code is correct, complete or resistant to deliberate manipulation. Runner IDs remain platform-reported, not cryptographically attested.

## Task Verification Evidence v2 — independent verifier binding

SCHEMA/task_verification_evidence_v2.schema.json and tools/validate_task_evidence_v2.py validate the opt-in Task Evidence v2 contract. The nested independent-verification result contains the SHA-256 of the required source job's plain-text logs, source job ID/runner ID, individual JUnit report hashes and summary counts. The interpretation remains JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED.

The validator requires a trusted coordinator context supplied separately from the task payload. The context binds source/observer run IDs, source/collector/verifier job IDs, three distinct runner IDs, PR source/checkout/base SHAs, required source job and a canonical verifier job-log URI. The context is rebuilt from fresh API/job-log data before use; it is never trusted merely because it was included in a task payload.

## Task Evidence v2 — trusted-context builder

UPKB/tools/build_task_evidence_v2_context.py reads collector and verifier JSON receipts from the collect and verify jobs' plain-text logs. It validates each bounded marker payload, re-fetches the source and observer jobs, reruns the independent verifier against live GitHub API values and source JUnit logs, then compares the stored verifier JSON against the newly computed result.

The resulting context records source/observer run IDs, source/collector/verifier job IDs and runner IDs, source/checkout/base SHAs, required source job, verifier job-log URI and report SHA-256. The context job emits its JSON receipt into its own plain-text log using UAI_JSON_LOG_V1. No source, observer or context Actions artifacts are required.

The context stage runs only for pull-request source runs, where a source/base/checkout SHA binding is available. Push events remain observable by collector/verifier, but no base SHA is guessed. GitHub also requires the `workflow_run` workflow file itself to exist on the default branch before the event can trigger it; see [GitHub's workflow_run event requirements](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run). The live observer can only be exercised after this trusted workflow is available on `main`; it is not activated from a Draft PR branch.

## Task Ledger opt-in Task Evidence v2 gate

factory_runner/task_ledger.py exports VerificationContextV2 and accepts optional verification_context_v2 / require_v2_evidence arguments. For task.verification_passed with contract_version=2, Ledger requires a valid v2 payload and a separate trusted context; it checks the payload before and under lock. For task.completed, the previous v2 verification is rechecked with the same context under lock. Incomplete v2 claims fail closed.

The Ledger itself does not query GitHub or read job logs. It receives the independently rebuilt context from the coordinator. V1 and legacy modes remain unchanged; old JSONL records are not migrated or rewritten. V2 is opt-in and is not enabled globally.

## Task Evidence v2 — trusted context consumer

factory_runner/task_evidence_v2_coordinator.py now retrieves the context JSON from the completed context job's plain-text log instead of looking for a task-evidence-v2-context artifact. It validates marker kind, chunk ordering, SHA-256 and size; checks the observer job identity/status; validates the context schema; and independently rebuilds the context again from the embedded source event and fresh GitHub API/job-log data.

TrustedTaskEvidenceV2 records context_job_id, context_job_logs_sha256 and context_payload_sha256. The consumer checks repository/base/tested checkout commit bindings before passing VerificationContextV2 to the existing ledger CAS gate. The supplied context receipt is not treated as a source of truth; it must match the freshly reconstructed context.

The adapter remains opt-in. It writes to the local Task Ledger only when explicitly called by its coordinator; it is not connected to the production dispatcher, does not launch a provider and does not change legacy/v1 ledger behaviour.

## Trusted Evidence Observer Workflow — static security contract

UPKB/tools/validate_trusted_evidence_workflow.py checks the trusted observer's reviewed invariants: exact two-workflow allowlist, completed workflow_run trigger, read-only permissions, three separate Ubuntu jobs, bounded timeouts, default-branch checkout with persisted credentials disabled, strict dependencies, source-job mapping and JSON-log receipt emission by all observer jobs.

The only third-party actions still used in this observer are actions/checkout and actions/setup-python, each pinned to the reviewed immutable commit SHA. The validator rejects unpinned or unreviewed actions and also forbids actions/upload-artifact / actions/download-artifact in this workflow.

## Storage-independent semantic test evidence — 2026-12-16

The entire source → collector → verifier → context chain now uses GitHub Actions job logs:
1. Source CI emits JUnit summaries as UAI_JUNIT_LOG_V1 markers.
2. Collect emits its bounded source run/job JSON receipt as UAI_JSON_LOG_V1.
3. Verify reads the collect log, independently re-fetches source/API metadata and JUnit logs, then emits its verifier receipt into its own log.
4. Context reads collect and verify logs, reruns the checks against live API data and emits Task Evidence v2 context into its own log.
5. The opt-in Task Ledger v2 coordinator reads the context job's plain-text log and rebuilds the context once more before accepting it.

UPKB/tools/job_log_transport.py reads the plain-text log bytes returned by GitHub. It enforces a 16 MiB response limit and strict UTF-8 decoding. The marker parser checks exact key/name, contiguous chunks, metadata agreement, Base64/gzip validity, raw byte length and SHA-256. JSON receipts are limited to 2 MiB; source JUnit XML files are limited to 1 MiB. No Actions artifact upload/download is used in this evidence chain, so it no longer consumes Actions artifact storage quota. GitHub job logs remain subject to GitHub's own retention/access policy.

**Trust limitation:** hashes protect the integrity of payload bytes between emit and re-read. They do not authenticate the emitting runner or prove the adequacy/truth of PR-controlled test code. Runner IDs remain platform-reported.
