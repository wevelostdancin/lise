# LISE — спецификация независимого open-source сервиса

> **Историческое видение (27.11.2026), non-normative.** Числа и слои ниже —
> снимок на ту дату (v0.11.0, схема v5, 683 теста); актуальное состояние и
> очередь — в [PLAN.md](../docs/plans/PLAN.md), живой контракт — в
> [CONTRACT.md](../CONTRACT.md). Слои L3/L4/L6 (LangGraph, sandbox, FastAPI/UI)
> этой спекой описываются как целевое видение, а не как план работ внутри
> stdlib-пакета.

Дата: 27.11.2026. Статус: продуктовый дизайн; ядро v0.11.0 реализовано, схема БД v5, L0-инкремент закрыт (§7.5), L2-инкремент частично (§7.3: производитель графа, темпоральные границы и классификация противоречий по объёму/времени/направлению закрыты; сохранённый вердикт ещё ждёт), тесты проходят (683); шов фасетного экстрактора v0.9a, его транспорт v0.10 и скорер фасетов v0.11 закрыты (§7.7 п. 9–11), следующий шаг — L5 eval (арена, citation_fidelity, калибровка на temporal held-out); сервисные слои L3/L5 ещё не реализованы. Lise — независимый продукт, не часть Loom и не его подпроект. Исторический контекст выноса explore из Loom описан во внешнем LOOM_EXPLORE_ADDENDUM.md (в репозиторий не включён).
Основание: исторический read-only аудит 62 репозиториев (4.3 GB, shallow clone, manifest.tsv) и 10 отчётов тиммейтов; исходные отчёты и манифест в репозиторий не включены. Ни один репозиторий не закрывает полный цикл; платформа собирается из проверенных паттернов и трёх собственных новых механизмов.

## 0. Что именно проектируем и почему

Цель продукта: независимый мультиагентный сервис для комплексного и эффективного исследования научной литературы: рой агентов ищет статьи → анализирует источники → синтезирует гипотезы → проверяет их по литературе. Объём: только тексты и научные публикации; лабораторные данные и wet-эксперименты в текущий скоуп не входят. Требования: production-качество, open source, self-hostable, превосходство над рассмотренными проектами.

Критерии успеха (проверяемо):
1. Каждое утверждение в отчёте привязано к цитате с точным смещением в исходнике, DOI/PMID и статусом отзыва; доля «цитата с совпадающим offset + не отозван + корректный ключ» измеряется автоматически.
2. Новизна оценивается отдельно от качества ответа, с датой публикации и citation graph; оценка устойчива к переформулировке промпта (тест пермутаций) и калибруется на временно́м held-out наборе.
3. Рой агентов работает на durable очереди с lease/idempotency, budget/spend ledger и human-in-the-loop; долгий research-world-state переживает рестарт.
4. Любой LLM-код исполняется в изолированном контейнере с таймаутом и белым списком инструментов.
5. Все используемые зависимости имеют совместимые лицензии; данные с non-commercial/share-alike лицензиями отделены в license-aware слой.

### 0.1 Текущее состояние реализации (27.11.2026)

Спека описывает целевой сервис; в репозитории сейчас реализовано ядро `lise`
v0.11.0, детерминированный L0-инжест, шов фасетного экстрактора v0.9a, его транспорт v0.10 и скорер фасетов v0.11:

- есть: SQLite-ядро (WAL, одна транзакция на прикрепление, append-only аудит
  и версии гипотез), 5 типизированных сущностей (paper, claim, method,
  hypothesis, entity) с лимитом payload 4 KiB, quote offsets (start,end),
  детерминированный citation_token, retraction-поля и запрет claim к
  отозванной статье, evidence-рёбра supports/refutes/neutral с confidence и
  reviewer, citecheck, канонические узлы entity с CURIE-идентичностью,
  нормализованными именами и детерминированным резолвом, рёбра mentions с
  обязательными justification/source, темпоральные границы рёбер
  (`valid_from`/`valid_to`, полуоткрытый срез `as_of` через `links_of`/`links_to`),
  детерминированный производитель графа (`extract_mentions`) и батч-контракт
  экстрактора (`lise extract`) для claims+entities+mentions одной транзакцией,
  читаемый резолвер противоречий (`lise.resolve.contradiction_matrix`, CLI
  `lise contradictions`), трёхфазный шов фасетного экстрактора (`lise.extractor`,
  v0.9a, без сети), FTS5-поиск, топики, CLI; ноль runtime-зависимостей;
  схема v5 с миграциями v1-v5; тесты проходят (683);
- L1 production-инкремент (§7.5): артефакты с контентной адресацией по sha256 и
  проверка цитаты по реальному тексту (`artifact[start:end] == quote`) в
  `attach_claim` и `citecheck`; каноническая идентичность статей
  (`paper_identifiers`, `dedupe_key` + уникальный индекс) и дедуп claim по
  citation_token; SQL только в сторе (`LiseStore.corpus()`); пагинация
  `list_entities(limit, offset)` и `list_topics` одним запросом; lineage
  (agent/model/prompt/tool/query/run) и манифест рана (`corpus_runs`, `run_id`
  в audit и версиях гипотез);
- L0-инжест (§7.5 шаг 2): HTTP-клиент с точным allow-list хостов, per-host
  pacing, Retry-After, лимитом ответа и проверкой redirect; постоянный per-item
  кэш с digest и TTL; адаптеры OpenAlex, Crossref, PubMed, Europe PMC, arXiv,
  bioRxiv/medRxiv; нормализация JATS в канонический текст с картой
  «сырые байты → смещения»; license-aware гейт; трёхзначный watcher отзывов с
  evidence-артефактом и audit; freshness-манифест рана; CLI `ingest`/`refresh`/
  `cache`/`sources`;
- нет: PDF/HTML-парсера полного текста, Unpaywall, Temporal Novelty Auditor,
  рейтинги противоречий, извлечение фасетов и сохранённый вердикт, внешние KG,
  durable очереди,
  песочниц, eval-арен, FastAPI, web UI, OpenTelemetry. Human-gated promotion удалён.

Публичные сигнатуры реализованного ядра зафиксированы в `CONTRACT.md`.
Слои ниже — дизайн, а не факт реализации; порядок добавления смотри в §5.
Аудит кодовой базы v0.2.0, скрытые дыры L1 и production-дорожная карта — в §7.

## 1. Три новых механизма — вклад платформы

Существующие проекты дают отдельные куски. Превосходство достигается не «больше агентов», а тремя отсутствующими на рынке механизмами.

### 1.1 Evidence Ledger вместо «контекста из PDF»
Неизменяемый, версионированный объект доказательства. Прототип — Context/PQASession из PaperQA2 (analysis/rag-core.md: types.py:238-385), но расширен:
- source_kind (pubmed|europepmc|openalex|biorxiv|cochrane|kg|experiment), pmid, doi, openalex_id;
- quote_offsets (start,end) по образцу ScholarQA quote→offset→inline citation (scholar_qa.py:230-341);
- retrieved_at, published_at, is_retracted, retraction_checked_at (перепроверка перед генерацией, а не только на ingest — в PaperQA2 процессор выключен по умолчанию, clients/__init__.py:25-35);
- license и allowed_use; citation_token (Munin source_ledger) — модель печатает токен, а не DOI/авторов;
- lineage: агент, запрос, инструмент, версия промпта.

