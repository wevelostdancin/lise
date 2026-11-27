# LISE — спецификация независимого open-source сервиса

Дата: 27.11.2026. Статус: продуктовый дизайн; ядро v0.2.0 реализовано, тесты ядра проходят; сервисный слой ещё не реализован. Lise — независимый продукт, не часть Loom и не его подпроект. Исторический контекст выноса explore из Loom описан во внешнем LOOM_EXPLORE_ADDENDUM.md (в репозиторий не включён).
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

Спека описывает целевой сервис; в репозитории сейчас реализовано ядро `lise` v0.2.0:

- есть: SQLite-ядро (WAL, одна транзакция на прикрепление, append-only аудит
  и версии гипотез), 4 типизированные сущности (paper, claim, method,
  hypothesis) с лимитом payload 4 KiB, quote offsets (start,end) с проверкой
  end-start == len(quote), детерминированный citation_token, retraction-поля
  и запрет claim к отозванной статье, evidence-рёбра supports/refutes/neutral
  с confidence и reviewer, citecheck, FTS5-поиск, топики, CLI; ноль
  runtime-зависимостей; схема v1 с явным отказом от несовместимых БД;
  тесты ядра проходят;
- нет: инжеста и дедупа статей, проверки отзыва через API, Temporal Novelty
  Auditor, claim graph с рейтингами, durable очереди, песочниц, eval-арен,
  FastAPI, web UI, OpenTelemetry, версионного KG. Human-gated promotion удалён.

Публичные сигнатуры реализованного ядра зафиксированы в `CONTRACT.md`.
Слои ниже — дизайн, а не факт реализации; порядок добавления смотри в §5.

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

STATUS: product-design; ядро v0.2.0 реализовано (SQLite, offsets, citation token, evidence-рёбра, citecheck, 0 зависимостей); сервисный слой — по §5.