### 1.2 Temporal Novelty Auditor
В аудите ни один репозиторий не реализовал настоящую темпоральную новизну: в BioDisco это LLM-балл 0-5 и сортировка по году (agents_evidence.py:560-573), в BioAgents пустое поле novelty, в Biomni/Bioinformagus exact match и ROUGE; start_year у BioDisco уходит только в заголовок (agents_auto_background.py:74), фильтр дат захардкожен 2018/01/01 (pubmed_query.py:150).
Собственный контур:
1. knowledge_cutoff пользователя фиксируется в run manifest.
2. Детерминированный prior-art search: DOI/название/entity-normalized запросы в OpenAlex, S2, Crossref, PubMed, bioRxiv/medRxiv + citation graph (RRF k=60 из litsearch-ii aggregate.py:48-72).
3. Кандидаты после даты гипотезы помечаются как «поздний приоритет» и не дают ложной новизны.
4. LLM-судья получает только извлечённые цитаты и список фасетов (purpose/mechanism/evaluation/application, как в Idea Novelty Checker); не видит формулировку самой гипотезы при оценке prior art — снижает эффект переформулировок.
5. Stability gate: 3 переформулировки промпта; если вердикт меняется — гипотеза получает статус unstable, а не «novel». Основание: arXiv:2610.02022 (>50% инверсий).
6. Калибровка на temporal held-out: статьи после cutoff с известной датой как positive prior art, пермутированные графы Hetionet и колонка unbiased как negative control (analysis/kg-data.md).

### 1.3 Claim graph с support/refute рёбрами
Гипотеза — не строка и не ранг, а версионированный узел: hypothesis_version → evidence_token[] → relation (supports|refutes|neutral) → confidence → reviewer_id. Сравнение гипотез через Elo/Glicko-2 с обязательным двойным order-swapped judge (Benchmate) и near-duplicate gate до турнира (Kaimen, raktim). Так устраняется главная проблема аналогов: правдоподобная, но не новая гипотеза попадает в топ.

## 2. Архитектура по слоям

L0 Ingestion & freshness. Адаптеры (только литературные источники): PubMed E-utilities, Europe PMC, OpenAlex, Semantic Scholar, Crossref, bioRxiv/medRxiv, Unpaywall. Источники лабораторных данных (ClinicalTrials.gov, Open Targets, ChEMBL, PubChem) в текущий объём не входят. Фетч-слой целиком по образцу litsearch-ii http.py:21-130: allow-list хостов, per-host pacing (NCBI 0.4s, arXiv 3.0s, OpenAlex 0.1s), Retry-After, LRU 256/900c, лимит 8 MiB. pyalex оборачивается с max_retries>=2 (по умолчанию 0, api.py:46-54). Манифест свежести по образцу source-versions.tsv + RUN_DATE: url дампа, retrieved_at, checksum, версия источника.

L1 Evidence store. В v0.2 хранилище — SQLite + FTS5: embedded, self-hostable, bulk-данные — в артефактах. Qdrant подключается позже как опциональный движок за существующим швом `CorpusStore`, а не переписыванием ядра (BM25 по payload + server-side RRF/DBSF, lib/shard/src/query/mod.rs:114-145) с фиксированными k и tie-break. Postgres — только если появится реальная потребность в многопользовательском сервере (source/evidence/span/hypothesis/edges/run/ledger). Chroma используется как ориентир API (operator.py:1144-1236), не как зависимость. Обязательный citecheck в режиме enforce (Munin citecheck.py:57,427-520) и проверка «цитата-рассуждение» (ScholarQA tests/test_citation_validation.py:74-87).

L2 Claim graph (только из текстов). Единая схема версионированного ребра: entities(node_id,type,source,curie,label,aliases,license,valid_from,valid_to); edges(edge_id,relation,display_relation,x_id,y_id,confidence,source,pmid,justification,resolve_method,created_at,license). Граф строится из статей и извлечённых claims; внешние биомедицинские KG (PrimeKG, Hetionet, MONDO, DrugBank/UMLS) и связанные лицензионные ограничения в текущий объём не входят. Резолв: детерминированные DOI/нормализованный заголовок → embedding-кандидаты → человеческий гейт. Каждое ребро обязано нести justification и источник; версия ребра сохраняется, а не перезаписывается.

L3 Swarm orchestration. Ядро — LangGraph StateGraph (Pregel): типизированный state с reducers, versioned checkpoints, interrupt()/Command для HITL, retry/timeout (graph/state.py:1178, types.py:983, checkpoint/base/__init__.py:93). Дurable очередь задач — Postgres/SQLite с lease и idempotency (Kaimen supervisor.py:240), append-only spend ledger (guy915), event stream и middleware одобрений по образцу ag2 (ag2/agent.py:12, middleware/builtin/llm_retry.py:13). Prefect — только как scheduler/retry/observability, не как ядро (flows.py:152, server/orchestration/policies.py:30).
Роли роя: Scout (STORM persona-generated questions, persona_generator.py:56-154), Retriever, Screener (ASReview active learning, learner.py:67-219), EvidenceCurator, Ideator (ResearchAgent generate-review-refine, research_pipeline.py:43), Critic (5 метрик), NoveltyAuditor, Tournament judge (двойной order-swapped), Evolution operator, MetaReviewer. Роли, работающие с лабораторными данными, в текущий объём не входят.

L4 Tools & sandbox. Реестр инструментов по образцу ToolUniverse (execute_function.py:500, http_utils.py:226, cache/sqlite_backend.py:29) с обязательной schema validation и STRUCTURED ToolError. Статические описания инструментов в стиле Biomni tool_description/*.py (~224 записи), но исполнение — отдельный контейнер с seccomp/landlock/Seatbelt и таймаутом (guy915), никакого exec() в глобальном namespace (Biomni support_tools.py:13-31) и никаких AST-песочниц для непроверенного кода (smolagents local_python_executor.py:156). MCP — adapters, но не единственный транспорт; поставщик Search/LLM заменяем через интерфейсы Query/Source/Evidence/Citation (антипаттерн Robin: JobNames.CROW/FALCON, configuration.py:242-319).

L5 Evaluation (eval-first). Арена по образцу Aviary LFRQA (lfrqa/env.py:27-297): pairwise, A/B-swap, фиксированный seed, 2-3 независимых судьи вместо одного, рубрика RAG-QA Arena, награды +1/0/-1, решение пишется в storage. Метрики: citation_fidelity, retraction_free_rate, novelty_stability, calibration_error (temporal held-out), time_to_discovery (ASReview Simulate, simulate.py:235-339), graph_negative_control. Тестировать саму оценку: в Aviary reward-карты датсета и env расходятся (labbench/task.py:379 vs lfrqa/env.py:247), тест только конструктора (test_lfrqa_env.py:31-47).

L6 Interface & ops. FastAPI + CLI + web UI: обзор гипотез, граф поддержки/опровержения, source ledger, human gates, diff версий гипотез. OpenTelemetry, структурированные логи, воспроизводимый run bundle (манифест версий источников/промптов/моделей/seed). Watcher непрерывной актуальности — по образцу alphaXiv OpenResearch watch.rs:26-56,896-952: дешёвая модель, лимиты частоты и размера дайджеста, SQLite-журнал выводов, recovery после рестарта, пометка «data, not instructions». GitHub Actions/cron — только триггер, не хранилище состояния.

## 3. Что брать, что не брать (по кодам тиммейтов)

| Брать как есть | Источник | Не брать | Причина |
|---|---|---|---|
| Context/PQASession + MMR, retraction processor | rag-core.md | PaperQA2 как единственный источник | локальный Tantivy, нет live PubMed/bioRxiv, retraction выключен |
| quote→offset→inline citation, ClusterPlan | rag-core.md | вики-политику STORM | bioRxiv/medRxiv помечены GENERALLY_UNRELIABLE (retriever.py:97-102) |
| citation-token + citecheck enforce | rag-core.md | модель, печатающая DOI сама | галлюцинация метаданных |
| durable queue + lease/idempotency, Elo | co-scientist-hy4.md | jataware (MIT + Commons Clause) | запрет продажи; нет persistence |
| spend ledger + sandbox + offline eval | co-scientist-hy4.md | raktim вендоренный x_code | ~500k строк без guardrails |
| двойной order-swapped judge | co-scientist-hy4.md | state.json без блокировок, hash-эмбеддинги | гонки, ложная дедупликация |
| v3 checkpoint/sidecar-git/bounded process | ai-scientist-hy4.md | лицензию v1/v2 | кастомная, запрет публикации без disclosure |
| чекпоинтинг и UCB-банк гипотез | idea-hypo-hy4.md | молчаливые except, ошибка как ответ LLM | скрытые сбои |
| condition-first селекцию + KG-верификацию | idea-hypo-hy4.md | импорт-время загрузку графа | SciAgents graph.py:13 |
| ToolUniverse registry/retry/TTL cache | biomed-clinical-hy4.md | GeneGPT-произвольный URL от LLM | SSRF |
| BioMaster phase gates + JSONL возобновление | biomed-clinical-hy4.md | AutoBA while-цикл и голый bash | бесконечный ретрай |
| версионированные чекпоинты + HITL | infra-agents-hy4.md | AST-песочницу smolagents | не изоляция ОС |
| Prefect как scheduler | infra-agents-hy4.md | Prefect как ядро | операционная тяжесть |
| fetch-слой litsearch-ii целиком | kg-data.md | pyalex retries=0 | сбои на лимитах |
| Unit-схему версионированного ребра | kg-data.md | статические дампы PrimeKG/Hetionet | нет истории ребра |
| watcher OpenResearch | ecosystem.md | GitHub Actions как состояние | расписание отключено |
| Qdrant server-side RRF | ecosystem.md | hosted-only search Chroma | не self-hostable |

Строки таблицы, касающиеся внешних KG и датасетов (Hetionet, PrimeKG, CTD, ChEMBL), — исторический аудит; для текущего объёма («только тексты и научные статьи») они не являются планом работ. LICENSE-фильтр нужен лишь для заимствованного кода и текстовых источников.

## 4. Лицензионная гигиена

Разрешено к заимствованию кода: Apache-2.0 (PaperQA2, Ai2 Scholar QA, Munin, Co-Scientist Kaimen, guy915, AI Scientist v3, LangGraph MIT, ag2 Apache-2.0, smolagents Apache-2.0, Prefect Apache-2.0, ASReview Apache-2.0, Qdrant Apache-2.0, BioDisco MIT по LICENSE в репозитории, Biomni Apache-2.0, ToolUniverse Apache-2.0, TxAgent MIT, pyalex MIT, litsearch-ii MIT, ChicagoHAI MIT, HypoAgent MIT, freephdlabor MIT, cherchoux MIT).
Не переносить: AI Scientist v1/v2 (кастомная, disclosure + запрет диагностики без врача), jataware open-coscientist (MIT + Commons Clause — запрет продажи), SciAgents (конфликт LICENSE.txt Apache-2.0 vs setup.py MIT), LitLLM skill (Apache-2.0/MIT конфликт).
Нет LICENSE — не копировать код без разрешения авторов: ResearchAgent, AutoSurvey, BioAgents/bio.xyz, MedAgents, Benchmate, Idea Novelty Checker, jkitchin/literature-alerts, keith-hazleton/lit-monitor, TIGER OpenResearcher, CellAgent, ai4nucleome/BioMaster (в корне без LICENSE, вложенный MIT).
Данные: S2 API CC BY-NC (не для коммерческого использования), ChEMBL CC BY-SA 3.0, CTD бесплатно только некоммерция, MONDO CC BY 4.0 (LICENSE:1 — исправляет LICENSE_MATRIX.tsv), DrugBank/UMLS в PrimeKG требуют ручной загрузки и лицензии. Эти ограничения относятся к историческому аудиту внешних датасетов и в текущий текстовый объём не входят. Для заимствованного кода вести file-level provenance и license-aware фильтр по факту лицензии, а не по имени флага (Biomni commercial_mode расходится с документацией, a1.py:876-896).

Semantic Scholar API — CC BY-NC, поэтому в open-source продукте под Apache-2.0 он либо не используется, либо включается явным флагом с ограничением. Решение принимается до Фазы 1.

## 5. План реализации

Порядок фаз пересматривается: аудитор новизны (Фаза 3) может идти раньше роя (Фаза 2), потому что он и есть дифференциатор.

Фаза 0 (2-3 недели): CI на 3.11-3.13, адаптеры OpenAlex + Europe PMC, инжест с дедупом, eval-контракт с первыми тестами. uv-проект, lock, Apache-2.0, схема v1, CLI и ядро уже сделаны. Никаких агентов.
Фаза 1 (4-6 недель): инжест и дедуп (детерминированные ключи → SapBERT → SBERT → human gate), quote offsets, retraction recheck, citecheck enforce, Qdrant hybrid, метрика citation_fidelity. Вход: 100 вручную проверенных статей по биомедицинской теме.
Фаза 2 (6-8 недель): LangGraph state machine, durable очередь с lease/idempotency, роли Scout/Retriever/Screener/Curator/Ideator/Critic, HITL, spend ledger, Elo tournament с двойным судьёй. Sandbox для любого кода.
Фаза 3 (6-8 недель): Temporal Novelty Auditor, stability gate, калибровка на temporal held-out, negative controls, метрика novelty_stability. Это главный кандидат на публикацию и основное отличие от аналогов.
Фаза 4 (8-12 недель): версионный claim-граф на основе статей и цитат, tool registry, human review графа, связность гипотез и источников. Внешние KG и лабораторные данные — вне текущего объёма.
Фаза 5 (4-6 недель): watcher актуальности, дайджесты, feedback star/dismiss, восстановление после рестарта.
Фаза 6 (4-6 недель): безопасность (SSRF guard, песочница, secret scanning), лицензионный аудит, документация, бенчмарк-релиз, v1.0.

## 6. Честные ограничения аудита

- Код читался, но не выполнялся: тесты, пайплайны и бенчмарки не запускались (read-only по просьбе задачи).
- Большие дата-артефакты Hetionet доступны только как Git LFS-указатели; содержимое per-edge license не проверено. Внешние датасеты вне текущего объёма.
- Внутренние Edison и alphaXiv connector-ы недоступны; поведение Robin/Owl оценено по исходникам и промптам.
- Ни один из 62 репозиториев не подтверждает в коде полный цикл «рой → литература → гипотеза → проверка по литературе»; значит превосходство — гипотеза архитектуры, а не доказанный факт. Она проверяется метриками Фаз 1-3.
- Платформа не является клинически валидированным инструментом; медицинские выводы — только с участием врача.

## 7. Аудит кодовой базы v0.2.0 и путь к production-уровню (27.11.2026)

Маршрут: архитектурный аудит кодовой базы и спецификации (read-only). Код читался
и проверялся: `pytest` (107 passed, 0.40s), `ruff check`, `ruff format --check`,
`mypy src` — все зелёные, runtime-зависимостей нет.

### 7.1 Какой уровень базы сейчас

Сейчас `lise` — это **эталонно чистое, но минималистичное embedded-ядро хранения
и провенанса (Layer 1 — Evidence Ledger Core)** объёмом ~1 150 строк кода в
[src/lise/](../src/lise/) и 107 тестов в [tests/](../tests/).

Что заложено в основу и сделано отлично:

1. **Жёсткая дисциплина провенанса на уровне инвариантов**
   ([models.py:200–351](../src/lise/models.py#L200-L351),
   [service.py:55–317](../src/lise/service.py#L55-L317)):
   - статья ([models.py:89–113](../src/lise/models.py#L89-L113)) не может войти
     в корпус без реального внешнего идентификатора (`pmid`, `pmcid`, `doi`,
     `openalex_id`);
   - утверждение (`Claim`, [models.py:116–130](../src/lise/models.py#L116-L130))
     требует `paper_id`, `locator`, дословную цитату `quote` и символьные
     смещения `quote_offsets`, причём проверяется `end - start == len(quote)`;
   - токен цитирования (`citation_token`,
     [models.py:169–177](../src/lise/models.py#L169-L177)) вычисляется
     детерминированно (`"c" + sha256(paper_id|start|end|quote)[:12]`) и
     перезаписывает любой ввод от LLM — модель физически не может «придумать»
     ссылку;
   - защита от отозванных статей (retraction guard) работает дважды: при
     прикреплении `Claim` / `Evidence` и повторно при переводе гипотезы в
     `supported` или `refuted`
     ([service.py:86–108](../src/lise/service.py#L86-L108),
     [service.py:273–276](../src/lise/service.py#L273-L276)).
2. **Транзакционность и append-only история**
   ([kernel.py:123–266](../src/lise/kernel.py#L123-L266)):
   - SQLite в режиме `WAL` + `FOREIGN KEYS` + `BEGIN IMMEDIATE` с поддержкой
     вложенных `SAVEPOINT`
     ([kernel.py:198–234](../src/lise/kernel.py#L198-L234));
   - запись сущности, связей, версий гипотезы (`corpus_hypothesis_versions`) и
     аудит-лога (`audit`) происходит атомарно в одной транзакции.
3. **Чистые архитектурные швы (`Protocol`)**
   ([CONTRACT.md:112–175](../CONTRACT.md#L112-L175)):
   - протоколы `LiseStore` ([kernel.py:109–120](../src/lise/kernel.py#L109-L120))
     и `CorpusStore` ([store.py:58–98](../src/lise/store.py#L58-L98)) позволяют
     подменить SQLite/FTS5 на Postgres + Qdrant без переписывания бизнес-логики;
   - жёсткий бюджет `MAX_PAYLOAD_BYTES = 4096`
     ([models.py:51](../src/lise/models.py#L51)) не даёт превратить метаданные БД
     в свалку сырых PDF.

### 7.2 Где текущее ядро ещё НЕ готово к продакшену (скрытые дыры в самом L1)

Если сразу закладывать production-уровень, то даже до постройки агентного роя в
текущем ядре и контракте [CONTRACT.md](../CONTRACT.md) нужно закрыть пять
фундаментальных пробелов.

1. **Провенанс проверяет длину цитаты, но не сам исходный текст (Artifact Binding).**
   В [models.py:268](../src/lise/models.py#L268) проверяется только арифметика
   `end - start == len(quote)`. Если LLM сгаллюцинировала цитату длины 45
   символов и передала `offsets=(100, 145)`, ядро её примет.
   *Как надо в проде:* `Paper` (или отдельный `Artifact` в схеме v2) должен
   хранить `content_sha256` и URI нормализованного текстового артефакта на
   диске/S3, а `attach_claim` / `citecheck` при наличии артефакта обязаны
   проверять `artifact_text[start:end] == quote` и совпадение `sha256`.
2. **Отсутствие дедупликации и уникальных индексов на статьи и утверждения.**
   Сейчас `add_entity` ([store.py:116](../src/lise/store.py#L116)) просто
   генерирует `uuid4().hex`. Если 5 агентов роя найдут одну и ту же статью по DOI
   или PMID и вызовут `attach_paper`, в базе появится 5 разных `paper_id`, и
   граф доказательств распадётся на несвязанные острова.
   *Как надо в проде:* каноническая нормализация идентификаторов
   (`doi.lower()`, `pmid`, `pmcid`, `openalex_id`) и `upsert /
   resolve_paper` на уровне хранилища, плюс дедупликация `Claim` по
   `citation_token`.
3. **Связь `LiseStore` с `sqlite3.Connection` протекает в публичный протокол.**
   В [kernel.py:112–114](../src/lise/kernel.py#L112-L114) протокол `LiseStore`
   возвращает `ContextManager[sqlite3.Connection]`, а функции в
   [service.py:291](../src/lise/service.py#L291) и
   [topics.py:88](../src/lise/topics.py#L88) выполняют сырой SQL напрямую через
   `conn.execute(...)`.
   *Как надо в проде:* если в §2 (L1) планируется опциональный Postgres/Qdrant для
   многопользовательского режима и роя, операции с версиями гипотез, топиками и
   аудитом должны быть методами репозитория/стора, а не сырыми SQLite-запросами
   поверх `locked()`.
4. **Пагинация и производительность на больших корпусах.**
   В [service.py:413–420](../src/lise/service.py#L413-L420) `list_entities` для
   `topic_id` или `session_id` выгружает все записи топика в память Python и
   делает срез `entities[-limit:]`. В
   [topics.py:153](../src/lise/topics.py#L153) `list_topics` делает запрос в
   цикле `for row in rows` (N+1) с динамическим `IN (?, ?, ...)`. На 50 000
   статей и сотнях сессий это станет узким местом.
5. **Отсутствие lineage в моделях v0.2.0.**
   В §1.1 заявлен lineage (агент, запрос, инструмент, версия промпта, модель), но в
   `Paper`, `Claim`, `Hypothesis`
   ([models.py:89–153](../src/lise/models.py#L89-L153)) этих полей пока нет, а в
   `audit` пишется только плоская строка `detail`.

### 7.3 Сравнение со слоями спеки: где мы находимся

| Слой из §2 | Статус | Что реализовано / чего нет |
|---|---|---|
| **L1 Evidence Store (ядро)** | **~75% (v0.2.0)** | Есть SQLite+FTS5, модели, `citation_token`, `citecheck`, топики, BibTeX, CLI. Нет верификации среза по файлу артефакта, дедупа на записи и гибридного векторного поиска (Qdrant). |
| **L0 Ingestion & Freshness** | **~80%** | Есть HTTP-клиент с allow-list, pacing, Retry-After, лимитом ответа, redirect-проверкой и LRU; per-item кэш с digest/TTL; адаптеры OpenAlex, Crossref, PubMed, Europe PMC, arXiv, bioRxiv/medRxiv; JATS-нормализация с картой смещений и артефактом; licence gate; watcher отзывов (3-значный вердикт, evidence, audit); freshness-манифест; CLI. Нет: Unpaywall, PDF/HTML-парсера, отдельного контура коррекций (corrections/concerns собираются в evidence, но статус статьи не меняют). |
| **L2 Claim Graph** | **Частично (v0.8.0)** | Есть базовые рёбра `claim_of` и `supports`/`refutes`/`neutral` в `corpus_links`; канонические узлы entity с CURIE-идентичностью и нормализованными именами (`corpus_entity_names`), детерминированный резолв (`resolve_entity`, `attach_entity`, `link_mention`), рёбра `mentions` с обязательными `justification`/`source`, версионированием и Human-in-the-loop гейтом на конфликтах; детерминированный производитель упоминаний (`extract_mentions`) по нормализованным именам с границами слов, longest-match и монотонной идемпотентностью; батч-контракт экстрактора (`lise extract`, claims+entities+mentions одной транзакцией) как точка входа для L3-агентов; темпоральные границы рёбер (схема v5): `valid_from` — день публикации (`published_at`) статьи, утвердившей ребро, гранулярность — день (`YYYY-MM-DD`), `valid_to` — `NULL` до отзыва/замещения, закрытие — новая версия, а не перезапись; `links_of`/`links_to(..., as_of=...)` режут граф полуоткрытым интервалом `[valid_from, valid_to)` и исключают рёбра без `valid_from`; `lise.resolve.contradiction_matrix(store, hypothesis_id)` (CLI `lise contradictions --hypothesis ID`) даёт детерминированную читаемую матрицу: claim'ы и пары отсортированы, summary всегда содержит все пять вердиктов, а пары классифицируются по объёму (`system`, `intervention`, `outcome`, `study_type`), времени (`valid_from`/`valid_to`: закрытое раннее ребро — `supersession`) и направлению (`direction`); `sample_size` не блокирует вердикт, недостающий фасет даёт `insufficient_scope`, функция только читает корпус. Нет embedding/LLM-резолва, внешних KG, извлечения фасетов (L3) и сохранённого вердикта противоречий. |
| **L3 Swarm Orchestration** | **0%** | Нет durable-очереди с lease/idempotency, нет spend ledger, нет ролей агентов, нет Elo/Glicko-2 турнира с двойным order-swapped судьёй. |
| **L4 Tools & Sandbox** | **0%** | Нет реестра инструментов со строгой схемой и изолированного контейнера для исполнения кода. |
| **L5 Evaluation Arena** | **0%** | Нет оффлайн-бенчмарков (`citation_fidelity`, `novelty_stability`, temporal held-out). |
| **L6 Interface & Ops** | **~15%** | Есть read-only CLI ([cli.py](../src/lise/cli.py)). Нет FastAPI, Web UI, OpenTelemetry, run bundle и watcher'а актуальности. |

### 7.4 Куда двигаться, чтобы стать лучшим софтом и реальным бустом для учёных

Учёным не нужен ещё один «чат с PDF» или генератор красивых, но банальных абзацев.
Учёный тратит 80% времени на три боли: **1) не пропустить важную статью или
опровержение, 2) понять, почему два исследования противоречат друг другу,
3) придумать проверяемую гипотезу, которую ещё никто не опубликовал, и
спланировать минимальный эксперимент/проверку.**

Чтобы `lise` стал №1 в агентном исследовании литературы и синтезе/проверке
гипотез, поверх этой спеки стоит заложить следующие продуктовые и архитектурные
принципы.

#### А. Настоящая верификация текста: JATS XML / Full-Text Artifact Pipeline (Фундамент L0→L1)

Большинство систем работают по абстрактам. Но в абстрактах авторы часто
преувеличивают выводы, а реальные ограничения, размеры выборок ($N$), $p$-value и
негативные контрольные группы спрятаны в секциях *Results* и *Methods* (и
таблицах).

- **Что строить:**
  - приоритетный инжест **Europe PMC / PMC Open Access JATS XML** и
    **arXiv/bioRxiv LaTeX/HTML** (где структура секций, таблиц и смещений
    детерминирована), и только как fallback — PDF через детерминированный парсер;
  - хранилище артефактов (`ArtifactStore`: локальный контент-адресуемый стор по
    `sha256` + S3-совместимый бэкенд в проде), где каждый документ нормализуется в
    канонический UTF-8 текст с картой секций
    (`locator = "sec:results/p:4"`), а `citecheck` проверяет **реальное
    совпадение подстроки** `artifact[start:end] == quote` и семантическое
    следование (`entailment`: действительно ли из `quote` следует
    `claim.text`, чтобы агент не притягивал цитату за уши).

#### Б. От «плоских утверждений» к декомпозиции условий и разрешению противоречий

В науке редко бывает просто «А подтверждает Б». Обычно Статья 1 говорит «Ингибитор
X повышает фагоцитоз (в клетках мыши, in vitro, при 10 мкМ)», а Статья 2 говорит
«Ингибитор X не влияет на фагоцитоз (в ткани человека, in vivo, при 1 мкМ)».
Обычные RAG-системы либо усредняют это в кашу, либо объявляют противоречием.

- **Что заложить в `Claim` и `Method` (схема v2):**
  - структурированный контекст утверждения (в пределах лимита 4 KiB):
    `system / model_organism`, `intervention / condition`,
    `outcome / direction` (`increase | decrease | no_effect`),
    `study_type` (`rct | in_vivo | in_vitro | observational | meta_analysis |
    review`), `sample_size`;
  - **Contradiction & Scope Resolver (специальный агентский контур):** когда у
    гипотезы есть и `supports`, и `refutes` рёбра, система не просто считает сумму
    весов, а автоматически строит **матрицу расхождений по условиям**
    (`Method` + контекст `Claim`). Для учёного именно эта матрица («в мышах
    работает, в человеческих органоидах — нет, потому что отличается экспрессия
    рецептора Y») и есть точка рождения прорывной гипотезы.

#### В. Проверяемость и фальсифицируемость как обязательная часть гипотезы

Гипотеза без критерия фальсификации для учёного бесполезна.

- **Что добавить к циклу работы с `Hypothesis`.** Каждая гипотеза на выходе из
  `Ideator`/`Critic` должна сопровождаться:
  1. **Mechanistic chain** — цепочкой из существующих `Claim`
     ($A \xrightarrow{c_1} B \xrightarrow{c_2} C$), где явно помечено, какое звено
     доказано в литературе, а какое является экстраполяцией (мостом гипотезы);
  2. **Falsification test / Discriminating check** — какие именно данные в
     литературе (или какой минимальный эксперимент) *опровергнут* эту гипотезу;
  3. **Literature Stress-Test (Adversarial Falsifier Agent)** — отдельный агент,
     чья единственная цель и функция награды — найти в литературе статьи,
     *опровергающие* сгенерированную гипотезу или её промежуточное звено, либо
     доказать, что это уже было сделано 15 лет назад под другим термином
     (синонимом гена/метода).

#### Г. Temporal Novelty Auditor — главный дифференциатор (§1.2)

Чтобы он работал на production-уровне:

- **Декомпозиция гипотезы на фасеты** (`purpose`, `mechanism`,
  `substrate/context`, `evaluation`) до поиска prior art, с расширением синонимов
  (MeSH / HGNC / UniProt / OpenAlex concepts), иначе поиск пропустит статью, где тот
  же механизм назван старым термином;
- **слепой судья (`blind prior-art judge`) + Stability Gate** (3 пермутации
  промпта и A/B-swap порядка, §1.2): гипотеза никогда не помечается как `novel`,
  если при переформулировке или смене порядка вердикт инвертируется;
- **временно́й срез (`knowledge_cutoff`) на уровне SQL/поискового индекса:**
  возможность запустить систему с жёстким фильтром
  `published_at <= '2022-01-01'` и автоматически проверить на статьях 2022–2026 гг.,
  какие из сгенерированных гипотез реально подтвердились в науке позже (встроенный
  backtesting для калибровки).

### 7.5 Архитектурная дорожная карта под production-уровень

Если закладывать продакшен сразу, не ломая текущую чистоту кода и
[CONTRACT.md](../CONTRACT.md), двигаться стоит в таком порядке.

#### Шаг 1. Укрепление ядра L1 до Schema v2 (`lise` core) — ВЫПОЛНЕНО 27.11.2026

Статус: закрыто в v0.3.0 (схема v2, 217 тестов, контракт 0.3.0). Ниже — что именно
сделано, чтобы следующий шаг не переделывал это заново.

1. **ArtifactStore + точная верификация срезов:**
   - добавить `artifacts` (контент-адресуемое хранение нормализованных текстов по
     `sha256`);
   - в `citecheck` ([service.py:371](../src/lise/service.py#L371)) и
     `attach_claim` ([service.py:86](../src/lise/service.py#L86)) проверять не
     только `end - start == len(quote)`, но и
     `artifact_text[start:end] == quote`.
2. **Каноническая дедупликация в хранилище:**
   - уникальные индексы / таблица `paper_identifiers (scheme, value, paper_id)`
     для мгновенного резолва по `doi`, `pmid`, `pmcid`, `openalex_id`;
   - идемпотентный `attach_paper` и `attach_claim` (по `citation_token`), чтобы
     параллельные агенты не плодили дубликаты.
3. **Изоляция SQL внутри `Store` и `Run/Lineage` таблица:**
   - убрать прямые вызовы `sqlite3.Connection` из `service.py` и `topics.py` за
     методы протокола `CorpusStore`, чтобы SQLite и Postgres были 100%
     взаимозаменяемы;
   - добавить сущность `run_manifest` (модель, версия промпта,
     `knowledge_cutoff`, seed, spend budget) и привязку `run_id` к аудиту и
     версиям гипотез.

#### Шаг 2. L0 Ingestion & Retraction Engine (детерминированный ввод без LLM) — ВЫПОЛНЕНО 27.11.2026

Статус: закрыто в v0.4.0 (тесты проходят 437). Реализовано: HTTP-клиент с
allow-list и проверкой redirect, per-host pacing, Retry-After (секунды и
HTTP-date), лимит 8 MiB с чтением под лимитом, LRU 256/900 c; постоянный
per-item кэш `(source, item_key)` с digest, TTL и негативными ответами;
адаптеры OpenAlex (батч по схеме), Crossref (`updated-by`), PubMed (`efetch`,
направление `RetractionIn`), Europe PMC (`commentCorrectionList`, JATS OA),
arXiv (Atom, версии снимаются), bioRxiv/medRxiv (версии, licence); JATS →
канонический текст с locator-картой и артефактом смещений; license-aware гейт;
трёхзначный watcher отзывов (clean невозможен при сбое источника) с evidence
и audit; freshness-манифест; CLI `ingest`/`refresh`/`cache`/`sources`.
Осталось на следующий шаг: Unpaywall, PDF/HTML-парсер с картой смещений,
отдельный контур коррекций (сейчас corrections/concerns фиксируются в evidence,
но не меняют статус статьи), Temporal Novelty Auditor (шаг 3).

1. **Единый HTTP-клиент с политиками** (§2, L0): per-host rate limiter,
   Retry-After, контент-хэширование ответов, строгий allow-list доменов (защита от
   SSRF), license-aware фильтр (отключение или явный флаг для CC BY-NC источников
   вроде Semantic Scholar, §4).
2. **Адаптеры первого приоритета:**
   - `OpenAlex` + `Crossref` (метаданные, граф цитирования, статус отзыва /
     Retraction Watch в Crossref);
   - `PubMed` + `Europe PMC` (биомедицина + полные тексты JATS XML);
   - `arXiv` / `bioRxiv` / `medRxiv` (препринты).
3. **Retraction & Correction Watcher:** автоматическая проверка статуса отзыва и
   наличия `Erratum`/`Expression of Concern` через Crossref/PubMed при инжесте и
   перед закрытием гипотезы.

#### Шаг 3. L5 Evaluation Harness + Temporal Novelty Auditor (до большого роя)

В §5 очень точно замечено, что **Novelty Auditor (Фаза 3) и eval-контракт должны
идти раньше сложного роя (Фаза 2)**:

1. собрать **Golden Benchmark Dataset** (например, 100–200 статей с `cutoff` в
   прошлом + известные подтверждённые/опровергнутые открытия после `cutoff` +
   синтетически пермутированные negative controls);
2. реализовать автоматические метрики:
   - `citation_fidelity` — доля цитат с точным совпадением среза в артефакте,
     валидным `citation_token`, не отозванным источником и подтверждённым
     entailment;
   - `novelty_stability` — инвариантность вердикта новизны к 3 переформулировкам
     и перестановке порядка;
   - `temporal_precision@k` — способность отличить реально новое утверждение на
     момент $T$ от уже опубликованного до $T$;
3. реализовать сам **Temporal Novelty Auditor** (RRF-агрегация по нескольким
   источникам + граф цитирования + слепой фасетный судья + stability gate).

#### Шаг 4. L3 Durable Swarm & Adversarial Hypothesis Loop

Вместо громоздких фреймворков, которые трудно отлаживать в проде, строить
оркестрацию на **явном конечном автомате с персистентной очередью задач**
(SQLite/Postgres таблица `tasks` с `lease_until`, `idempotency_key`, `attempt`,
`spend_usd`):

1. **Поисково-экстракционный контур:** `Scout` (формулирует фасетные и
   синонимичные запросы) → `Retriever` (L0 адаптеры + citation chasing вперёд/назад
   по графу ссылок) → `Screener` → `EvidenceCurator` (извлекает `Claim` и
   `Method` строго с `quote_offsets`, прогоняя через `citecheck`).
2. **Синтез и состязательная проверка:**
   - `Ideator` строит гипотезу как граф из существующих `Claim` + недостающее
     звено;
   - `Adversarial Falsifier` целенаправленно ищет контрпримеры, негативные
     результаты и методические ограничения (`Method`), создавая `refutes`-рёбра;
   - `NoveltyAuditor` проверяет темпоральный приоритет;
   - `Tournament Judge` (Glicko-2 / Elo с двойным A/B-swapped судьёй и
     near-duplicate гейтом) ранжирует выжившие гипотезы;
   - `Human Gate` (`status="blocked"` с `blocked_reason`, уже поддерживается в
     [service.py:263–269](../src/lise/service.py#L263-L269)) останавливает пайплайн
     там, где нет полного текста или есть неразрешимое противоречие, требующее
     решения учёного.

#### Шаг 5. L6 Продуктовый интерфейс для учёного (FastAPI + Web UI + CLI/MCP)

Чтобы учёные пользовались этим каждый день:

- **MCP-сервер и Python SDK поверх `lise`:** чтобы любой исследовательский агент
  (в DSH, Claude Code, Cursor, Jupyter) мог подключать корпус `lise` как
  типизированную память с гарантиями `citecheck`;
- **Web UI «Evidence Matrix & Hypothesis Diff»:** не чат-лента, а интерактивная
  таблица/граф доказательств — слева гипотеза и её версии (`v1 → v2 → v3`), по
  центру колонки `Supports` vs `Refutes`, сгруппированные по методам/моделям
  (`in vitro` / `in vivo` / `clinical`), справа клик по `citation_token`
  мгновенно открывает исходный текст статьи с подсвеченным спаном `[start:end]`;
- **Reproducible Run Bundle:** экспорт всего исследования одним архивом
  (SQLite-снапшот + манифест версий + BibTeX + Markdown/LaTeX отчёт, где каждый
  токен гарантированно проходит `lise check`).

### 7.6 Резюме аудита

- **База сейчас:** образцовое по культуре кода ядро хранения метаданных и правил
  провенанса (`v0.2.0`, 107 тестов, 0 зависимостей, строгий контракт в
  [CONTRACT.md](../CONTRACT.md)).
- **Главная сила спеки:** отказ от «доверия тексту LLM» в пользу детерминированных
  `citation_token`, `quote_offsets`, перепроверки отзывов статей и
  **Temporal Novelty Auditor** со слепым судьёй и stability gate.
- **Первый production-инкремент (L1, схема v2) закрыт в v0.3.0:**
  артефакты и проверка цитаты по тексту, каноническая идентичность и дедуп,
  SQL только в сторе, пагинация, lineage и run-манифесты. Дальше:
  1. L0 инжест-слой (OpenAlex + Europe PMC JATS XML + Crossref retractions) с
     rate-limiting, кэшированием и нормализацией полного текста под offsets;
  2. eval-стенд + Temporal Novelty Auditor + Adversarial Falsifier — контур,
     который не просто ищет подтверждения, а пытается *опровергнуть* гипотезу по
     литературе и условиям `Method`.


### 7.7 Решения, которые дешевле принять до L0-инжеста (ревью 27.11.2026)

Не блокеры L1 и не повод переделывать ядро; зафиксированы как план, чтобы
следующий слой не строили на неверной предпосылке.

1. **Карта raw → normalized offsets — первый артефакт L0-инжеста.** ВЫПОЛНЕНО
   в v0.4.0: `OffsetMap` (schema `lise.fulltext/1`, normalizer `lise.jats/1`)
   хранит блоки с locator и смещениями, runs «сырые байты → символы» с флагом
   exact и digest обеих сторон; карта кладётся отдельным артефактом, её digest
   пишется в `Paper.artifact_map_sha256`; `raw_span` отказывается угадывать
   внутри multibyte-символа.
2. **Фасеты claim до массового извлечения — схема готова.** §7.4.Б требует system /
   intervention / outcome-direction / study_type / sample_size; если их не
   писать в claim с первого инжеста, ретрофит означает повторную оплату
   извлечения по всему корпусу. Схема готова: Claim.facets с закрытыми ключами
   и словарями direction/study_type; L0-инжест их пока не заполняет: это
   задача LLM-экстрактора следующего шага (L0 остаётся детерминированным).
3. **Схема v3 одним пакетом: append-only рёбра, темпоральный срез, удаление.**
   `corpus_links` апсертится по PK (src_id, dst_id, rel) и не хранит `run_id`,
   поэтому два судьи на одном ребре затирают друг друга, а состояние графа на
   момент рана не восстановить; нужны версионируемые рёбра и запрет перезаписи.
   Туда же: колонка `published_at` и фильтр `published_before` в
   `search/page/count` — Temporal Novelty Auditor и backtesting требуют
   отсечки на уровне SQL, а не после LIMIT в Python; `ON DELETE CASCADE` для
   `paper_identifiers`, когда появится API удаления; частичный индекс
   `ON corpus_entities(topic_id) WHERE topic_id IS NOT NULL` и `ANALYZE` —
   без них `list_topics` сканирует корпус (§7.8).
4. **Conformance-пак контракта.** Правила провенанса закодированы в тестах,
   привязанных к SQLite; для Qdrant/Postgres нужен параметризуемый набор
   `lise.conformance(store_factory)`, иначе каждый бэкенд доказывает те же
   правила заново.
5. **Доменный `DuplicateKeyError` вместо `sqlite3.IntegrityError`** в
   сервисном слое: иначе обещанная подмена бэкенда неполна.
6. **L2-инкремент: канонические узлы и обоснованные рёбра.** ВЫПОЛНЕНО в
   v0.5.0 (схема v4): `EntityNode`, CURIE-идентичность
   `entity:{type}:{curie}`, индекс нормализованных имён `corpus_entity_names`,
   детерминированный `resolve_entity`, `attach_entity` и `link_mention`
   (`mentions`) с обязательными `justification`/`source` на каждом новом
   ребре (триггер БД) и версией при их изменении; конфликт имён или CURIE —
   `EntityConflictError` с кандидатами, решение принимает человек через
   `update_payload`. Темпоральные границы `valid_from`/`valid_to` в v4 были
   **намеренно отложены**: не была выбрана гранулярность (дата публикации,
   срок действия утверждения или время инжеста), поэтому v4 не добавил
   колонок; в v5 выбор сделан — день публикации (п. 7). Embedding-кандидаты
   и внешние KG ждут экстрактора, которому они нужны.
7. **L2-производитель графа.** ВЫПОЛНЕНО в v0.6.0 (схема v4, без миграции):
   `lise.extract` даёт детерминированный `extract_mentions(store, scope)` —
   longest-match по нормализованным label/алиасам из `corpus_entity_names`,
   границы слов, минимальная длина 3, отказ от угадывания при имени,
   принадлежащем двум типам, пропуск отозванных статей и монотонную
   идемпотентность (существующее ребро не версионируется). Батч-контракт
   `lise extract --input` принимает JSON `{claims, entities, mentions}`,
   валидирует `canonical_payload`/`link_mention` и применяет пакет одной
   транзакцией; `lise mentions` запускает детерминированный проход по области.
   ВЫПОЛНЕНО в v0.7.0 (схема v5) и темпоральные границы: `valid_from` =
   `published_at` статьи в гранулярности день (`YYYY-MM-DD`), `valid_to` =
   NULL до отзыва/замещения; `expire_edges_of` закрывает рёбра новой версией,
   `links_of`/`links_to(..., as_of=...)` дают полуоткрытый срез
   `[valid_from, valid_to)` и исключают рёбра без `valid_from`.
8. **Contradiction & Scope Resolver.** ВЫПОЛНЕНО в v0.8.0 (схема v5, без
   миграции): `contradiction_matrix(store, hypothesis_id)` и CLI
   `lise contradictions --hypothesis ID` выдают отсортированную читаемую матрицу
   с пятью вердиктами — `agree`, `supersession`, `scope_difference`,
   `insufficient_scope`, `contradiction`; правила применяются по порядку:
   одинаковое relation или нейтральное ребро, затем временные границы, затем
   различия сравнимых фасетов, затем недостающие фасеты, затем противоположные
   доказательства. `sample_size` сообщается, но не блокирует вердикт; функция
   только читает корпус и не пишет вердикт. Экстрактор фасетов (L3) зафиксирован
   в п. 9 как v0.9a; затем L5 eval: без заполненного графа им нечего измерять.
9. **Facet Extractor: трёхфазный шов (v0.9a).** ВЫПОЛНЕНО в v0.9.0 (схема v5,
   без миграции): `lise.extractor` строит детерминированный промпт по
   проверенному тексту статьи (`build_extraction_prompt`), модель возвращает
   только дословную цитату и никогда не считает смещения; `resolve_quote_offsets`
   и `compile_extract_batch` разрешают их в lise и прогоняют через
   `canonical_payload`, собирая `ExtractBatch` для существующего
   `apply_extract_batch`. `PROMPT_VERSION`/`SCHEMA_SHA256` (12 hex) версионируют
   фиксированный материал промпта и закрытые словари фасетов; длинный текст
   режется до `MAX_PROMPT_CHARS = 40_000` по префиксу с флагом `truncated`.
   `ExtractorClient` — протокол: в этом инкременте нет ни реализации, ни сети;
   `mentions` остаются пустыми, а URL, ключи, заголовки и форматы провайдера не
   проходят в `models`/`store`/`service`/`resolve`. Транспорт и CLI —
   п. 10; затем L5 eval.
10. **Facet Extractor: transport и CLI (v0.10.0).** ВЫПОЛНЕНО в v0.10.0 (схема
   v5, без миграции): `lise.llm` — единственный сетевой путь, POST к
   OpenAI-совместимому endpoint через подставляемый `HttpTransport` (по
   умолчанию urllib), отказ от редиректов, ретраи только на 429/5xx с
   `Retry-After`, SQLite-кэш по model + prompt_version + schema_sha256 +
   sha256(text) + seed + temperature + base_url; `offline=True` отдаёт
   попадание и отказывает промах без сети. CLI `lise extract-claims --paper ID
   --session SID` строит промпт по проверенному артефакту, регистрирует
   `add_run` с числами токенов **до** `apply_extract_batch` и печатает
   JSON-отчёт. Ключ API не попадает в ошибки, repr или строки кэша. Стоимость
   намеренно не считается: только токены, без цен и поля `cost_usd`.
11. **Golden set и скорер фасетов (v0.11.0).** ВЫПОЛНЕНО: `lise.score` сопоставляет
    произведённый `ExtractBatch` с золотым набором версии 1 по дословной цитате
    (каждый произведённый claim расходуется один раз), считает счётчики claim'ов
    и по каждому из шести фасетов `correct`/`wrong`/`missed`/`extra`, а также
    zero-safe precision/recall/F1; измеряются только фасеты, заявленные хотя бы
    одной стороной. `bench/golden/facets.json` — живой пример формата на
    синтетических статьях, не бенчмарк реальной модели. CLI `lise score-facets
    --golden PATH --case NAME --batch PATH` печатает отчёт как JSON, без сети и БД.

### 7.8 Производительность и подготовка L0 (проверено 27.11.2026)

Замеры на синтетическом корпусе 50 000 статей (SQLite WAL, Python 3.13),
каждая цифра — серия замеров, а не оценка.

| Операция | Замер |
|---|---|
| `attach_paper`, одна транзакция на сущность | 513 µs |
| `attach_paper`, пачками по 100 | 333 µs (**1.5×**) |
| повторный `attach_paper` (кэш-хит) | 131 µs |
| `canonical_payload` | 14 µs |
| `add_entity` / `add_audit` в одной транзакции | 80 / 5 µs |
| `list_entities` page(50), offset 0 / 45 000 | 0.6 / 1.7 ms |
| FTS5: селективный запрос / совпадает со всеми | 0.3 ms / 78 ms |
| `citecheck`, 500 рёбер с пересчётом sha256 | 13 ms |
| `list_topics`, 200 топиков, до / после переписывания | 113 → **48 ms** |

**Сделано в v0.3.0.** `list_topics` считает членство через `UNION ALL` с
непересекающимися ветками (ветка сессий пропускает сущность, уже помеченную
тем же топиком) и обычный `COUNT` вместо `COUNT(DISTINCT)`: SQLite
перестаёт материализовать весь набор членства ради дедупликации. Результат
идентичен, скорость в 2.2× выше, инвариант закреплён тестом на четырёх
способах привязки (только тег, только сессия, оба к одному топику, тег в
одном топике при сессии в другом).

**В пакет схемы v3.** Частичный индекс
`ON corpus_entities(topic_id) WHERE topic_id IS NOT NULL` плюс `ANALYZE`.
Проверено: без частичного индекса SQLite делает `SCAN corpus_entities` на
`topic_id IS NOT NULL` и на 300, и на 50k строках — обычный B-Tree индекс
здесь не помогает. Вместе с `UNION ALL` индекс даёт ещё 72 → 42 ms на
синтетическом корпусе, то есть 2.6× от исходного запроса; `ANALYZE` меняет
план и старого варианта (110 → 53 ms), так что статистику тоже обновлять.
Ниже 48 ms спускаться уже некуда: это нижняя граница семантики «посчитать все
топики по всему корпусу».

**Инжест.** Внешняя `write_transaction` вокруг пачки даёт 1.5× и не требует
изменений в ядре: `write_transaction` реентерабельна через `SAVEPOINT`.
Сбой одного элемента пачки изолируется — проверено: 6 статей вставлено,
1 отклонена, аудита для неё нет, внешняя транзакция жива и коммитит остальное;
гонка `DuplicateKeyError` внутри пачки переиспользует запись победителя.
Валидацию внутри `add_entity` оставлять: это барьер для любого кода,
зовущего стор напрямую. Убирать можно только предпроверку в
`attach_paper` — 14 µs из 513 (2.7%), и только под bulk-импорт.

**Выборка из источников.** Внутри одного хоста воркеры не помогают: pacing
(NCBI 0.4 s) — лимит источника. Масштабированная модель (200 запросов, pacing
5 ms, latency 3 ms, 4 хоста): последовательно 687 ms, 8 воркеров с общим
per-host pacing 428 ms (1.6×, только за счёт разных хостов), батч-API по
50 id 16 ms (**43×**). Экстраполяция: 1000 статей из PubMed последовательно —
не меньше 400 s; пачками по 200 id через `efetch` — 2–3 s.

**Кэш L0 — два уровня, не путать.** `ArtifactStore` в L1 хранит уже
нормализованные тексты по `sha256` и живёт вечно; HTTP-кэш сырых ответов
(JSON OpenAlex/Crossref, XML `efetch`) — отдельная база
`(source, item_key) -> status, body, sha256, fetched_at, expires_at`:
на 50k записей это около 98 MB, боевой корпус этим раздувать нельзя.
Ключ — по элементу, не по пачке: пачка из 200 id меняется от одного нового id,
и кэш по пачке промахивается целиком. Симуляция 10 раундов по 1000 статей с
10% новых: ключ по пачке — 50 запросов и 10 000 скачанных записей, ключ по
элементу — 25 запросов и 4 323 записи. Поток: вычесть известное из локального
кэша, запросить недостающее одной пачкой, разложить ответ по каноническим id.

**Реализовано в v0.4.0.** Кэш — отдельная SQLite-база `(source, item_key)` с
`synchronous=NORMAL` (это кэш, а не корпус: потеря записи означает повторный
запрос, не потерю знания), хранит нормализованную запись источника вместе с
`raw_sha256` исходного ответа; сырой JATS кэшируется отдельно под
`(source:fulltext, pmcid)`. TTL: метаданные 7 дней, негативный ответ 1 день,
полный текст 30 дней. Digest проверяется на чтении, повреждённая запись
считается промахом. Батч-запросы адаптеров: OpenAlex 50, PubMed 200,
Europe PMC 25, arXiv 50; Crossref и bioRxiv — по одному DOI, потому что
батч-эндпоинта у них нет.

**Чего не делать.** Не настраивать FTS (0.3 ms на селективном запросе; 78 ms —
только когда запрос совпадает со всем корпусом). Не вводить keyset-пагинацию
раньше ~1 млн строк (offset 45 000 стоит 1.7 ms). Не включать
`synchronous=NORMAL` для сетевого инжеста — только флагом `--bulk` для
локального дампа, с оговоркой о durability. Не переписывать ядро на Rust:
0.1% wall-clock инжеста; Rust уместен в парсере полного текста, offline-CLI
одним бинарником и локальных эмбеддингах — по триггеру «профайлер показал
>20% wall-clock», а не заранее.

STATUS: product-design; ядро v0.11.0 реализовано (схема v5: артефакты и проверка цитат по тексту, каноническая идентичность и дедуп, SQL в сторе, пагинация, lineage и run-манифесты, детерминированный производитель графа, батч-контракт экстрактора, темпоральные границы рёбер, классификация противоречий по объёму/времени/направлению и трёхфазный шов фасетного экстрактора v0.9a без сети; 683 тестов, 0 зависимостей); L1-инкремент §7.5 закрыт; L2-инкремент §7.3 частично (сохранённый вердикт ждёт); решения до L0-инжеста — §7.7, замеры и план L0 — §7.8; следующий шаг — L5 eval (арена, citation_fidelity, калибровка на temporal held-out); сервисный слой — по §5.