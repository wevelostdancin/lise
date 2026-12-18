# PLATFORM_ROADMAP — мастер-план заходов к платформе вокруг ядра lise

> **Для автономных агентов-исполнителей:** перед любым изменением кода прочитайте §0–§3 целиком и раздел своего текущего захода в §5. В работе одновременно находится **ровно один заход**. Задачи отмечены чекбоксами (`- [ ]`) для отслеживания прогресса.

Живой документ. Обновляется **тем же коммитом**, что и заход, который он описывает: статус в §1, числа в §7 и факты в §3 не должны расходиться с `main`. Пока этот файл не обновлён — заход считается незакрытым, даже если код написан и тесты зелёные.

**Источники истины в порядке приоритета:**

1. [CONTRACT.md](../../CONTRACT.md) — публичный контракт ядра `lise`. Меняется только осознанным решением в том же коммите, что и поведение.
2. [PLAN.md](PLAN.md) — действующие инварианты ядра.
3. [Архитектурная спецификация платформы](../specs/2026-12-05-platform-architecture-design.md) — подробное устройство всех подсистем и обоснование решений. Настоящий файл задаёт **порядок работ, точные межмодульные контракты и исполняемые ворота**, а не пересказывает спеку.
4. [AGENTS.md](../../AGENTS.md) — правила окружения и проверок репозитория.

---

## 0. Протокол исполнителя (читается до любого действия)

### 0.1. Старт захода

1. Прочитать §1 (текущий статусборд), §2 (железные правила), §3 (двухконтурные ворота), затем раздел своего захода в §5.
2. Прочитать [PLAN.md](PLAN.md) §0 (инварианты) и [CONTRACT.md](../../CONTRACT.md) (сигнатуры, которые нельзя ломать молча).
3. **Проверить реальное состояние дерева командами, а не верить тексту на слово:**

       grep -n 'SCHEMA_VERSION =' src/lise/kernel.py
       UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests -q --collect-only | tail -2
       git status -sb
       git log --oneline -5

   Если фактические числа или версия схемы разошлись с описанием — сначала выполнить §0.5, и только потом начинать правки.
4. Записать в §7 строку «старт»: дата, номер захода, стартовый `commit`, фактическое число собранных тестов.

### 0.2. Один заход — одна изолированная поставка

- Запрещено перескакивать через незакрытый заход (за исключением явной параллельности Захода 5 после Захода 2, оговорённой в §5).
- Внутри захода делается **строго объём этого захода** (блок «Объём и файлы»). Любая попутная идея «заодно причешем соседний модуль» записывается одной строкой в §6 «Развилки», но **не входит в дифф**.
- Если в репозитории параллельно работают другие агенты — правки ведутся только в отдельном `git worktree`.

### 0.3. Закрытие захода

1. Прогнать базовые ворота Контура А (§3.1), Контур Б (§3.2, если менялись промпты/модели) и специфические ворота текущего захода. Все команды обязаны завершиться с `exit 0`.
2. Если заход производит замер — оформить отчёт в `docs/reports/` строго по шаблону 7 разделов (§4.1) и перегенерировать `bench/SCORECARD.md` скриптом (начиная с Захода 0).
3. Обновить §1 (статус `done`, дата, `commit`, ключевая метрика) и §7 (полные команды и распределения).
4. Ответить на 6 контрольных вопросов самопроверки из §8.
5. Зафиксировать результат conventional-коммитом на английском языке (`feat(scope): ...`, `chore(bench): ...`), включая код, тесты, документацию контракта и обновление этого файла.

### 0.4. Абсолютные запреты (Anti-Drift стоп-лист)

- **Запрещено ослаблять правила отказа ради позеленения теста:** заменять `ValidationError` на предупреждение, подставлять фиктивные `offsets = [0, len(quote)]` в продуктовые или приёмочные пути, добавлять `xfail/skip` без внешней причины в §6.
- **Запрещено тащить runtime-зависимости в `src/lise/`** (и сторонние импорты в корневой `tests/`, проверяющий ядро).
- **Запрещено менять `SCHEMA_VERSION` без идемпотентной миграции**, бэкфилла существующих строк в той же транзакции и теста отказа `SchemaError` на версии из будущего.
- **Запрещено выдавать `evidence_tier="abstract"` за `"full_text"`** в API, отчётах или UI.
- **Запрещено копировать числа с малых выборок без указания `n` и разброса**, а также публиковать «лучший из N прогонов» вместо `median [min..max]`.
- **Запрещено начинать UI/оркестрацию раньше готовности субстрата:** Заход 6 блокирован до полного закрытия Заходов 0–4.

### 0.5. Если факты разошлись с планом

Не подгонять тесты под устаревшее ожидание. Зафиксировать расхождение в §6, выбрать минимальную совместимую поправку и в том же коммите синхронизировать [спеку](../specs/2026-12-05-platform-architecture-design.md) и этот файл.

---

## 1. Статусборд

| заход | тема | статус | дата | commit | ключевой результат |
|---|---|---|---|---|---|
| — | Спецификация платформы + мастер-план | done | 2026-12-05 | — | `docs/specs/` + `PLATFORM_ROADMAP.md` |
| **0** | Эпистемическая гигиена: архивация 52 отчётов, `bench/corpora/` без `/tmp` и `uuid4`, автогенерация `SCORECARD.md` | done | 2026-12-05 | a04d785 + правки по ревью | корпуса golden_8 / conflict_v1 / human_sr_v1 пересобираются офлайн; SCORECARD генерируется из 18 квитанций; 1326 passed |
| **1** | Ядро `lise` (v8): `DomainPack`, `StudyContext`, `claim_index`, `paper_coverage`, `paper_blocks_fts`, Шварц–Хёрст, `claimcheck` split | done | 2026-12-06 | этот коммит | 1358 passed; кластер 11.0 мс [10.2..11.4] на 50k; recall conflict_v1 9/32 без деградации |
| **2** | Обмен знаниями `lise.packs` (`stdlib`) + `uv workspace` + AST-тест границ + оффлайн-онтология `packages/lise-ontology` | done | 2026-12-06 | b3ab51a | pack round-trip с проверкой цитат и merkle; локальный ontology grounder; AST-границы в CI; пакеты workspace |
| **3** | Озеро литературы `packages/lise-lake`: гибридный поиск, граф цитирований `< 200 мс`, нормализаторы таблиц и LaTeX | done | 2026-12-06 | cd481f7 | 100k lake benchmark `< 200 мс`; таблицы/LaTeX через валидный `OffsetMap`; co-citation предок находится |
| **4** | Стигмергический рой `packages/lise-swarm`: двухслойная память, 3-секундный триаж абстрактов, Zoom-In, PRISMA-лог, внешний слепой тест | done | 2026-12-06 | 01428f7 | 1495 passed; 0 повторных вызовов экстрактора; PRISMA+VerdictProof+replay; human_sr_v1 recall 7/7 по текстам; два ревью закрыты |
| **5** | Шина научных БД `packages/lise-bio` (`UniProt`, `PDB/AlphaFold`, `Orthologs`, `ChEMBL`) и `PreWetLabAuditor` | done | 2026-12-06 | 712596c | 122 passed, 0 сетевых вызовов; mouse→human сценарий: high off-target MDM4 + medium domain divergence; licence/digest гейты; Hy4+Mimo PASS |
| **6** | Веб-платформа исследователя `packages/lise-web`: FastAPI SSE + Split-View UI + `Provenance Drawer` | done | 2026-12-06 | 000df22 | 76 backend-тестов; workspace 1697 passed; реальный и mock Playwright E2E зелёные; живой стенд 8 статей/5 пар/6 DbFact/2 флага; два ревью PASS; UI/UX принят vision-ревью |
| **7** | Согласованность швов, промпт `v2` (`DomainPack + StudyContext + dosage`) и закрытие хвостов Контура А | done | 2026-12-06 | этот коммит | 1720 passed; `bench/audit` 31 passed офлайн без `/tmp`; v2 связал **39 [20..55]** claim'ов с рукавами, `failed 0 [0..0]` в 5 живых прогонах; дефолтный `PROMPT_VERSION 8b69546a1417` не тронут |
| **8** | Мост материализации `LakeStore → CorpusStore`, эмбеддер запроса и боевой CLI `lise-swarm run` | done | 2026-12-06 | этот коммит | 1744 passed; 0 статей + озеро 50 работ → 48 бумаг, 44 abstract + 4 deep read, второй прогон 0 вызовов и 0 дублей; CLI с живым клиентом доходит до манифеста и replay |
| **9** | Кэширующий `CachedHttpBioTransport`, динамические `CURIE` рана и боевой сервер `lise-web serve` | done | 2026-12-06 | этот коммит | 1756 passed; транспорт: конверт + диск-кэш (0 запросов на второй вызов), запрет чужого CURIE и неподдержанных источников; `lise-web serve` над corpus.db+lake.db+ontology.db отдаёт матрицу, контексты и `BioSnapshot` с фактами по CURIE рана |
| **10** | Прогрессивный рендер `Wave 1`, полировка научного UI и итеративный `Zoom-In` (`POST /api/runs/{id}/zoom`) | done | 2026-12-06 | этот коммит | `POST /zoom` (202 + SSE + пересчёт матрицы) с добором табличного факта за ≤14 с; Wave 1 показывается до конца глубокого чтения; PRISMA-фильтр, 4 бейджа уровней, ссылки DOI/PMC/UniProt и копирование цитаты; real E2E 1 passed (2 mock-only skipped), mock 3 passed, contrast 38+ пар ≥4.5:1 |
| **11** | Локальный first продукт: честное извлечение, память, отмена/экспорт, Docker+packs, экран ответа | in_progress | 2026-12-06 | 11.A: 485a3d6 + правки ревью; 11.B: этот коммит | 11.A закрыт: нормализация фасетов (445→599 matched-pair; живые 125 [112..129], failed 0), раздельные счётчики, replay-гейт, сущности/`mentions` на свежей БД, BioDB-гейт без seed; **1799 passed**, audit 31; ревью mimo (8/10) и дельта-ревью (8/10) закрыты. **11.B закрыт:** гидратация истории из `corpus_runs` + ленивый replay (`manifest_sha256` сверяется, mismatch = failed), `DELETE /api/runs/{id}` (≤2 с, статус `cancelled`, токены сохранены), run-scoped BibTeX/pack без темы, `zoom_status` и баннер ошибки, таксономия кодов + deep-health, живой счётчик токенов по usage-кадрам (финальные = `spend` манифеста; цены/ETA нет); 11.C–11.E впереди; план — [2026-12-06-pass-11-local-first-product.md](2026-12-06-pass-11-local-first-product.md) |
| **12** | Честный гейт и журнал отбора: контракт-чек, покрытие/bandit по пакетам, append-only `run_selection_log` в схеме v10 | done | 2026-12-06 | f369ef2, c39b0c8, 16004c3 | подмена версии и устаревшая схема валят чекер; покрытие 91.56% по 23 507 инструкциям; legacy v9 пересобрана (версии, FK, восстановленные прогоны), UPDATE/DELETE отклоняются, `prisma_view` показывает последнюю версию; план — [2026-12-06-pass-12-layers-and-trust.md](2026-12-06-pass-12-layers-and-trust.md) |
| **17** | Агентный исследовательский слой `packages/lise-agents`: MCP-сервер/клиент, tool-calling агент, nonce-рамка данных, транскрипт и audit replay, синтез как версия ответа | done | 2026-12-18 | 1f0e8bf..e433eaf + docs | 152 теста пакета; полный гейт 2471 passed, coverage 91.70%, e2e mock 25 + real 1; offline e2e in-process и через MCP; audit replay ловит подмену, якорь в append-only журнале; план — [2026-12-18-pass-17-agentic-layer.md](2026-12-18-pass-17-agentic-layer.md); спека — [2026-12-18-agentic-research-layer.md](../specs/2026-12-18-agentic-research-layer.md) |

Допустимые статусы: `pending` → `in_progress` → `done` | `blocked` (только при объективном внешнем блокере с записью в §6; «сложно» или «долго» блокером не является).

---

## 2. Железные архитектурные правила

1. **Ядро `src/lise/` навсегда `stdlib-only`.** Ноль внешних runtime-зависимостей, ноль импортов из `packages/*`. Начиная с Захода 2 контролируется автоматически тестом `tests/test_architecture_boundaries.py`.
2. **Строгая иерархия пакетов.** `packages/{lise-ontology,lise-bio}` импортируют только `lise`; `packages/lise-lake` импортирует `lise` и `lise-ontology`; `packages/lise-swarm` импортирует `lise`, `lise-ontology` и `lise-lake`; `packages/lise-web` — корень композиции на вершине DAG (импортирует `lise`, `lise-swarm`, `lise-bio`, а начиная с Захода 9 при подключении `lise-web serve` — также `lise-ontology` и `lise-lake` с синхронным расширением таблицы в `test_architecture_boundaries.py`). Обратные импорты запрещены.
3. **Неослабляемый провенанс.** `Claim` и `StudyContext` обязаны иметь проверенный идентификатор статьи, `locator`, дословную `quote` и точные символьные `quote_offsets`, совпадающие с `artifact_text[start:end]` не-отозванной статьи. `DbFact` обязан нести `source_release`, `record_uri` и `record_sha256`.
4. **Детерминированная канонизация вместо догадок модели.** Расширение аббревиатур, привязка к `CURIE` и расчёт матрицы расхождений выполняются детерминированным кодом; любая омонимия без однозначного разрешения остаётся `ambiguous`, а не сливается молча.
5. **Воспроизводимость без `/tmp` и случайных `uuid4`.** Начиная с закрытия Захода 0 ни один приёмочный скрипт или тест не имеет права падать из-за отсутствия подготовленного руками файла в `/tmp` или искать записи по префиксам случайных `uuid4`.
6. **Человеческий золотой стандарт вместо «LLM судит LLM».** Внешняя валидация извлечения и поиска противоречий опирается на опубликованные людьми систематические обзоры (таблицы характеристик исследований и мета-анализов CC-BY), а не на согласие между языковыми моделями.

---

## 3. Двухконтурные ворота проверки

### 3.1. Контур А — Детерминированный Offline Replay Gate (обязателен в КАЖДОМ заходе, без сети и без ключей)

В песочнице `uv` требует доступный каталог кэша:

    export UV_CACHE_DIR="$PWD/.uv-cache"
    uv sync --extra dev

    uv run ruff check src tests
    uv run ruff format --check src tests
    uv run mypy src
    uv run pytest tests/ -q

Начиная с Захода 2 команды `ruff`, `mypy` и `pytest` расширяются на `packages/*/src` и `packages/*/tests`.

**С Захода 11.F у Контура А один вход — `make check`** (стандарт `newproj agent`):
`scripts/check.sh` гоняет lock, ruff/format, mypy src+5 пакетов, pytest
workspace, `bench/audit`, `--offline-verify`, `--replay-receipts`, фронтенд
tsc/build/contrast, `detect-secrets`, `bandit`, `pip-audit` и `git diff --check`.
Тот же скрипт вызывает job `check` в GitHub Actions, поэтому локальный гейт и CI
не могут разойтись. Перечисленные ниже команды остаются расшифровкой шагов.
Начиная с закрытия Захода 0 сюда же входит оффлайн-проверка эталонных корпусов из `bench/corpora/` (пересборка в `.bench-cache/` + сверка дайджестов и цитат за `0` сетевых вызовов).

**Базовая линия на старте (2026-12-05):** `1318 passed` (Python 3.13), `ruff check` и `ruff format --check` — чисто, `mypy src` — 51 файл без ошибок. Общее число тестов от захода к заходу не может уменьшаться.

### 3.2. Контур Б — Live Model Gate (обязателен при изменении промптов, схемы экстрактора или селектора)

1. Не менее **`N = 5` независимых прогонов** со свежим ключом кэша (чтобы исключить чтение старых ответов и замерить провайдерскую дисперсию).
2. Метрики публикуются строго в виде **`median [min..max]`** по всем 5 прогонам (публикация только лучшего прогона запрещена).
3. Все 5 наборов сырых JSON-ответов сохраняются в репозиторий, становясь детерминированными фикстурами Контура А для CI и внешних разработчиков без API-ключей.

---

## 4. Стандарты отчётности и метрик

### 4.1. Шаблон отчёта в `docs/reports/YYYY-MM-DD-<slug>.md`
В `docs/reports/` кладутся **только** отчёты о измерениях (архитектурные заметки, брейнштормы и ревью кладутся в `docs/notes/`). Каждый файл обязан начинаться с шапки метаданных (`commit`, `corpus_id`, `n`, `model`, `prompt_version`, `mode: offline_replay | live_5x`) и содержать 7 фиксированных разделов:
1. `Контекст и проверяемый вопрос` (порог успеха назван до прогона);
2. `Метод и корпус` (ссылка на `corpus_id` из `bench/corpora/manifest.json`);
3. `Числа` (`median [min..max]`, без округления провалов);
4. `Пределы` (размер выборки `n`, домен, что этот замер НЕ доказывает);
5. `Решение` (принято / отклонено / запарковано);
6. `Воспроизведение` (точные команды из чистого клона репозитория);
7. `Проверки ворот` (вывод Контура А).

### 4.2. Строка в журнале §7 этого документа

| дата | заход | контур | что измеряли | команда | результат (`median [min..max]`) | commit |
|---|---|---|---|---|---|---|

---

## 5. Детальные планы заходов (Заход 0 → Заход 11)

---

### Заход 0. Эпистемическая гигиена, архивация отчётов и воспроизводимый `bench/`

**Цель.** Расчистить навигационный шум из 52 исторических отчётов, устранить рассинхрон ручных цифр между `README.md` / `PLAN.md` / `SCORECARD.md` и ликвидировать зависимость бенчмарков от исчезающего `/tmp/lise-real/` и случайных `uuid4`.

**Предусловия.** Нет. Выполняется до любых правок `src/lise/`.

**Объём и файлы.**
- Переместить (`git mv`): `docs/reports/2026-11-*.md` → `docs/archive/v0.18-reports/` + создать `docs/archive/v0.18-reports/INDEX.md` и `docs/reports/TEMPLATE.md`, `docs/notes/.gitkeep`.
- Создать: `bench/corpora/manifest.json`, `bench/corpora/loader.py`, `bench/build_scorecard.py`, `tests/test_bench_manifest.py`.
- Создать эталонную человеческую фикстуру: `bench/corpora/human_sr/` (минимум 1 открытый систематический обзор CC-BY с 10–15 открытыми первичными статьями PMC CC-BY, сжатыми текстами/абстрактами и таблицей характеристик/эффектов `human_ground_truth.json`, выписанной из таблиц самого обзора).
- Исправить: `bench/m3/accept_v8.py` (перевести поиск целевых утверждений с мёртвых префиксов `uuid4` на детерминированные `(pmcid, citation_token)`), `bench/conflict/rebuild_corpus.py` (явно помечать синтетические оффсеты флагом фикстуры и выводить в `.bench-cache/`), `.gitignore` (добавить `.bench-cache/`), `README.md` (убрать захардкоженное устаревшее число тестов в пользу ссылки на `bench/SCORECARD.md`).

**Интерфейсный контракт.**
- *Потребляет:* существующий публичный API `lise` (`0.18.0`, `SCHEMA_VERSION = 7`).
- *Производит:*
  - `bench.corpora.loader.ensure_corpus(corpus_id: str, cache_dir: Path = Path(".bench-cache")) -> Path` — идемпотентно собирает и проверяет по `sha256` корпус из `bench/corpora/manifest.json` без сети;
  - `python bench/build_scorecard.py --check` — проверяет, что `bench/SCORECARD.md` совпадает с JSON-квитанциями прогонов.

**Задачи.**
- [x] Перенести 52 файла `2026-11-*.md` из `docs/reports/` в `docs/archive/v0.18-reports/` с поясняющим `INDEX.md`; положить пустой шаблон 7 разделов в `docs/reports/TEMPLATE.md`.
- [x] Описать воспроизводимые корпуса (`golden_8`, `conflict_v1`, `human_sr_v1`) в `bench/corpora/manifest.json` с проверкой `sha256` и лицензий; закоммитить компактные сжатые входные тексты для оффлайн-сборки из чистого клона; добавить `.bench-cache/` в `.gitignore`.
- [x] Починить `bench/m3/accept_v8.py`: избавиться от хардкода случайных `uuid4` строк умершей `m6.db`, переведя адресацию на детерминированные идентификаторы статей и `citation_token`.
- [x] Написать `bench/build_scorecard.py` и перегенерировать `bench/SCORECARD.md` напрямую из JSON-квитанций; синхронизировать ссылки в `README.md`.
- [x] Добавить тест `tests/test_bench_manifest.py`, проверяющий валидность `manifest.json` и работу `build_scorecard.py --check`.

**Запрещено.** Менять код в `src/lise/`; редактировать задним числом цифры внутри архивных отчётов `v0.18-reports/`; удалять существующие JSON-квитанции прогонов.

**Ворота приёмки Захода 0.**
1. Базовые ворота Контура А (§3.1) — зелёные.
2. С удалённым `/tmp/lise-real` и пустым `.bench-cache/` команды оффлайн-пересборки и проверки корпусов (`golden_8`, `conflict_v1`, `human_sr_v1`) отрабатывают с нуля за `0` сетевых вызовов и возвращают `exit 0`.
3. `UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/build_scorecard.py --check` — `exit 0`.
4. В `docs/reports/` лежит только `TEMPLATE.md` (0 неструктурированных старых отчётов).

---

### Заход 1. Ядро `lise`: `DomainPack`, `StudyContext`, индексы `v8`, локальные аббревиатуры и `claimcheck`

**Цель.** Сделать ядро универсальным по научным дисциплинам, отделить проверяемый контекст эксперимента (`StudyContext`) от утверждения результата (`Claim`), добавить двухслойный учёт покрытия статьи (`paper_coverage` + `paper_blocks_fts`) и ускорить выборку кластеров до миллисекунд на десятках тысяч утверждений при `0` внешних зависимостей.

**Предусловия.** Заход 0 закрыт. Проверено текущее значение `SCHEMA_VERSION` в `src/lise/kernel.py` (ожидается `7` → целевое `8`, см. §6.1).

**Объём и файлы.**
- Создать: `src/lise/domains.py`, `src/lise/data/domains/{biomed,molecular_biology,chemistry_materials,general_science}.json`.
- Изменить: `src/lise/models.py`, `src/lise/kernel.py`, `src/lise/store.py`, `src/lise/service.py`, `src/lise/lexicon.py`, `src/lise/extractor.py`, `src/lise/resolve.py`, `src/lise/claimcheck.py`, `CONTRACT.md`.
- Тесты и бенчмарк: `tests/test_domains.py`, `tests/test_study_context.py`, `tests/test_migrate_v8.py`, `tests/test_lexicon_abbrev.py`, `tests/test_coverage.py`, `bench/platform/conflict_scale.py`.

**Интерфейсный контракт.**
- *Потребляет:* ядро `lise` и воспроизводимые корпуса из Захода 0.
- *Производит (стабильные сигнатуры для Заходов 2–6):*
  - `lise.domains`: `DomainPack`, `get_domain_pack(domain_id: str = "biomed") -> DomainPack`, `list_domain_packs() -> tuple[str, ...]`;
  - `lise.models`: `EVIDENCE_TIERS`, `StudyContext` (`EntityKind` включает `"context"`), расширенный `Claim(..., context_id: str | None = None, evidence_tier: str = "full_text", effect_metric: str = "")`, ключ `"dosage"` в `FACET_KEYS`;
  - `lise.service`: `attach_context(store: LiseStore, context: StudyContext, *, session_id: str, topic_id: str | None = None, artifact_store: ArtifactStore | None = None, run_id: str | None = None) -> str` (проверяет `artifact_text[start:end] == context.quote`);
  - `lise.store.CorpusStore`:
    - `CoverageRecord(paper_id, artifact_sha256, pass_kind, scope_key, domain, schema_sha256, prompt_version, model, claims_written, truncated, omitted_locators, run_id, created_at)`,
    - `BlockHit(paper_id, locator, kind, start, end, snippet, rank)`,
    - `record_coverage(entry: CoverageRecord) -> None`,
    - `coverage_of_many(paper_ids: Sequence[str], *, domain: str | None = None) -> dict[str, list[CoverageRecord]]`,
    - `links_of_many(entity_ids: Sequence[str], *, rel: str | None = None, as_of: str | None = None) -> dict[str, list[Link]]`,
    - `search_paper_blocks(query: str, *, paper_ids: Sequence[str] | None = None, kinds: Sequence[str] | None = None, limit: int = 50) -> list[BlockHit]`,
    - `entity_names_epoch() -> int`;
  - `lise.lexicon`: `LocalAbbreviation(short: str, long: str, offsets: tuple[int, int])`, `extract_local_abbreviations(text: str) -> dict[str, LocalAbbreviation]`;
  - `lise.claimcheck`: разделение вердиктов `distorts_result` и `missing_context_in_quote`, поддержка проверки с привязанным `StudyContext`.

**Задачи.**
- [ ] Реализовать `src/lise/domains.py` и 4 JSON-профиля; гарантировать тестом побитовое совпадение словарей `biomed.json` с текущими константами `models.py` и `resolve.py`.
- [ ] Добавить `StudyContext`, новые поля `Claim` и фасет `dosage` в `models.py` и `service.py` (`attach_context` с обязательной проверкой цитаты по артефакту и ретракции статьи).
- [ ] Реализовать идемпотентную миграцию `SCHEMA_VERSION = 8` в `kernel.py`: колонка `domain` в `corpus_topics`, таблицы `claim_index`, `paper_coverage`, `paper_blocks` + `paper_blocks_fts`, транзакционный бэкфилл БД `v7 → v8`.
- [ ] Реализовать новые батч-методы в `SqliteCorpusStore`, индексацию блоков при наличии `OffsetMap` и кэширование `NameIndex` по `entity_names_epoch`; перевести `resolve.py` на `claim_index`, `links_of_many` и ось `dosage`.
- [ ] Реализовать детерминированный алгоритм Шварца–Хёрста `extract_local_abbreviations` в `lexicon.py` и подключить раскрытие локальных сокращений статьи в компиляторе батчей и резолвере.
- [ ] Разделить `distorts_result` и `missing_context_in_quote` в `claimcheck.py` и поддержать передачу `StudyContext`.
- [ ] Синхронно обновить `CONTRACT.md`.

**Запрещено.** Добавлять внешние зависимости; ломать обратную совместимость вызовов с дефолтным `domain="biomed"`; ослаблять валидацию смещений у `StudyContext`.

**Ворота приёмки Захода 1.**
1. Контур А (§3.1) зелёный; все старые 1 318 тестов проходят без удаления + зелёные все 5 новых тестовых модулей.
2. Производительность: `UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/platform/conflict_scale.py --claims 50000` выполняет расчёт конфликтов по целевому кластеру быстрее **`200 мс`** (записать `median [min..max]` по 5 запускам в §7).
3. Качество на корпусах `conflict_v1` и `human_sr_v1` (оффлайн): деградация `0` потерянных золотых пар; отдельно замерить и зафиксировать в отчёте прирост от `extract_local_abbreviations` без ручного словаря условий.

---

### Заход 2. Пакеты проверенных знаний `lise.packs` + `uv workspace` + локальная онтология `lise-ontology`

**Цель.** Открыть детерминированный обмен проверенными корпусами (`.lise-pack.tar.gz` на чистом `stdlib`), конструктивно запереть архитектурные границы пакетов AST-тестом и решить проблему «холодного старта» сущностей через мгновенный локальный оффлайн-индекс мировых онтологий (`CURIE`).

**Предусловия.** Заход 1 закрыт.

**Объём и файлы.**
- Создать в ядре: `src/lise/packs.py`, обновить `src/lise/cli.py` и `CONTRACT.md`.
- Создать защиту границ: `tests/test_architecture_boundaries.py`, `tests/test_packs.py`.
- Настроить `uv workspace` в корневом `pyproject.toml`.
- Создать пакет `packages/lise-ontology/`: `pyproject.toml`, `src/lise_ontology/{__init__.py,schema.py,builder.py,grounder.py,cli.py}`, `tests/`.

**Интерфейсный контракт.**
- *Потребляет:* `StudyContext`, `Claim`, `paper_coverage`, `extract_local_abbreviations`, `match_form` из Захода 1.
- *Производит:*
  - `lise.packs`:
    - `PackManifest(format_version, domain, counts, licenses, merkle_sha256, created_at)`,
    - `export_pack(store: LiseStore, out_path: Path, *, topic_id: str | None = None, session_id: str | None = None) -> PackManifest`,
    - `verify_pack(pack_path: Path, *, artifact_store: ArtifactStore | None = None, require_artifacts: bool = False) -> PackVerification`,
    - `import_pack(store: LiseStore, pack_path: Path, *, artifact_store: ArtifactStore | None = None, verify_quotes: bool = True, run_id: str | None = None) -> PackImportReport`,
    - CLI: `lise pack export | import | verify`;
  - `lise_ontology`:
    - `GroundingResult(status: Literal["matched", "ambiguous", "unmatched"], curie: str | None, label: str, ontology: str, candidates: tuple[str, ...])`,
    - `OntologyGrounder.ground(name: str, *, entity_type: str | None = None, organism_hint: str | None = None, local_abbrevs: Mapping[str, str] | None = None) -> GroundingResult`,
    - `OntologyGrounder.ground_corpus(store: LiseStore, *, topic_id: str | None = None, run_id: str | None = None) -> GroundingBatchReport`,
    - CLI: `lise-ontology build` (из локальных TSV/JSON/OBO дампов HGNC, UniProt, ChEBI, MONDO, Cellosaurus, NCBI Taxonomy, MeSH).

**Задачи.**
- [ ] Реализовать `src/lise/packs.py` (`tar.gz` с каноническим JSONL без полных закрытых текстов, расчёт `merkle_sha256`, транзакционный `import_pack` с проверкой `check_quote` и `artifact_sha256`) и подключить команды `lise pack` в `cli.py`.
- [ ] Написать `tests/test_architecture_boundaries.py` (AST-сканер `src/lise/` и `packages/*/src/`, отвергающий любые запрещённые импорты; проверить на синтетической фикстуре нарушения).
- [ ] Настроить `[tool.uv.workspace]` в `pyproject.toml`, проверив сохранность точки входа `lise` и сборки wheel ядра.
- [ ] Реализовать `packages/lise-ontology`: сборщик компактной SQLite-базы `ontology.db` с индексами по `match_form` и `OntologyGrounder` с учётом типа сущности, таксона из `StudyContext.system` и локальных аббревиатур статьи.
- [ ] Создать замороженную мини-фикстуру онтологии в `packages/lise-ontology/tests/fixtures/` (включая реальные синонимы `βHB / beta-hydroxybutyrate / (R)-3-hydroxybutyrate → CHEBI:17066`, клеточные линии, гены мыши/человека и конфликтные омонимы `IL-6` vs `IL-6R`, `EPA` vs `EPA+DHA`).

**Запрещено.** Вызовы сети внутри `OntologyGrounder.ground()`; молчаливый выбор одного `CURIE` при неразрешённой омонимии; включение закрытых текстов статей в `.lise-pack.tar.gz`.

**Ворота приёмки Захода 2.**
1. Контур А зелёный по всему workspace (`src/lise` + `packages/lise-ontology`); AST-тест архитектурных границ зелёный.
2. Round-trip пакета: экспорт эталонного корпуса → импорт в пустую БД с `verify_quotes=True` даёт 100% совпадение всех сущностей, связей и `citation_token`; искажение 1 байта цитаты или `merkle_sha256` бросает `ValidationError` и оставляет БД пустой.
3. Производительность и точность `OntologyGrounder`: скорость **`> 5 000 терминов/сек`** (`median` на 10 000 запросов), **`0` ложных слияний** на наборе омонимов и составных рукавов.

---

### Заход 3. Озеро литературы `packages/lise-lake`: гибридный поиск, граф цитирований и нормализаторы

**Цель.** Обеспечить отбор релевантной современной и исторической литературы из локального каталога за **`< 200 мс`** без сетевых API, а также детерминированный разбор таблиц и исходников LaTeX с точным `OffsetMap`.

**Предусловия.** Заход 2 закрыт (используется `OntologyGrounder` для синонимического расширения поисковых запросов).

**Объём и файлы.**
- Создать пакет `packages/lise-lake/`: `pyproject.toml`, `src/lise_lake/{__init__.py,store.py,ingest_snapshots.py,retriever.py,snowball.py,parsers/{tables.py,latex.py,pdf_external.py}}`, `tests/`, `bench/platform/lake_bench.py`.

**Интерфейсный контракт.**
- *Потребляет:* `lise.ingest.offsets.OffsetMap`, `lise.models.normalize_identifier`, `lise_ontology.OntologyGrounder`.
- *Производит:*
  - `CandidateWork(work_id, identifiers, title, abstract, year, published_day, is_oa, license, is_retracted, cited_by_count, best_quartile_rank, oa_body_uri, retrieval_sources, rrf_score)`;
  - `LakeRetrievalResult(candidates: tuple[CandidateWork, ...], excluded_retracted: tuple[CandidateWork, ...], stats: Mapping[str, int])`;
  - `LakeRetriever.search(query: str, *, limit: int = 2000, year_from: int | None = None, year_to: int | None = None, snowball_hops: int = 1) -> LakeRetrievalResult`;
  - `StructuredTableNormalizer.normalize_jats_tables(xml_bytes: bytes) -> ParsedFullText` (совместимый с `OffsetMap` `lise.fulltext/1`);
  - `ArxivLatexParser.parse_archive(tar_gz_bytes: bytes) -> ParsedFullText` (`normalizer="lise.latex/1"`, при необходимости расширить допустимые `normalizer` в `lise.ingest.offsets` отдельным совместимым коммитом с тестом).

**Задачи.**
- [ ] Реализовать `LakeStore` и потоковые загрузчики снапшотов (OpenAlex JSONL, PubMed XML, инвентарь PMC OA, arXiv метаданные) + двунаправленную таблицу `citations(citing_id, cited_id)`.
- [ ] Реализовать `LakeRetriever`: BM25 с расширением терминов через `lise-ontology` + локальный квантованный векторный индекс (`int8/binary`) + 1-hop backward/forward co-citation snowballing + слияние `RRF(k=60)` с автоматическим отведением `is_retracted=1` в `excluded_retracted`.
- [ ] Реализовать `StructuredTableNormalizer` (самодостаточные строки таблиц с заголовками колонок и точными байтовыми спанами `Run`/`Block`), `ArxivLatexParser` и тонкий `PdfExternalAdapter` (конвертация GROBID TEI / Docling JSON в `OffsetMap`).
- [ ] Покрыть тестами нахождение «исторического предка» (статья 1980-х без современного термина в тексте находится через co-citation от семенного пула) и точность байтовых смещений на таблицах и LaTeX.

**Запрещено.** Писать собственный OCR/PDF-движок; ходить в сеть внутри тестов; записывать необработанных кандидатов напрямую в `CorpusStore` в обход провенанса.

**Ворота приёмки Захода 3.**
1. Контур А зелёный по всему workspace.
2. Скорость на локальном озере `≥ 100 000` работ: `lake_bench.py` выдаёт `median < 200 мс` на полный цикл `BM25 + dense + co-citation snowball + RRF`.
3. `100%` сгенерированных из таблиц и LaTeX `OffsetMap` проходят валидацию `OffsetMap.from_json` и `check_quote`; намеренный сдвиг на 1 байт отвергается.

---

### Заход 4. Стигмергический рой и Двухслойная память (`packages/lise-swarm`)

**Цель.** Собрать сквозной исследовательский движок: секунды на первичную карту по сотням абстрактов, вечное переиспользование уже прочитанных статей (`0` повторных вызовов экстрактора), точечный `Zoom-In` по секциям/таблицам без слепых пятен и полная трассируемость выводов (`PRISMA` + `VerdictProof` + `RunBundle`).

**Предусловия.** Заходы 0–3 закрыты.

**Объём и файлы.**
- Создать пакет `packages/lise-swarm/`: `pyproject.toml`, `src/lise_swarm/{__init__.py,models.py,committer.py,planner.py,harvester_abstract.py,harvester_fulltext.py,zoom_in.py,prisma_log.py,verdict_proof.py,engine.py,cli.py}`, `tests/`.

**Интерфейсный контракт.**
- *Потребляет:* `lise` (`DomainPack`, `StudyContext`, `Claim`, `paper_coverage`, `paper_blocks_fts`, `resolve`, `falsify`), `lise_ontology.OntologyGrounder`, `lise_lake.LakeRetriever`.
- *Производит:*
  - `ResearchQuery(question: str, domain: str = "biomed", year_from: int | None = None, year_to: int | None = None, max_abstracts: int = 300, max_fulltexts: int = 40, token_budget: int = 500_000)`;
  - `SwarmEvent` (типизированные события прогресса `wave_0_pool`, `wave_1_abstract_map`, `wave_2_deep_delta`, `completed` для CLI и будущего SSE в Заходе 6);
  - `ResearchResult(run_id, plan, prisma_summary, delta_matrix, verdict_proofs, study_contexts, falsification, spend_summary, manifest_sha256)`;
  - `ResearchSwarm.run(query: ResearchQuery, *, on_event: Callable[[SwarmEvent], None] | None = None) -> Awaitable[ResearchResult]`;
  - `ResearchSwarm.replay(run_id: str) -> ResearchResult` (детерминированное воспроизведение).

**Задачи.**
- [ ] Реализовать `SingleWriterCommitter` (асинхронная очередь пакетных транзакций к `SqliteKernel`), `SpendLedger` и таблицу/лог `run_selection_log` (PRISMA).
- [ ] Реализовать `QueryPlanner` и `Tier0Selector` (разделение кандидатов `LakeRetriever` через `coverage_of_many` на уже покрытые статьи, новые абстракты и кандидаты глубокого чтения / секционного `Zoom-In`).
- [ ] Реализовать `Tier1AbstractHarvester` (высокопараллельное асинхронное извлечение из абстрактов с кэшируемым системным промптом, `evidence_tier="abstract"` и записью `abstract_triage` в `paper_coverage`).
- [ ] Реализовать `Tier2FullTextHarvester` (`StudyContext + Claims`, `canonical_fulltext`) и `Tier3ZoomInExtractor` (поиск узких параметров запроса через `search_paper_blocks`, отправка блока `≤ 1 500` символов, пересчёт смещений через `ExtractionPrompt.source_offsets`, запись `section_zoom` в `paper_coverage`).
- [ ] Реализовать `DeltaAndFalsificationRunner` с генерацией `VerdictProof` (цепочка канонизации и осей расхождения на каждую пару) и `replay(run_id)`.

**Запрещено.** Неструктурированная текстовая переписка между агентами; смешивание `abstract` и `full_text` уровней без фильтра; игнорирование отвергнутых швом цитат (все отказы фиксируются в метриках рана).

**Ворота приёмки Захода 4.**
1. Контур А зелёный по всему workspace (включая стресс-тест `100` параллельных корутин записи через `SingleWriterCommitter` — `0` ошибок `database is locked`).
2. **Тест вечной памяти («Никогда не ходить дважды»):** повторный запуск `ResearchSwarm.run` по смежному вопросу над тем же пулом из 100 статей совершает **`0` повторных вызовов экстрактора** на покрытых документах.
3. **Тест `Zoom-In` без слепых зон:** целевой численный факт из таблицы/подсекции, отсутствующий в первичном каноническом наборе 20 утверждений статьи, обнаруживается через `paper_blocks_fts`, до-извлекается с валидными байтовыми смещениями исходного артефакта и проходит `citecheck`.
4. **Слепой тест на человеческом эталоне (`human_sr_v1` из Захода 0):** прогон Контура А (и при наличии ключей — Контура Б `5x` с фиксацией `median [min..max]`) на внешнем систематическом обзоре с человеческой таблицей истины; отчёт публикуется в `docs/reports/` по шаблону §4.1.

---

### Заход 5. Шина баз белков, ДНК и молекул (`packages/lise-bio`) и `PreWetLabAuditor`

**Цель.** Соединить литературные доказательства со структурированными биологическими и химическими БД через `EntityNode.curie` и автоматически выявлять риски эксперимента до похода в лабораторию.

**Предусловия.** Заход 2 закрыт (нужны `StudyContext` и `CURIE` из `lise-ontology`; может выполняться после Захода 4 либо параллельно в отдельном worktree).

**Объём и файлы.**
- Создать пакет `packages/lise-bio/`: `pyproject.toml`, `src/lise_bio/{__init__.py,models.py,bus.py,adapters/{uniprot.py,structure.py,orthologs.py,chembl.py},auditor.py}`, `tests/` (с замороженными JSON-ответами открытых API в `tests/fixtures/`).

**Интерфейсный контракт.**
- *Потребляет:* `EntityNode.curie`, `StudyContext`, `Claim`, `ArtifactStore`, `LicensePolicy`.
- *Производит:*
  - `DbFact(subject_curie, source_db, source_release, record_uri, record_sha256, license, facet_kind, summary, structured_data)`;
  - `WetLabRiskFlag(severity: Literal["high", "medium", "info"], kind: str, summary: str, supporting_claims: tuple[str, ...], supporting_db_facts: tuple[str, ...])`;
  - `BioDbBus.enrich_entities(curies: Sequence[str]) -> tuple[DbFact, ...]`;
  - `PreWetLabAuditor.audit(store: LiseStore, *, topic_id: str | None = None, target_organism: str = "NCBITaxon:9606", db_facts: Sequence[DbFact]) -> tuple[WetLabRiskFlag, ...]`.

**Задачи.**
- [ ] Реализовать `BioDbBus` с локальным кэшем, строгим лицензионным гейтом и сохранением сырых записей в `ArtifactStore` под `record_sha256`.
- [ ] Реализовать 4 открытых адаптера: `UniProtAdapter` (домены, активные сайты, субклеточная локализация), `StructureAdapter` (PDB + AlphaFold `pLDDT`), `OrthologConservationAdapter` (консервативность белка и сайта между модельным организмом `StudyContext.system` и целевым таксоном), `ChEMBLBioactivityAdapter` (панель `Kd / Ki / IC50` и off-target мишеней в концентрации из `StudyContext.dosage_regime`).
- [ ] Реализовать детерминированный `PreWetLabAuditor`, порождающий `WetLabRiskFlag` при межвидовом несовпадении сайта, неселективной рабочей концентрации или недостижимой локализации мишени.

**Запрещено.** Подключать источники с закрытой/несовместимой лицензией без явного отказа гейта; сохранять `DbFact` без `source_release` и `record_sha256`; выдавать запись БД за литературный `Claim`.

**Ворота приёмки Захода 5.**
1. Контур А зелёный по всему workspace (0 сетевых вызовов в тестах, полная проверка на замороженных фикстурах).
2. Сквозной сценарий: мышиная литературная гипотеза + малая молекула → аудитор автоматически поднимает карточку мишени, находит неконсервативный остаток при переносе на человека и off-target активность в рабочей дозе, проверяя все `record_sha256`.
3. Негативный тест: попытка скормить запись с закрытой/неизвестной лицензией или битым дайджестом детерминированно отвергается.

---

### Заход 6. Исследовательский веб-интерфейс и сервер (`packages/lise-web`)

**Цель.** Дать учёному полноценное рабочее место: диалог постановки задачи слева, потоковая телеметрия роя, интерактивная дельта-матрица, протокольный чеклист и 1-клик инспектор дословных цитат справа.

**Предусловия.** Заходы 0–4 (и Заход 5 для вкладки BioDB) полностью закрыты.

**Объём и файлы.**
- Создать пакет `packages/lise-web/`:
  - `backend/` (FastAPI приложение: REST + SSE эндпоинты, чтение из `lise`, `lise-swarm`, `lise-bio`);
  - `frontend/` (React + TypeScript + Vite: Split-View лабораторный интерфейс с высоким контрастом >= 4.5:1 и навигацией с клавиатуры);
  - `tests/` (API-тесты `TestClient` + браузерный E2E-сценарий Playwright на детерминированном демо-корпусе).

**Интерфейсный контракт.**
- *Потребляет:* `ResearchSwarm`, `PreWetLabAuditor`, `lise.packs`, `lise.bibtex`, `lise.service.citecheck`.
- *Производит:*
  - HTTP/SSE API: `POST /api/runs` (запуск), `GET /api/runs/{run_id}/events` (SSE поток волн Wave 0/1/2), `GET /api/runs/{run_id}/matrix`, `GET /api/papers/{paper_id}/excerpt?start=...&end=...` (проверенный срез артефакта для подсветки), `GET /api/topics/{topic_id}/pack`, `GET /api/topics/{topic_id}/bibtex`;
  - Веб-клиент с 4 вкладками (`Дельта-матрица`, `Pre-Wet-Lab & BioDB`, `Фальсификатор`, `PRISMA & Экспорт`) и выезжающим `Provenance Drawer`.

**Задачи.**
- [ ] Реализовать FastAPI бэкенд с потоковой отдачей `SwarmEvent` по SSE и строгой выдачей фрагментов артефакта с проверкой `artifact_sha256`.
- [ ] Реализовать Split-View фронтенд: панель диалога и живой PRISMA-воронки слева; 4 аналитические вкладки и фильтр `только full_text / включая abstract` справа.
- [ ] Реализовать `Provenance Drawer`: подсветка точного диапазона `artifact_text[start:end]` в контексте секции статьи, карточка условий `StudyContext` с её цитатой из *Methods*, статус ретракции и дерево `VerdictProof`.
- [ ] Подготовить детерминированный оффлайн демо-стенд одной командой из чистого клона (на фикстурах Контура А, без необходимости живого LLM-ключа для проверки UI).

**Запрещено.** Вычислять или склеивать противоречия/оффсеты на клиенте; смешивать `abstract` и `full_text` утверждения без явного бейджа уровня; запускать неуправляемые фоновые серверы в обход правил сессии.

**Ворота приёмки Захода 6.**
1. Контур А зелёный по всему монорепозиторию (включая все backend-тесты и `tsc --noEmit` фронтенда).
2. E2E Playwright на оффлайн демо-стенде: отправка гипотезы в чат → отображение Wave 1 → рендер полной Дельта-матрицы и вкладки Pre-Wet-Lab → клик по выводу открывает `Provenance Drawer`, где выделенный текст дословно равен `Claim.quote`; `0` ошибок в консоли браузера и сетевых ответов `5xx`.

---

### Заход 7. Согласованность швов, промпт `v2` (`DomainPack + StudyContext + dosage`) и закрытие хвостов

**Цель.** Устранить 5 межслойных дефектов, найденных при аудите после Захода 6, научить экстрактор ядра строить доменно-осознанный промпт с одновременным извлечением `StudyContext`, `dosage` и `effect_metric` (с привязкой `Claim.context_id`), и полностью закрыть последний хвост `/tmp` в `bench/audit`.

**Предусловия.** Заходы 0–6 закрыты (`1697 passed`).

**Объём и файлы.**
- Изменить в ядре: `src/lise/extractor.py`, `CONTRACT.md`, `tests/test_extractor.py`.
- Изменить в `lise-swarm`: `packages/lise-swarm/src/lise_swarm/{harvesting.py,harvester_abstract.py,harvester_fulltext.py,engine.py}`, `packages/lise-swarm/tests/{test_harvest.py,test_engine.py}`.
- Изменить в `lise-web`: `packages/lise-web/src/lise_web/{services.py,views.py}`, `packages/lise-web/tests/{test_matrix.py,test_excerpt.py}`.
- Изменить в `bench/`: `bench/audit/conftest.py`, добавить `bench/platform/live_extract_v2.py`.

**Интерфейсный контракт.**
- *Потребляет:* `DomainPack` (`get_domain_pack`), `StudyContext`, `attach_context`, `EVIDENCE_TIERS`, `OntologyGrounder`.
- *Производит:*
  - `lise.extractor.build_extraction_prompt(store: LiseStore, paper_id: str, *, artifact_store: ArtifactStore | None, max_chars: int = MAX_PROMPT_CHARS, domain: str = "biomed", include_contexts: bool = False) -> ExtractionPrompt` — при `domain == "biomed"` и `include_contexts is False` сохраняет побитово прежний `PROMPT_VERSION = "8b69546a1417"`; при `include_contexts=True` или `domain != "biomed"` генерирует промпт из `get_domain_pack(domain)` с ключами `dosage`, `effect_metric`, локальным именем рукава `context` на claim и списком `contexts`;
  - `lise_swarm.harvesting`: в `Tier2FullTextHarvester` сначала прикрепляет `StudyContext` (`name -> context_id`), затем компилирует и записывает `Claim` с проставленным `context_id` (и ребром `in_context`) и сохранённым `effect_metric`;
  - `lise_swarm.engine.ResearchSwarm`: `_analyse` и `_falsify` ограничивают пары `delta`, `study_contexts` и пул кандидатов фальсификатора только статьями текущего `pool` рана;
  - `lise_web.views._claim_ref`: поддерживает все 4 `EVIDENCE_TIERS` (`full_text`, `table`, `supplement`, `abstract`) без `409 Conflict`; фильтр глубоких доказательств оставляет `{"full_text", "table", "supplement"}`; `matrix_view` пробрасывает `services.grounder` в `build_verdict_proofs`.

**Задачи.**
- [ ] Перевести `bench/audit/conftest.py` с `/tmp/lise-real` на `bench.corpora.loader.ensure_corpus` в `.bench-cache/`, убедившись, что `pytest bench/audit -q` проходит при удалённом `/tmp/lise-real`.
- [ ] Исправить `lise_web.views._claim_ref` и `matrix_view`: разрешить `table` и `supplement` в `_claim_ref` и счётчиках `tiers`, прокинуть `services.grounder` из `WebServices` в `build_verdict_proofs`.
- [ ] Ограничить `ResearchSwarm._analyse` и `_falsify` пулом статей текущего рана (исключить попадание чужих топиков БД в `delta_summary` и пустые гипотезы фальсификатора при наличии релевантных claim'ов пула).
- [ ] Расширить `build_extraction_prompt` и `compile_extract_batch` параметрами `domain` и `include_contexts`, сохранив старый `PROMPT_VERSION` на дефолтном вызове; переключить `Tier1AbstractHarvester` на `domain=plan.domain`, а `Tier2FullTextHarvester` — на `domain=plan.domain, include_contexts=True` с записью `StudyContext` до `Claim` и связыванием `context_id`.
- [ ] Добавить `bench/platform/live_extract_v2.py`: оффлайн-проверка нового шва на всех 4 доменах + при наличии API-ключа в окружении — прогон Контура Б (`N = 5`, `median [min..max]`) на `golden_8` с сохранением 5 квитанций. Обновить `CONTRACT.md`.

**Запрещено.** Ломать `PROMPT_VERSION = "8b69546a1417"` для вызовов без новых параметров; молча игнорировать неизвестное имя рукава `"context"` в ответе модели (неизвестная ссылка — `RejectedClaim`, а не тихий `None`).

**Ворота приёмки Захода 7.**
1. Контур А по всему workspace + `UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q` при отсутствующем `/tmp/lise-real` — все `exit 0`.
2. Тест `lise-web`: ран с утверждением `evidence_tier="table"` (из `Tier3ZoomInExtractor`) и `OntologyGrounder` успешно отдаёт `200 OK` на `/matrix` и `/excerpt` и включает шаг `CURIE` в `proof.chain`.
3. Тест `lise-swarm`: два разных топика в одной SQLite-базе не протекают друг в друга ни в `ResearchResult.delta_matrix`, ни в веб-представлении; `Claim.context_id` заполнен и проходит `claimcheck` в паре со `StudyContext`.
4. При наличии ключа провайдера выполнен Контур Б (`N = 5`, `median [min..max]`, отчёт в `docs/reports/`); без ключа в среде — зелёный `live_extract_v2.py --offline-verify` и явная запись в §6.

---

### Заход 8. Мост материализации `LakeStore → CorpusStore`, эмбеддер запроса и боевой CLI `lise-swarm`

**Цель.** Замкнуть главный продуктовый контур: позволить `ResearchSwarm` стартовать над **пустой рабочей БД `research.db`** и локальным озером `LakeStore`, автоматически материализуя найденные статьи (абстракты для `Wave 1` и полные тексты открытых работ для `Wave 2`) и подключая живой LLM через CLI.

**Предусловия.** Заход 7 закрыт.

**Объём и файлы.**
- Изменить в `lise-lake`: `packages/lise-lake/src/lise_lake/{retriever.py,embedder.py}`, `packages/lise-lake/tests/test_retriever.py`.
- Изменить в `lise-swarm`: `packages/lise-swarm/src/lise_swarm/{materializer.py,engine.py,cli.py}`, `packages/lise-swarm/tests/{test_materializer.py,test_engine.py,test_swarm_cli.py}`.
- Обновить `CONTRACT.md`.

**Интерфейсный контракт.**
- *Потребляет:* `CandidateWork` (`LakeRetriever`), `attach_paper`, `parse_jats_full_text`, `ArxivLatexParser`, `OpenAiCompatibleClient` (`lise.llm`), `OntologyGrounder`.
- *Производит:*
  - `lise_lake.embedder.QueryEmbedder` (`Protocol`: `dims: int`, `embed_query(text: str) -> Sequence[float]`) + детерминированный локальный `HashedQueryEmbedder` и `HttpQueryEmbedder` (OpenAI-compatible `/v1/embeddings`); `LakeRetriever(..., embedder: QueryEmbedder | None = None)`;
  - `lise_swarm.materializer.LakeMaterializer`:
    - `materialize_candidates(candidates: Sequence[CandidateWork], *, fulltext_limit: int = 40) -> MaterializeReport` — создаёт/обогащает `Paper` в `CorpusStore` через `SingleWriterCommitter`: записывает абстракт озера как артефакт при отсутствии полного текста, а при наличии локального/кэшированного открытого файла по `oa_body_uri` (JATS XML или LaTeX `.tar.gz`) парсит полный текст с `OffsetMap` и индексирует `paper_blocks_fts`;
  - `lise-swarm run`: поддерживает `--ontology`, `--fulltext-root`, `--model`, `--base-url`, `--api-key-env`, `--llm-cache`, создавая живой `OpenAiCompatibleClient` для экстрактора и фальсификатора.

**Задачи.**
- [ ] Реализовать `QueryEmbedder` в `lise-lake` и автоматическое вычисление `query_vector` внутри `LakeRetriever.search`, когда `query_vector` не передан явно, а `embedder` задан.
- [ ] Реализовать `LakeMaterializer` и встроить его в `ResearchSwarm._resolve_pool`: ни один валидный кандидат с идентификатором и лицензией не теряется на пустой `CorpusStore`; отозванные кандидаты озера корректно пишутся в `run_selection_log` без создания `Claim`.
- [ ] Подключить в `lise_swarm.cli` реальный `OpenAiCompatibleClient`, `LlmCache` и `OntologyGrounder`.

**Запрещено.** Скачивать закрытые статьи в обход `LicensePolicy`; перезаписывать уже прикреплённый полный текст коротким абстрактом из озера; делать сетевые запросы в тестах Контура А.

**Ворота приёмки Захода 8.**
1. Контур А зелёный по всему workspace.
2. **Сквозной тест «Пустая рабочая БД + Озеро»:** `CorpusStore` содержит `0` статей, `LakeStore` содержит 50 статей (часть только с абстрактами, часть с локальными JATS `oa_body_uri`, 2 отозванные) → `ResearchSwarm.run` материализует статьи, выполняет `Wave 1` по абстрактам и `Wave 2` + `Zoom-In` по полным текстам, а второй запуск по тому же пулу совершает `0` повторных вызовов экстрактора и `0` дублей `Paper`.
3. Тест CLI `lise-swarm run` с локальным фейковым HTTP/кэш-клиентом LLM и `ontology.db` проходит полный цикл до манифеста и `replay`.

---

### Заход 9. Кэширующий `CachedHttpBioTransport`, динамические `CURIE` рана и `lise-web serve`

**Цель.** Перевести `lise-bio` и `lise-web` со статического списка из 6 демо-файлов на динамическое обогащение любых `EntityNode.curie`, встретившихся в исследовании, и дать боевую команду запуска сервера `lise-web serve`.

**Предусловия.** Заход 8 закрыт.

**Объём и файлы.**
- Изменить в `lise-bio`: `packages/lise-bio/src/lise_bio/{transport.py,live.py}`, `packages/lise-bio/tests/test_live_transport.py`.
- Изменить в `lise-web`: `packages/lise-web/pyproject.toml`, `packages/lise-web/src/lise_web/{bio.py,serve.py,cli.py,demo.py,app.py}`, `packages/lise-web/tests/{test_bio.py,test_serve_cli.py}`.
- Обновить таблицу слоёв в `tests/test_architecture_boundaries.py` (`lise_web` как корень композиции импортирует `{"lise", "lise_ontology", "lise_lake", "lise_swarm", "lise_bio"}`) и `CONTRACT.md`.

**Интерфейсный контракт.**
- *Потребляет:* `lise.ingest.http.HttpClient`, `lise.ingest.cache.HttpCache`, `BioDbBus`, `PreWetLabAuditor`, `LakeStore`, `OntologyGrounder`, `ResearchSwarm`.
- *Производит:*
  - `lise_bio.live.CachedHttpBioTransport(cache_dir: Path, *, http_client: HttpClient | None = None, fallback: BioTransport | None = None)` — строго по белому списку хостов (`rest.uniprot.org`, `alphafold.ebi.ac.uk`, `data.rcsb.org`, `rest.ensembl.org`, `www.ebi.ac.uk`), упаковывает ответ в валидный envelope с `source_release`, `record_uri`, лицензией и `record_sha256`, кэшируя на диске (повторный вызов = `0` HTTP-запросов);
  - `lise_web.bio.DynamicBioProvider` — извлекает `EntityNode.curie` из сущностей, связанных с утверждениями и контекстами пула конкретного `RunRecord`, обогащает их через `BioDbBus` и запускает `PreWetLabAuditor` строго по контекстам этого рана;
  - Единый CLI `lise-web`: подкоманда `lise-web demo` (сохраняет 100% прежнее поведение стенда) и `lise-web serve --db ... --artifacts ... --lake ... --ontology ... [--bio-cache ...] [--model ...] [--port 8765]`.

**Задачи.**
- [ ] Реализовать `CachedHttpBioTransport` в `lise-bio` без сторонних зависимостей (поверх `lise.ingest.http`), с проверкой лицензий, лимитом размера ответа и сохранением конверта на диск.
- [ ] Реализовать `DynamicBioProvider` в `lise-web` (с поддержкой фолбэка на `demo_bio_curies` в демо-режиме), чтобы вкладка `Pre-Wet-Lab & BioDB` отражала реальные белки/молекулы каждого нового вопроса.
- [ ] Разделить CLI `lise-web` на `lise-web demo` и `lise-web serve`, обновив `pyproject.toml` и `test_architecture_boundaries.py`.

**Запрещено.** Открывать произвольные URL вне белого списка БД; ронять весь веб-ран при таймауте внешнего биологического API (недоступность внешнего источника для одного `CURIE` логируется и отражается честным статусом в `BioSnapshot`, не ломая литературную матрицу).

**Ворота приёмки Захода 9.**
1. Контур А зелёный по всему workspace (включая `test_architecture_boundaries.py` и старый `lise-web demo` E2E).
2. Тест `CachedHttpBioTransport` на мок-транспорте `HttpClient`: первый вызов формирует валидный конверт и `record_sha256`, второй читает из кэша при отключённом транспорте; ответ с запрещённого хоста или несовпадающим `CURIE` отвергается.
3. Тест `lise-web serve` (через `TestClient` над временными `corpus.db + lake.db + ontology.db`): `POST /api/runs` проходит от озера до `DynamicBioProvider` и отдаёт валидные матрицу, контексты и `BioSnapshot`.

---

### Заход 10. Прогрессивный рендер `Wave 1`, полировка научного UI и итеративный `Zoom-In`

**Цель.** Убрать UX-шероховатости, выявленные визуальным аудитом реальных скриншотов, показывать учёному карту по абстрактам сразу после `Wave 1` (не дожидаясь конца глубокого чтения) и добавить быстрый уточняющий запрос (`Zoom-In`) поверх пула готового рана.

**Предусловия.** Заходы 7–9 закрыты.

**Объём и файлы.**
- Изменить в `packages/lise-web/src/lise_web/`: `app.py`, `runs.py`, `views.py`.
- Изменить в `packages/lise-web/frontend/`: компоненты `Workspace.tsx`, `RunRail.tsx`, `ProvenanceDrawer.tsx`, вкладки `MatrixTab.tsx`, `BioTab.tsx`, `PrismaTab.tsx`, стили `app.css`, тесты `e2e/golden.spec.ts` и `e2e/states.spec.ts`.
- Обновить `CONTRACT.md` / `docs/notes/2026-12-06-z5-z6-implementation-contract.md`.

**Интерфейсный контракт.**
- *Потребляет:* SSE события `wave_1_abstract_map` / `wave_2_deep_delta`, `Tier3ZoomInExtractor`, `search_paper_blocks`.
- *Производит:*
  - `POST /api/runs/{run_id}/zoom` с телом `{"focus_query": "...", "max_blocks": 10}` — находит в `paper_blocks_fts` по статьям пула `run_id` непрочитанные релевантные блоки/таблицы, до-извлекает утверждения через `Tier3ZoomInExtractor`, эмитит SSE-событие обновления и пересчитывает матрицу рана;
  - Обновлённый фронтенд с прогрессивной отрисовкой `Wave 1`, фильтрами PRISMA, внешними научными ссылками и копированием цитирований.

**Задачи.**
- [ ] **Прогрессивный показ `Wave 1`:** при получении SSE-кадра `wave_1_abstract_map` фронтенд сразу подгружает `/matrix` и рендерит предварительную карту доказательств с заметной плашкой прогресса `Wave 2`, вместо пустого экрана со скелетонами; повысить читаемость состояния кнопки во время выполнения.
- [ ] **Исправления по визуальному аудиту:**
  - локализовать машинные коды этапов/причин в таблице PRISMA, добавить переключатель фильтра `Все / Отсеянные / Включённые` над таблицей и вывести реальный поисковый скор (либо скрывать пустую колонку, когда скора нет);
  - исправить вёрстку длинных `CURIE` и типов в таблице `BioDB` (перенос по `:` / `_`, без разрыва слова посередине), убрать дублирование капса и бейджа в карточках риска;
  - добавить бейджи для всех 4 уровней (`полный текст`, `таблица`, `сапплемент`, `абстракт`), короткие пояснения (`?`) к вкладкам и волнам;
  - в `Provenance Drawer` и таблицу `BioDB` добавить кнопку «Скопировать цитату + токен» и прямые внешние ссылки (`https://doi.org/...`, `PMC`, `UniProt`, `RCSB PDB`, `AlphaFold`, `Ensembl`, `ChEMBL`).
- [ ] Реализовать эндпоинт и UI-блок быстрого уточнения `POST /api/runs/{run_id}/zoom` поверх пула статей завершённого рана.

**Запрещено.** Ломать контраст токенов (`contrast-check.mjs` обязан оставаться `>= 4.5:1` для всех пар); делать внешние сетевые запросы при клике в E2E-тестах (проверять `href` и `rel="noopener noreferrer"`).

**Ворота приёмки Захода 10.**
1. Контур А по всему workspace + `npx tsc --noEmit` + `npm run build` + `node scripts/contrast-check.mjs` — все `exit 0`.
2. Реальный и mock Playwright E2E (`npm run test:e2e` и `LISE_E2E_MOCKS=1 npm run test:e2e`): проверяют появление матрицы уже на `Wave 1`, фильтр «Отсеянные» в PRISMA, наличие валидных внешних ссылок и кнопки копирования в `Provenance Drawer`, а также добор табличного факта через `/zoom` с подсветкой в `Drawer`; `0` ошибок в консоли и `5xx`.
3. Независимое vision-ревью обновлённых скриншотов подтверждает устранение языкового смешения и разрывов `CURIE`.

---

### Заход 11. Локальный first продукт: закрытие известных дефектов и last mile

**Цель.** Превратить demo-grade стенд в продукт, который учёный ставит одной командой, наполняет своим корпусом или готовым паком, задаёт гипотезу и получает ответ с цитатами — без терминала, обучения и потери истории между сессиями. Заход закрывает все дефекты, найденные верификацией Заходов 7–10 и двумя независимыми ревью.

**Предусловия.** Заходы 0–10 закрыты: `1775 passed` + `31 passed` в `bench/audit`, `ruff/format/mypy` чисто, `main` впереди `origin/main` на 94 коммита.

**Полный план.** [2026-12-06-pass-11-local-first-product.md](2026-12-06-pass-11-local-first-product.md) — контракты, файлы, задачи, ворота каждой стадии, DoD, метрики, риски. Ниже — только каркас.

**Стадии.**
| стадия | что закрывает | дней |
|---|---|---|
| **11.A** Честность извлечения | плоские фасеты (167 плоских claim'ов, +154 принятых), раздельные счётчики `claims_rejected`/`arms_refused`/`flat_shape_claims`, replay-гейт квитанций, офлайн-фикстуры реальных режимов отказа, `EntityNode`/`mentions` на свежей БД, run-scoped граундинг, молчаливое выбрасывание сущностей, исправление отчёта Захода 7 | 4 |
| **11.B** Память, контроль, экспорт | гидратация реестра из `corpus_runs`, открытие старых ранов, run-scoped BibTeX/pack, `DELETE /api/runs/{id}`, `zoom_status`, таксономия ошибок, живой счётчик токенов (без цены/ETA) | 4 |
| **11.C** Доставка и данные | Dockerfile/compose/healthcheck, `lise setup` + конфиг + Settings, `pack build/fetch`, три стартовых пака, визард первого запуска, PyPI как вторичный путь | 8 |
| **11.D** Научная поверхность | `ingest-pdf` (GROBID/Docling) и BibTeX-импорт, экран «Ответ» (детерминированный, с цитатами), поиск FTS5, i18n `ru/en`, фоновые запуски и уведомления | 9 |
| **11.F** Инженерный CI и open-source поверхность | один локальный гейт `make check` = CI (стандарт `newproj agent`), инфобезопасность (bandit, pip-audit, detect-secrets + baseline, dependency-review, CodeQL, scorecard), GitHub Actions (check / test-matrix / frontend / docker / package, release с SBOM и cosign, nightly live-smoke), README/SECURITY/CONTRIBUTING/CoC/SUPPORT/CITATION/CHANGELOG/CODEOWNERS, issue и PR шаблоны, dependabot | 3 |
| **11.E** Доверие и релиз | feedback по claim'ам (schema v9), live-smoke/docker/e2e в CI, USER_GUIDE/TROUBLESHOOTING, релиз `v0.20.0`, пилот 3–5 учёных | 6 + пилот |

**Интерфейсный контракт (сводка).**
- *Потребляет:* `compile_extract_batch`, `OntologyGrounder`, `extract_mentions`, `RunRegistry`, `ResearchSwarm.replay`, `PdfExternalAdapter`, `lise.packs`.
- *Производит:*
  - `ExtractBatch.normalized_facets`; `HarvestReport.{claims_rejected,arms_refused,normalized_facets,dropped_response_keys}`; `ResearchResult.{entities,mentions,entities_skipped}`;
  - `lise_swarm.grounding.attach_run_entities(store, grounder, *, run_id, paper_ids, session_id, committer)` — только `matched`, `ambiguous/unmatched` не создают узлов;
  - `RunRegistry.hydrate(limit=200)` и ленивый `replay`; `DELETE /api/runs/{run_id}`; `zoom_status`; `GET /api/runs/{id}/bibtex|pack|answer|answer.md`; `GET /api/search`; `POST /api/claims/{id}/feedback`; `GET/PUT /api/settings`;
  - `lise setup`, `lise pack build|fetch`, `lise ingest-pdf`, `lise ingest-bibtex`.

**Задачи (по стадиям, полный список — в плане).**
- [ ] 11.A: разделить счётчики отказов; нормализовать плоские `FACET_KEYS` до `_compile_claim` с политикой коллизий; `--replay-receipts` как тест; фикстуры «плоский/парафраз/comparator/длинный/чужой рукав»; `attach_run_entities` + `extract_mentions`; `dropped_response_keys`; исправить §3.3/§5 отчёта Захода 7.
- [x] 11.B: гидратация реестра из `corpus_runs` (limit 200) + ленивый `swarm.replay` + алиас `swarm_id → web_id`; run-scoped `/api/runs/{id}/bibtex|pack` (скоуп — `lineage.run_id` + пул, тема не нужна); `DELETE /api/runs/{id}` с отменой зума и сохранением токенов; `zoom_status`/`zoom_error` и отказ от stale-матрицы; таксономия ошибок (`missing_key`, `rate_limited`, `upstream_timeout`, `empty_pool`, `no_fulltext`) + `GET /api/health?deep=1`; живой счётчик токенов (`usage`-кадры, `spend_live`), без цен и ETA.
- [ ] 11.C: Docker, конфиг/setup, packs, визард, PyPI.
- [ ] 11.D: PDF/BibTeX, «Ответ», поиск, i18n, фон.
- [ ] 11.E: feedback, CI, docs, релиз, пилот.

**Запрещено.** Ослаблять провенанс: `context_id` на отбракованный рукав (сальваж отклонён обоими ревьюерами — выигрыш +1/+6 не стоит инварианта); `EntityNode` из `ambiguous/unmatched`; LLM-синтез ответа в этом заходе; тихая толерантность без счётчика; закрытые тексты в паках; ключ в образе/логах.

**Ворота приёмки Захода 11.**
1. Все ворота стадий 11.A–11.E — `exit 0`.
2. Продуктовый Definition of Done (план, §4): чистый Docker → визард → гипотеза → ответ с цитатой → экспорт → рестарт с историей → отмена → живой расход токенов.
3. `--replay-receipts` воспроизводит 445→599 и раскладку отказов; `failed 0` в новом Контуре Б N=5.
4. Свежая БД без ручного seed даёт `entity >= 1`, `mentions >= 1` и непустой BioDB.
5. Пилот 3–5 учёных: TTFI ≤ 10 мин, ≥ 2 из 5 «я этого не знал», список дефектов заведён в Заход 12.
6. Ревью `hy4-flash (max)` + `mimo-v2.6-pro (max)` по 11.A и 11.C закрыты: каждый пункт либо код/тест, либо запись в §6.12.

---

## 6. Развилки и граничные решения (решать явно, не молча)

### 6.1. Номер версии схемы БД (`SCHEMA_VERSION`)
На 2026-12-05 в `src/lise/kernel.py` установлено `SCHEMA_VERSION = 7` (в `PLAN.md` словом «v8» называлась семантическая линия правок payload без подъёма версии таблиц). Перед стартом Захода 1 исполнитель проверяет `grep -n 'SCHEMA_VERSION =' src/lise/kernel.py`: если версия `7` — миграция получает номер `8`; если занят — берётся следующий свободный номер с синхронным обновлением `CONTRACT.md` и спеки.

### 6.2. Расположение спецификации в git
Решено 2026-12-05: поскольку `docs/superpowers/` игнорируется в `.gitignore`, каноническая архитектурная спецификация размещена под версионным контролем в [docs/specs/2026-12-05-platform-architecture-design.md](../specs/2026-12-05-platform-architecture-design.md), чтобы любой чистый клон и worktree имели полный контекст без локальных файлов.

### 6.3. Упаковка `uv workspace`
Перевод корневого `pyproject.toml` в workspace в Заходе 2 не должен менять имя пакета `lise`, CLI-точку входа `lise = "lise.cli:main"` и нулевой список `dependencies = []` у корневого пакета.

### 6.4. Тяжёлые дампы данных вне git
Полные снапшоты OpenAlex, PubMed и многогигабайтные дампы онтологий в git не коммитятся (передаются путями в CLI `build`/`sync`). В git хранятся только компактные самодостаточные фикстуры `bench/corpora/` и `tests/fixtures/`, гарантирующие 100% работу Контура А без сети.

### 6.5. Зафиксированные отклонения Захода 0 (2026-12-05)

1. **human_sr_v1: 7 CC BY первичных текстов вместо 10–15.** Проверены четыре
   открытых обзора (PMC4861343 — 7/12, PMC7400909 — 6/14, PMC7705738 — 7/12,
   PMC5464580 — 1/15). Ограничение лицензионное, внешнее. Корпус хранит все 12
   строк человеческой истины и раздаёт только CC BY тексты; цель —
   `manifest.corpora.human_sr_v1.target_primaries`. Follow-up: при появлении
   обзора с 10+ CC BY первичными добавить его как `human_sr_v2`, не меняя v1.
2. **Recall конфликтного скана 9/32, а не 25/32.** 25/32 требовал словаря I7,
   применявшегося к базе в /tmp; в репозитории шага канонизации нет. Baseline
   зафиксирован в `manifest.corpora.conflict_v1.expect.recall`. Заход 1 меряет
   прирост от `extract_local_abbreviations` относительно 9/32.
3. **bench/audit всё ещё читает /tmp/lise-real** (`bench/audit/conftest.py`).
   В объём Захода 0 не входил. Follow-up: перевести conftest на
   `bench.corpora.loader` отдельным коммитом до закрытия Захода 1, иначе
   правило §2.5 («без /tmp») не выполняется для всего bench/.
4. **accept_v8 адресует claim-ы по (pmcid, префикс цитаты), а не по
   citation_token.** citation_token считается от paper_id, который
   пересборка назначает случайно, поэтому токен нестабилен между
   сборками; префикс цитаты стабилен и проверяется тем же кодом.
   Переход на токен возможен только вместе с детерминированными id
   (кандидат — отдельный инкремент Захода 1).

### 6.6. Зафиксированные отклонения Захода 1 (2026-12-06)

1. **Промпты не менялись, Контур Б не запускался.** `dosage` принимается
   компилятором и работает в резолвере, но промпт его не просит: включение
   фасета в `PROMPT_FACET_KEYS` меняет текст промпта и требует живого гейта
   N=5. Это работа Захода 4 вместе с двухслойным извлечением; до тех пор новые
   claim-ы не получают dosage от модели. Тест на дрейф промптов фиксирует
   версии 8b69546a1417 / 81c2cbbbbbec / 2ffb886252a2.
2. **`claim_index` хранит объявленный `outcome_class`,** а не класс,
   выведенный классификатором. Срез по индексу
   (`corpus_conflicts(..., outcome_class=...)`) поэтому не эквивалентен полному
   скану для claim-ов без класса; путь по умолчанию не менялся, вердикты не
   зависят от индекса.
3. **`human_sr_v1` не задействован резолвером** — в нём только тексты и
   таблица истины. Прирост аббревиатур измерен на golden_8 (тоже CC BY,
   офлайн); слепой тест на human_sr остаётся воротами Захода 4.
4. **`attach_context` не дедуплицируется:** у контекста нет естественного
   ключа, повторный вызов пишет новый узел. Дедупликация — отдельное решение
   Захода 2 вместе с `lise.packs`.
5. **Блоки индексируются только при `attach_paper` с `artifact_map`;** старые
   БД не бэкфиллятся, карт в БД нет.
6. **Тесты сгруппированы в три модуля вместо пяти** (`test_v8_substrate`,
   `test_domains`, `test_lexicon_abbrev`): покрытие то же, имена файлов из
   плана не совпадают; разносить по файлам ради названий не стали.

### 6.7. Зафиксированные решения Заходов 5–6 (2026-12-06)

1. **Статусборд синхронизирован.** Заходы 2–4 были закрыты раньше (отчёты и
   коммиты в §1/§7), но таблица §1 оставалась `pending`; при закрытии
   Заходов 5–6 статусы приведены к факту без переписывания истории.
2. **Фикстуры `lise-bio` лежат в пакете, а не в `tests/fixtures/`**
   (`src/lise_bio/data/fixtures/` + `SOURCES.json`). Так их использует и
   демо-стенд Захода 6; каждая запись — замороженный реальный ответ открытого
   API с upstream URL, релизом, sha256 и лицензией. `DbFact.record_uri`
   остаётся upstream-URI, артефакт адресуется `record_sha256`.
3. **Лицензии:** ChEMBL — CC-BY-SA-3.0; Ensembl нормализован в
   `Ensembl-No-Restriction` (это disclaimer, не SPDX). CHEMBL4096 — TP53, а
   не MDM4; функциональный 1390 нМ в панель селективности не включён.
4. **Детерминированные правила аудитора:** при нескольких концентрациях
   берётся максимум (worst-case); relation `>`/`<` не считается измеренной
   активностью; при отсутствии UniProt-фактов мишени off-target-правило
   пропускается; таргет-таксон сравнивается как int. Отчёт Захода 5 —
   `n=1` детерминированный сценарий, не оценка чувствительности.
5. **Раскладка `lise-web`:** бэкенд в `src/lise_web/` (не `backend/`, как в
   эскизе плана), фронтенд в `frontend/`, E2E в `frontend/e2e/`. HTTP/SSE
   контракт зафиксирован в
   [docs/notes/2026-12-06-z5-z6-implementation-contract.md](../notes/2026-12-06-z5-z6-implementation-contract.md).
6. **SSE-переподключение:** браузерный `EventSource` не умеет задавать
   `Last-Event-ID` на новом соединении, поэтому сервер принимает и
   `?last_event_id=`; терминальный `done` повторяется клиенту, который
   переподключился уже после него.
7. **Демо-стенд:** `--pace-ms` замедляет только demo-извлекатель, чтобы волны
   были наблюдаемы; reset удаляет только resolved workdir под cwd;
   mock- и real-E2E пишут скриншоты в разные каталоги.
8. **Split-manifest `conflict_v1`:** из `inputs_digest` исключены
   gitignored `*.prompt.md` (промпты перегенерируются из корпуса). Это
   исправило воспроизводимость Контура А из чистого клона: 76 входов,
   digest `9ca7e3fb…`; коммит `a886211`.
9. **Живой Контур Б не запускался:** промпты экстрактора/селектора в Заходах
   5–6 не менялись; Заход 6 проверяется детерминированным E2E на реальном
   демо-стенде, а не LLM-судьёй.
10. **Ревью Захода 6 (Hy4 clean backend + Mimo Pro) и исправления:**
   матрица была corpus-wide — теперь ограничена явным пулом рана
   (`RunRecord.paper_ids`); отмена рана могла подвесить teardown — `close()`
   committer'а больше не ждёт отменённого воркера, у приложения есть lifespan
   shutdown, который отменяет и дожидается задач; неизвестный `domain` отдаёт
   422, а не 500; прогон без подходящих claim'ов завершается `completed`
   с `falsification.available=false`, а не падает; добавлены краевые тесты
   (paper_ids caps, header injection, traversal, running-history, shutdown,
   SSE past-terminal).

---

### 6.8. Зафиксированные решения Захода 7 (2026-12-06)

1. **Промпт `v2` — отдельная версия, дефолт не тронут.** Дефолтный вызов
   `build_extraction_prompt` по-прежнему даёт `PROMPT_VERSION = "8b69546a1417"` и
   `SCHEMA_SHA256 = "81c2cbbbbbec"`; v2 включается только `domain != "biomed"` или
   `include_contexts=True`. Версии v2 хешируют шаблон вместе с каноническим `DomainPack`:
   biomed+contexts `753736e4392a`, molecular_biology `867a7ad5c841`,
   chemistry_materials `237b5f2c4ee8`, general_science `1d305f5b4dfb`. Правка
   JSON-пакета меняет версию промпта, а не дрейфует молча.
2. **Плохой рукав стоит рукава, а не статьи.** `compile_contexts_salvaging`
   отбрасывает рукав с недословной цитатой и называет причину; claim'ы этого
   рукава отвергаются как неизвестный рукав, claim'ы без рукава остаются. На
   живом прогоне 2 это стоило 53 claim'ов одной статьи вместо всей статьи.
   Строгая форма `compile_contexts` (все или ничего) остаётся для тестов и
   внешних вызовов.
3. **Контур Б выполнен на `deepseek/deepseek-v4.1-flash-1017`, а не на hy4-flash.**
   Два вызова `tencent/hy4-flash` на 39k-промпте вернули пустой `content` при
   `finish_reason=length` (281 с, `reasoning_effort="low"`) — то же поведение,
   что зафиксировано 29.11.2026. Квитанции golden_8 исторически записаны
   deepseek, поэтому шов измерен на нём; выбор назван в отчёте, а не подменён
   молча. N = 5, `median [min..max]`: claims 95 [47..115], contexts 25 [23..26],
   linked 39 [20..55], rejected 40 [20..73], failed 0 [0..0].
4. **`bench/audit` стал офлайн-набором.** `bench/corpora` получил вид
   `audit_bundle` с тремя корпусами (`audit_real`, `audit_hyd`,
   `audit_pool`): 8 JATS-статей golden_8 + статья-фикстура, S3-дверь через
   in-memory транспорт, каталог OpenAlex из трёх работ. Синтезированы только
   конверты S3/OpenAlex и таймстемпы; тексты, digest'ы, лицензионные гейты,
   отзывы и провенанс остаются продукту. Два числа в кейсах (`D29`) выводятся
   из манифеста вместо потерянного корпуса; остальные 29 кейсов не менялись.
   `pytest bench/audit -q` — 31 passed холодным и тёплым кэшем, 0 сетевых
   вызовов, `/tmp/lise-real` отсутствует.
5. **`WebServices.grounder` типизирован как `Any`.** `views.matrix_view`
   прокидывает его в `build_verdict_proofs`, но прямой импорт `lise_ontology` из
   `lise_web` появится в таблице слоёв только в Заходе 9 вместе с
   `lise-web serve`; AST-тест границ не расширялся раньше времени.
6. **`OntologyGrounder` читается из нескольких потоков.**
   `connect_ontology` открывает индекс с `check_same_thread=False`: один
   grounder делят threadpool FastAPI и `asyncio.to_thread` роя. Соединение
   остаётся read-only; тест — `packages/lise-ontology/tests/test_grounder.py`.
7. **Демо-стенд не привязывает claim'ы к рукавам.** В `demo_data/corpus.json`
   рукава описаны, но claim'ы их не называют, поэтому `context_id` в демо
   остаётся `null` — честное состояние, а не потеря привязки. Живой шов
   проверяется тестами `lise-swarm` и Контуром Б, а не подделкой демо-данных.
8. **Ревью Захода 7 (Mimo Pro) закрыло один блокирующий дефект.** Безымянный
   рукав больше не получает придуманное имя `arm_0` (это молча привязало бы
   claim, сославшийся на `arm_1`, к условиям второго рукава):
   `compile_contexts` отказывает «must name its arm», есть негативный тест.
   Заодно запинены четыре версии промпта v2 в оффлайн-воротах, добавлен
   socket-guard в `bench/audit`, `CONFLICT_VERDICTS` импортируется из
   `lise.resolve` вместо копии, а в отчёте Захода 7 назван commit квитанций.
9. **Порт `bench/audit` пришёл merge-коммитом** ветки
   `fix/audit-offline-corpora` (см. §7); остальное — этим коммитом.

---

### 6.9. Зафиксированные решения Захода 8 (2026-12-06)

1. **Год — обязательное поле `Paper`.** Кандидат без года и без `published_day`
   пропускается с причиной `no publication year`, а не получает выдуманный
   год: `Paper` валидирует 1500..2100, и подстановка «2000» была бы ложью в
   провенансе. Кандидат без идентификатора — так же (`no identifier`).
2. **Открытый полный текст читается только с диска.** `oa_body_uri` — имя
   файла в `--fulltext-root` (или локальный путь); сеть в мосте не
   используется. Это осознанно: контур А обязан работать без сети, а скачивание
   закрытых текстов запрещено контрактом; скачивание открытых — отдельный
   загрузчик озера, не материализатор.
3. **Непарсящийся файл — не полный текст.** Исключение парсера означает, что
   статья останется на уровне абстракта; это записано в докстринге
   `_fulltext`, а не скрыто от вызывающего.
4. **Память секций распространена на `section_zoom`.** Второй запуск по
   тому же пулу больше не перечитывает блок, у которого уже есть покрытие: это
   то же правило «никогда не читать дважды», что и для статей. Тест —
   `test_tier0_never_zooms_a_block_twice`.
5. **Ячейка таблицы JATS — уровень `table`, а не `full_text`.**
   `Tier3ZoomInExtractor` ставит `table` для kind, начинающегося с
   `table`; раньше `table-row` молча повышался до полного текста, что
   расходилось с четырьмя уровнями Захода 7.
6. **`LlmCache` открыт с `check_same_thread=False`.** Живой CLI делит
   один кэш между параллельными статьями волны, а `complete()` идёт через
   `asyncio.to_thread`. Каждый `put` — один autocommit-запрос, так что
   SQLite сам сериализует запись.
7. **Живой прогон Захода 8 не запускался.** Ворота 2 и 3 проверены
   детерминированными тестами с фейковым LLM-транспортом:
   `test_an_empty_corpus_is_materialized_from_the_lake_and_never_read_twice` и
   `test_the_run_command_drives_a_live_client_and_replays`. Контур Б не менялся:
   промпт и схема те же, что в Заходе 7, где он измерен.

---

### 6.10. Зафиксированные решения Захода 9 (2026-12-06)

1. **Живой транспорт поддерживает три источника из четырёх, и это названо.**
   `UniProt` (JSON как есть), `PDB` (RCSB entry, нормализованный в поля
   адаптера) и `ChEMBL` (molecule+activity+target) обслуживаются; `AlphaFold` и
   `Ensembl` отказывают с `ValidationError`, потому что их адаптеры читают
   поля, которых в upstream-payload нет (по-остаточный pLDDT-профиль, сшитая
   ортологическая пара с UniProt-последовательностями). Pass-through выдал бы
   факт, который адаптер не может прочитать. Фолбэк (фикстуры) покрывает такие
   CURIE; это записано в CONTRACT и в тесте `test_a_source_the_adapter_cannot_read_is_refused`.
2. **Регистр префикса CURIE — найденный межслойный дефект.** Ядро канонизирует
   префикс в верхний регистр (`UNIPROT:Q00987`), а адаптеры сравнивали его
   точно, поэтому шина никогда не признавала корпусный CURIE своим и молча
   возвращала пустой список фактов. Исправлено в трёх местах: сравнение
   (case-insensitive в `AdapterBase.claims` и `BioSource.claims`), приведение
   написания перед транспортом (`AdapterBase.canonical_curie`) и префиксные
   карты живого транспорта. Файлы фикстур и кэша названы в написании базы, и
   без третьего шага шина «работала» бы только на регистронезависимой ФС;
   тесты — `test_an_uppercase_corpus_curie_is_claimed` и
   `test_the_adapter_sends_its_canonical_prefix`.
3. **Транспорт кэширует конверт, а не ответ.** На диск пишется
   `cache_bytes(record)`, `fetch` возвращает байты конверта; подмена
   кэша отвергается целостностным дайджестом. Второй вызов — 0 HTTP-запросов,
   проверено тестом с транспортом, который падает при любом запросе.
4. **Аудит ограничен пулом рана.** `PreWetLabAuditor.audit(..., paper_ids=...)`
   фильтрует claim'ы и контексты по статьям; узлы-`entity` остаются для
   сопоставления подписей и сами флаг не поднимают. `DynamicBioProvider`
   передаёт **тот же** пул, из которого взяты CURIEs (явный пул + статьи
   claim'ов рана по `lineage`); пустой пул даёт пустой аудит, а не корпусный.
   Ревью Захода 9 поймало, что первый вариант передавал только явный
   `paper_ids`, и на живой серверной схеме (пул из озера) это был корпусный
   аудит.
5. **`lise_web` стал корнем композиции по факту, а не по названию.**
   Таблица слоёв разрешает `lise_ontology` и `lise_lake`, а
   `packages/lise-web/pyproject.toml` объявляет их workspace-зависимостями;
   два синтетических теста границ переписаны под новое правило (обратный
   импорт `lise_lake → lise_web` по-прежнему запрещён).
6. **Живой `lise-web serve` не запускался с сетью.** Ворота 3 проверены
   TestClient'ом над временными `corpus.db + lake.db + ontology.db` с
   фикстурным bio-транспортом: запрос проходит от пула до матрицы, контекстов
   и `BioSnapshot` с фактами. Живой HTTP-маршрут транспорта проверен
   фейковым `HttpClient` (без сокета), как и требует Контур А.

---

### 6.11. Зафиксированные решения Захода 10 (2026-12-06)

1. **Zoom — фоновая задача, а не синхронный запрос.** Живой LLM на блоке
   может отвечать минуты, поэтому `POST /zoom` отдаёт 202 и делает работу
   в задаче реестра; клиент опрашивает `/matrix` до изменения числа пар,
   потому что SSE-поток рана к этому моменту уже закрыт (ран завершён) и кадр
   `section_zoom` не может быть единственным сигналом. Тест API ждёт
   появления табличного уровня, а не фиксированного времени.
2. **Клик по паре с табличным claim открывает табличную сторону.** Иначе
   «добрать факт» приводил бы читателя к соседнему утверждению, а не к тому
   блоку, который он только что запросил.
3. **Демо-стенд индексирует один табличный блок.** Иначе Zoom-In на демо
   находил бы пусто: артефакты демо прикреплялись без `OffsetMap`. Блок —
   существующее предложение статьи (`demo-mdm2-human-b`), а demo-экстрактор
   на zoom-промпте цитирует именно его; данные не выдуманы.
4. **Контраст расширен, а не только перепроверен.** В `contrast-check.mjs`
   добавлены пары для новых бейджей (`faint`/`support`/`refute`/`neutral` на
   `surface-2`); все пары ≥ 4.5:1 в обеих темах.
5. **Vision-ревью скриншотов — отдельный субагент на vision-модели**
   (правило AGENTS.md): основная модель изображения не читает. Выводы ревью
   записаны в отчёте/коммите; найденные дефекты перечислены ниже.
6. **E2E не ходит по внешним ссылкам.** Проверяются только `href` и
   `rel="noopener noreferrer"`; консоль и 5xx остаются пустыми в обоих
   режимах.

---

8. **Обогащение — только для неизвестных корпусу кандидатов.** `_resolve_pool`
   передаёт материализатору только те работы, которых корпус ещё не знает:
   известная статья без артефакта остаётся `excluded_no_artifact` и не
   получает абстракт из озера задним числом. Это осознанно (повторный прогон
   не переписывает корпус), но названо здесь, потому что CONTRACT говорит
   «создаёт/обогащает».
9. **Отказы материализатора идут отдельными стадиями PRISMA.**
   `excluded_no_identifier`, `excluded_no_year` и `excluded_license`
   добавлены в `PRISMA_STAGES`; движок маппит причину в стадию явной
   таблицей, а не поиском подстроки. Лицензия и год проверяются **до** ветки
   уже известной статьи: иначе закрытая работа с известным DOI стала бы
   цитируемым текстом через обогащение.

---

### 6.12. Зафиксированные решения Захода 11 (2026-12-06)

1. **Локальный first — выбранный путь.** Docker + `/data` + локальный ключ; хостинг, аккаунты и multi-user в заход не входят. Причина: провенанс, лицензии и приватность проще сохранить, когда данные не покидают машину учёного. Развилка «локальный/хостинг» закрыта явно, а не отложена.
2. **Сальваж отбракованного рукава отклонён.** Оба ревью (hy4 и mimo) независимо назвали `context_id=None` ослаблением провенанса: claim получает условия, которых нет в проверенной цитате. Измеренный выигрыш — +1 claim сейчас и +6 после нормализации фасетов — не стоит инварианта. Вместо этого: счётчик `refused_arm_claim_refs` (10 claim'ов на 5 рукавов в 3 прогонах), подсказка в промпте цитировать рукав дословно, опциональный детерминированный retry только для цитаты рукава.
3. **Нормализация плоских фасетов принята, но наблюдаема.** Правка идёт до `_compile_claim` и создаёт `facets`; `_CLAIM_KEYS` не расширяется. Только при отсутствии `facets`; `facets` + плоские ключи — вложенные побеждают, расхождение значений — `RejectedClaim("facet value conflict")`. Каждый сальваж считается (`normalized_facets`), иначе форма ответа теряет наблюдаемость. Промпт не меняется; Контур Б N=5 проверяет новый компилятор на тех же статьях.
4. **Счётчик `rejected` разделяется — это корневая причина ошибки в отчёте.** `live_extract_v2.py:250` и `harvesting.py:116` складывают отказы claim'ов и рукавов; отчёт прочитал сумму как «73 claim'а». После 11.A `claims_rejected` и `arms_refused` живут отдельно в квитанции, `HarvestReport` и манифесте; старые квитанции пересчитываются `--replay-receipts`.
5. **Офлайн-гейт обязан видеть реальные режимы отказа.** `_synth_answer` всегда даёт вложенные `facets` и цитирует первую строку промпта, поэтому 167 плоских + 17 facet-shape + 7 длинных отказов были недостижимы. В 11.A добавляются фикстуры «плоский ответ», «парафраз цитаты», `comparator` в фасетах, значение > 200, чужой рукав — каждая с ожидаемым исходом, плюс replay-тест закоммиченных квитанций.
6. **PDF — только через внешний парсер.** GROBID/Docling, без встроенного OCR: продукт принимает структурный вывод и строит `OffsetMap`. Пустой или битый парс — отказ с причиной, а не «статья без текста». BibTeX-импорт — метаданные + подхват PDF по DOI/имени.
7. **Ответ детерминированный.** Экран «Ответ» собирается шаблоном из `VerdictProof`, `delta.summary`, PRISMA, фальсификации и BioSnapshot; каждое предложение прослеживается к claim'у или числу. LLM-синтез — отдельный заход после пилота, с обязательными цитатами и измерением галлюцинаций.
8. **Docker — основной путь доставки, PyPI — вторичный.** `docker run` с `/data` и healthcheck — то, что можно дать учёному; `uvx`/wheel — для тех, кто уже в Python. Образ и паки воспроизводимы: digest в `docs/PACKS.md`.
9. **Схема v9.** `claim_feedback` — новая таблица; миграция идемпотентна, старые БД открываются. Если фидбек удастся хранить в аудите без индексируемой таблицы — версия не поднимается, но запрос «покажи плохие claim'ы» обязан быть дешёвым.
10. **Ревью-протокол захода.** 11.A и 11.C ревьюятся обоими внешними ревьюерами; пункт закрывается либо кодом/тестом, либо записью здесь с причиной. «Согласен» без диффа не закрывает пункт.
11. **Цены и ETA нет.** UI показывает только живой расход токенов (`prompt`/`completion`/`calls`) и финальный `spend` манифеста; стоимость, биллинг и оценки времени в заход не входят.
12. **Лишний верхний ключ ответа не роняет волну.** Ревью 11.A (mimo) нашло фатальную ветку: `ValidationError` на незнакомый ключ провайдера убивал весь прогон и replay-гейт. Решение: всё вне запрошенной формы (`entities`, `mentions`, `contexts` без запроса и любые чужие ключи) идёт в `dropped_response_keys` + аудит, а claim'ы статьи сохраняются; форма ответа остаётся наблюдаемой через `flat_shape_claims`.
13. **Счётчик `entities` — по дельте узлов.** `attach_entity` мержит по CURIE, поэтому два алиаса одного термина — один узел; счётчик считается как дельта `corpus.count(kind="entity")`, а не по именам до записи.
14. **Подсказка промпта про рукав отложена.** Пункт A7 «цитируй рукав дословно» меняет `PROMPT_VERSION` и требует отдельного Контура Б; в 11.A работают `refused_arm_claim_refs` и аудит, промпт не тронут.
15. **История живёт в БД, результат — лениво.** При старте `lifespan` вызывает `RunRegistry.hydrate(200)`: только манифесты `corpus_runs`, без матриц и proofs. Матрица, PRISMA и spend старого рана поднимаются первым чтением через `ResearchSwarm.replay` — тот же комплиятор и та же проверка дайджеста, что у CLI. Несовпадение `manifest_sha256` — это `status="failed"`, `error="manifest_mismatch"`, а не «replay вроде прошёл». Идентификатор в истории после рестарта — swarm run id; живой ран доступен по обоим id через алиас, иначе старая ссылка умирала бы после перезапуска.
16. **Отмена — это статус, а не обрыв потока.** `DELETE /api/runs/{id}` отменяет задачу и зум, ждёт не дольше 2 с и ставит `cancelled`; манифест не пишется, поэтому финальный `spend` пуст, а уже потраченные токены остаются видимыми в `spend_live`. Текущий HTTP-запрос модели дописывает результат (поток нельзя прервать извне), новых вызовов после отмены не начинается. Поток получает терминальный кадр `done` со `status="cancelled"`.
17. **Скоуп экспорта — ран, а не тема.** `export_pack(..., run_id=...)` берёт сущности по `lineage.run_id` и добавляет статьи пула (`paper_ids`), поэтому claim соседнего рана той же web-сессии не утекает, а статья без выживших claim'ов остаётся в библиографии. Тема для экспорта больше не нужна: `/api/runs/{id}/bibtex|pack` видны всегда; topic-эндпоинты сохранены для старых клиентов.
18. **Usage-кадры несут инкременты.** Роевой `SpendLedger(on_call=...)` превращает каждый записанный вызов в `SwarmEvent("usage")` с дельтой токенов и одним вызовом; реестр суммирует их и отдаёт накопленный итог в кадре `usage` и в `spend_live`. Так follow-up зум, у которого свой ledger, добавляется к тому же счётчику без знания о прошлом расходе. Инвариант: у рана без зума последний кадр и `spend_live` равны финальному `spend` манифеста.
19. **Статус зума — серверный.** `zoom_status: idle|running|failed` выставляется до ответа 202; клиент опрашивает summary, а не матрицу, и при `failed` показывает ошибку, оставляя прежнюю матрицу (пять `null`-ответов статуса — тоже ошибка). Так «старая матрица» больше не выдаётся за новую, а падение зума видно без чтения логов.
20. **Гидратация проверяет манифесты, контент гейтится.** Ревью 11.B показало: ленивый replay вызывался только из `summary()`, поэтому `/matrix` и экспорт отдавали контент испорченного манифеста, а список показывал его `completed`. Теперь `hydrate` проверяет формат и дайджест каждого манифеста (без полного replay), а все контентные эндпоинты идут через `_content_run` и отвечают 409 на непроверяемый манифест; объясняет состояние только `summary`. Web-id — идентификатор сессии: после рестарта ран открывается по swarm-id, старый web-id даёт 404 (граница названа). Отменённый/упавший ран получает `swarm_run_id` из первого события роя, иначе его экспорт терял собственную линию.
21. **Ошибка провода — код и подсказка, текста исключения нет.** `TransportError` классифицируется по причине (401/403 → `missing_key`, 429 → `rate_limited`, сеть/таймаут → `upstream_timeout`); пул без кандидатов — `EmptyPoolError` → `empty_pool` (ран падает, а не отдаёт пустую матрицу); отсутствие полных текстов — предупреждение `no_fulltext` завершённого рана. `GET /api/health?deep=1` проверяет БД, артефакты, dist, ключ и озеро, всегда отвечая 200 со статусами.

22. **CI — по стандарту `newproj agent`, один гейт локально и в CI.** Введён `make check` (`scripts/check.sh`): lock, ruff/format, mypy src+5 пакетов, pytest workspace, `bench/audit`, `--offline-verify`, `--replay-receipts`, фронтенд tsc/build/contrast, `detect-secrets` по закоммиченному baseline, `bandit`, `pip-audit`, `git diff --check`. Тот же скрипт вызывает job `check`, поэтому локальный и удалённый гейты не расходятся; `make fast` — цикл перед коммитом (git-хук `pre-commit`), `pre-push` — `check`. Действия в Actions запинены по SHA, `permissions: contents: read` по умолчанию, `persist-credentials: false`, concurrency group; секреты только из env/секрета репозитория, ключ модели никогда не попадает в логи, README или образ; релиз публикуется с checksums и SBOM. Офлайн-режим `SKIP_NETWORK=1` пропускает только `pip-audit` с явным сообщением, остальные шаги не ослабляются.
23. **Open-source поверхность — часть продукта.** README (бейджи, 30-секундный старт, гарантии провенанса), SECURITY (private advisory, scope), CONTRIBUTING (`make check`, conventional commits), Contributor Covenant 2.1, SUPPORT, CITATION.cff, CHANGELOG keep-a-changelog, CODEOWNERS, issue forms и PR template, release-note categories, dependabot для uv/npm/actions — по лучшим практикам, а не «когда-нибудь». Docker smoke и live-smoke остаются блокерами релиза; при отсутствии Docker-демона это внешний блокер с готовой командой и записью, а не пропуск ворот.

---
## 7. Журнал исполнения заходов

| дата | заход | контур | что сделано / измерено | команда | результат | commit |
|---|---|---|---|---|---|---|
| 2026-12-05 | — | А | Утверждена спецификация в `docs/specs/` и мастер-план `Заход 0 → 6` с двухконтурными воротами | `UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q` | спека + roadmap готовы; база 1318 passed | — |
| 2026-12-05 | 0 | А | Старт захода: проверены факты (SCHEMA_VERSION=7, 1318 collected, HEAD 68f4017) | `uv run pytest tests -q --collect-only` | 1318 collected | 68f4017 |
| 2026-12-05 | 0 | А | Архив 52 отчётов, INDEX, TEMPLATE, notes/, loader корпусов, генератор SCORECARD, accept_v8 без uuid4 | `git mv` + `uv run python -m bench.corpora.loader --check all` | 52 файла; 3 корпуса exit 0; 0 сетевых вызовов | этот коммит |
| 2026-12-05 | 0 | А | golden_8 пересобран офлайн | `loader --check all --cache .bench-cache/gate` | 8 статей, 35/35 цитат | этот коммит |
| 2026-12-05 | 0 | А | conflict_v1 пересобран офлайн | `loader ...` + `bench/conflict/check.py` | 49 статей / 805 claim-ов / 603 mentions; recall 9/32; 354 synthetic offsets | этот коммит |
| 2026-12-05 | 0 | А | human_sr_v1 пересобран офлайн | `loader ...` | 12 строк истины, 7 CC BY первичных текстов (цель 10–15, см. §6.5) | этот коммит |
| 2026-12-05 | 0 | А | SCORECARD генерируется из квитанций | `uv run python bench/build_scorecard.py --check` | ok, 18 строк | этот коммит |
| 2026-12-05 | 0 | А | Правки по ревью mimo: baseline 9/32 в SCORECARD, валидация кэша корпусов, негативные тесты | `loader --check all`, `build_scorecard.py --check`, `pytest tests -q` | 19 строк; кэш сверяется по входам и счётчикам; 1329 passed | этот коммит |
| 2026-12-05 | 0 | А | Контур А после захода | `ruff check`, `ruff format --check`, `mypy src`, `pytest tests/ -q` | 1326 passed in 11.64s; ruff/mypy чисто | этот коммит |
| 2026-12-06 | 1 | А | Старт: факты (SCHEMA_VERSION=7, 1329 passed, HEAD 2e5ca86) | `uv run pytest tests -q --collect-only` | 1329 collected | 2e5ca86 |
| 2026-12-06 | 1 | А | Схема v8: миграция, claim_index, paper_coverage, paper_blocks_fts, corpus_meta, domain у топиков | `loader --check conflict_v1` | бэкфилл и триггеры проверены тестами | этот коммит |
| 2026-12-06 | 1 | А | DomainPack (4 профиля), StudyContext, dosage-фасет, Шварц–Хёрст, claimcheck split | `pytest tests/test_v8_substrate.py tests/test_domains.py tests/test_lexicon_abbrev.py` | 25 новых тестов | этот коммит |
| 2026-12-06 | 1 | А | Перф кластера на 50 000 claim-ов | `bench/platform/conflict_scale.py --claims 50000 --runs 5` | median 11.0 мс [10.2..11.4], порог 200 мс | этот коммит |
| 2026-12-06 | 1 | А | Качество на conflict_v1 и прирост аббревиатур | `bench/conflict/check.py`, `bench/platform/abbrev_gain.py` | recall 9/32 (без деградации); 8 статей / 116 определений / 10 раскрытых | этот коммит |
| 2026-12-06 | 1 | А | Контур А | `ruff`, `format`, `mypy`, `pytest` | 1358 passed in 17.50s | этот коммит |
| 2026-12-06 | 2 | А | Закрытие Захода 2: packs + ontology + AST-границы; ворота перепроверены при синхронизации статусборда | `pytest packages/lise-ontology/tests -q`; `pytest tests/test_architecture_boundaries.py -q` | 20 passed; AST-границы зелёные; pack round-trip с проверкой цитат (см. CONTRACT §Заход 2) | b3ab51a |
| 2026-12-06 | 3 | А | Закрытие Захода 3: lake store/retriever/parsers | `pytest packages/lise-lake/tests -q`; `python bench/platform/lake_bench.py --works 100000` | 46 passed; гейт `< 200 мс` на 100k (отчёт Захода 3) | cd481f7 |
| 2026-12-06 | 4 | А | Закрытие Захода 4: swarm, PRISMA, replay, human_sr | `pytest packages/lise-swarm/tests -q`; `pytest tests -q` | 29 package-тестов; 1495 passed на закрытии; human_sr_v1 recall 7/7 по текстам | 01428f7 |
| 2026-12-06 | 5 | А | Старт: scaffold workspace + contract note; реализация bus/adapters/auditor; ревью Hy4+Mimo, fix pass | `pytest packages/lise-bio/tests -q`; combined workspace gate | 122 passed; сценарий 6 DbFact / 2 флага (high off-target MDM4 + medium domain divergence); 0 сетевых вызовов | 712596c |
| 2026-12-06 | 5 | А | Контур А после ревью (combined) | `pytest tests packages/lise-ontology/tests packages/lise-lake/tests packages/lise-swarm/tests packages/lise-bio/tests packages/lise-web/tests -q` | 1687 passed; arch 10 passed | b0e72d0 |
| 2026-12-06 | 6 | А | Бэкенд FastAPI REST/SSE + read models + демо-стенд; фронтенд React+TS; real/mock E2E | `pytest packages/lise-web/tests -q`; `npm run test:e2e`; `LISE_E2E_MOCKS=1 npm run test:e2e` | 76 backend-тестов; real E2E 1 passed/2 skipped; mock 3 passed; console/5xx пусты; 5 стресс-прогонов без teardown-зависаний | этот коммит |
| 2026-12-06 | 6 | А | Живой демо-стенд и краевые случаи | `uv run lise-web demo --port 8799`; curl/Playwright | 8 статей → 5 пар (4 contradiction + 1 conditional), 6 DbFact, 2 флага, PRISMA 8/2/6/6/6; 400/404/409 на битых входах; SSE replay done; CORS/loopback; vision accept | 000df22 |
| 2026-12-06 | — | А | Полный технический и vision-аудит Заходов 0–6; спроектирована Фаза II (`Заходы 7 → 10`: Live Mode, LakeMaterializer, HttpBioTransport, прогрессивный UX и Zoom-In) | `pytest` workspace + `tsc` + `contrast-check` + `build_scorecard --check` | 1697 passed, scorecard ok (19 rows), 38/38 контраст ok; план Заходов 7–10 добавлен | — |
| 2026-12-06 | 7 | А | Старт: факты (SCHEMA_VERSION=8, 1697 collected, HEAD 207448e) | `uv run pytest tests -q --collect-only` | 1697 collected | 207448e |
| 2026-12-06 | 7 | А | `bench/audit` переведён с `/tmp/lise-real` на `ensure_corpus`; вид `audit_bundle` с тремя офлайн-корпусами; 2 числа кейса D29 выведены из манифеста | `uv run python -m pytest bench/audit -q` (холодный кэш) | 31 passed in 16.30s, 0 сетевых вызовов | merge `fix/audit-offline-corpora` |
| 2026-12-06 | 7 | А | Промпт v2 из `DomainPack` (dosage, effect_metric, contexts), привязка claim к рукаву, salvage рукавов; четыре уровня доказательности в вебе, `grounder` в `VerdictProof`; пул рана в `_analyse`/`_falsify` | `pytest tests/ packages/*/tests -q` | 1720 passed; ruff/mypy чисто | этот коммит |
| 2026-12-06 | 7 | Б | Живой Контур Б на golden_8, N=5, свежий клиент без кэша на прогон; квитанции в `bench/platform/receipts/2026-12-06-extract-v2/` | `live_extract_v2.py --live --runs 5 --model deepseek/deepseek-v4.1-flash-1017` | claims 95 [47..115]; contexts 25 [23..26]; linked 39 [20..55]; rejected 40 [20..73]; failed 0 [0..0] | этот коммит |
| 2026-12-06 | 7 | А | Оффлайн-ворота версий промпта на 4 пакетах + дефолт не тронут | `live_extract_v2.py --offline-verify` | ok, 8 papers, 4 packs; `8b69546a1417/81c2cbbbbbec` на дефолте | этот коммит |
| 2026-12-06 | 8 | А | Старт: факты (1744 collected после Захода 7, HEAD 7466d27) | `uv run pytest tests -q --collect-only` | 1744 collected | 7466d27 |
| 2026-12-06 | 8 | А | `QueryEmbedder`: `HashedQueryEmbedder` и `HttpQueryEmbedder`; `LakeRetriever` считает `query_vector` сам | `pytest packages/lise-lake/tests -q` | 56 passed (10 новых) | этот коммит |
| 2026-12-06 | 8 | А | `LakeMaterializer`: абстракт/полный текст/лицензия/отзыв, идемпотентность | `pytest packages/lise-swarm/tests/test_materializer.py -q` | 8 passed | этот коммит |
| 2026-12-06 | 8 | А | Пустая БД + озеро 50 работ → 48 бумаг; второй прогон 0 вызовов; Zoom-In по материализованным текстам и память секций | `pytest packages/lise-swarm/tests/test_engine.py -q` | 48 papers; 44 abstract + 4 deep read; zoom claim с уровнем `table` | этот коммит |
| 2026-12-06 | 8 | А | Боевой CLI с живым клиентом, `LlmCache` и `OntologyGrounder` + replay | `pytest packages/lise-swarm/tests/test_swarm_cli.py -q` | 4 passed; манифест и replay совпадают | этот коммит |
| 2026-12-06 | 8 | А | Контур А после захода | `ruff/mypy/pytest workspace` | 1744 passed; ruff/format/mypy чисто | этот коммит |
| 2026-12-06 | 9 | А | Старт: факты (1744 collected, HEAD c9e18cd) | `uv run pytest tests -q --collect-only` | 1744 collected | c9e18cd |
| 2026-12-06 | 9 | А | `CachedHttpBioTransport`: конверт, диск-кэш, белый список хостов, отказ чужого CURIE и неподдержанных источников | `pytest packages/lise-bio/tests/test_live_transport.py -q` | 8 passed; второй вызов 0 запросов | этот коммит |
| 2026-12-06 | 9 | А | Найден и исправлен межслойный дефект: регистр префикса CURIE в `AdapterBase.claims`/`BioSource.claims`; аудит scoped по `paper_ids` | `pytest packages/lise-bio/tests -q` | 131 passed | этот коммит |
| 2026-12-06 | 9 | А | `DynamicBioProvider` (CURIE рана, skipped-статус), `BioSnapshot.skipped`, разделение CLI на `demo`/`serve`, таблица слоёв и pyproject | `pytest packages/lise-web/tests -q` | 81 passed | этот коммит |
| 2026-12-06 | 9 | А | `lise-web serve` через TestClient над corpus.db+lake.db+ontology.db: матрица, контексты, BioSnapshot с фактами | `pytest packages/lise-web/tests/test_serve_cli.py -q` | 3 passed; `UNIPROT:Q00987` обогащён, facts непусты | этот коммит |
| 2026-12-06 | 9 | А | Контур А после захода | `ruff/format/mypy/pytest workspace` | 1756 passed; ruff/format/mypy чисто | этот коммит |
| 2026-12-06 | 10 | А | Старт: факты (1756 collected, HEAD e6b3216) | `uv run pytest tests -q --collect-only` | 1756 collected | e6b3216 |
| 2026-12-06 | 10 | А | `POST /api/runs/{id}/zoom`: валидация, 202, фоновая задача, SSE-кадр `section_zoom`, запись покрытия | `pytest packages/lise-web/tests/test_zoom.py packages/lise-swarm/tests/test_engine.py -q` | 3 + 17 passed; табличный claim и повторный zoom без чтения | этот коммит |
| 2026-12-06 | 10 | А | Wave 1 рендерится сразу (плашка Wave 2), DEMO-блок для zoom, PRISMA-фильтр, 4 бейджа, ссылки и копирование | `npx tsc --noEmit; npm run build; node scripts/contrast-check.mjs` | tsc/build ok; contrast all pairs >= 4.5:1 | этот коммит |
| 2026-12-06 | 10 | А | E2E: real (1 passed, 2 mock-only skipped) и mock (3 passed); консоль и 5xx пусты | `npm run test:e2e; LISE_E2E_MOCKS=1 npm run test:e2e` | real 5.3s / mock 5.1s | этот коммит |
| 2026-12-06 | 10 | А | Vision-ревью скриншотов real/mock (vision-субагент): дублирование уровня риска, разрывы CURIE, сырые причины PRISMA, бледная кнопка — исправлены; повторное ревью подтвердило, отдельно найден перенос года в PRISMA и исправлен | `read_image по 6 снимкам, два прохода` | второй проход: CURIE переносятся после ':', причин на английском нет, уровень риска назван один раз | этот коммит |
| 2026-12-06 | 7 | А | Ревью Захода 7 (Mimo Pro): закрыт блокирующий дефект безымянного рукава, запинены 4 версии промпта v2, socket-guard в `bench/audit`, `CONFLICT_VERDICTS` из `lise.resolve`, sha в отчёте | `pytest workspace + bench/audit + live_extract_v2 --offline-verify` | 1763 passed; audit 31; offline-verify ok | следующий коммит |
| 2026-12-06 | 8 | А | Ревью Захода 8 (Mimo Pro): закрыт обход лицензии на пути обогащения, убран подставной год, отказы материализатора получили стадии `excluded_no_identifier/no_year/license`, счётчики обогащения честные; добавлены негативные тесты | `pytest packages/lise-swarm/tests -q` | 63 passed; gate-2 lake: 2 retracted + 3 refused залогированы | следующий коммит |
| 2026-12-06 | 9 | А | Ревью Захода 9 (Mimo Pro): аудит получил весь пул рана, канонизация написания CURIE до транспорта, фолбэк только для `UnsupportedSourceError`, честные release/upstream digest, тесты на чужой CURIE/запрещённый хост; `complete_run` вынесен в helpers (конфликт conftest) | `pytest packages/lise-bio/tests packages/lise-web/tests tests/test_architecture_boundaries.py -q` | 225+ passed; новые негативные тесты | следующий коммит |
| 2026-12-06 | 7–10 | А | Финальный smoke всех ворот на финальном дереве после ревью (Контур А + audit + scorecard + offline v2 + фронтенд + E2E) | `ruff/format/mypy/pytest; bench/audit; build_scorecard --check; live_extract_v2 --offline-verify; tsc; build; contrast; test:e2e` | 1775 passed; audit 31; scorecard ok (19); offline ok (8 papers, 4 packs); tsc/build ok; all pairs >= 4.5:1; real E2E 1 passed (2 mock-only skipped), mock 3 passed | этот коммит |
| 2026-12-06 | 11 | — | План захода: верификация 7–10 + ревью hy4/mimo; 5 стадий, DoD, решения по фасетам/рукаву/Docker | `git diff --check` | 19 дефектов (D1–D19), 5 стадий, DoD §4; план и роадмап согласованы | этот коммит |
| 2026-12-06 | 11 | А | 11.A: нормализация плоских фасетов до `_compile_claim`, раздельные счётчики claim/рукав, replay-гейт квитанций, `attach_run_entities` + `extract_mentions`, офлайн-фикстуры отказов, фикс §3.3/§5 отчёта Захода 7 | `pytest workspace; bench/audit; --offline-verify; --replay-receipts --assert-baseline` | 1794 passed; audit 31; replay: 599 accepted, 47 claim-отказов, 154 normalized, 167 flat shape, причины 16/1/10/10/10 = 47 | e0bad96 |
| 2026-12-06 | 11 | А | Robustness: сетевой таймаут LLM ретраится как 5xx (иначе живой прогон терял статью); `LlmCache` стал потокобезопасным (InterfaceError в threadpool) | `pytest tests/test_llm.py`; workspace | 51 passed; 1795 passed | 60c19df, 485a3d6 |
| 2026-12-06 | 11 | Б | Живой Контур Б v3, новый компилятор: 5×8, квитанции и отчёт; находки живого прогона — таймаут LLM и потокобезопасность кэша | `live_extract_v2.py --live --runs 5`; `pytest tests/test_llm.py` | claims 125 [112..129], failed 0; отчёт `2026-12-06-z11-extract-v3.md` | 155cc7e |
| 2026-12-06 | 11 | А | Правки по ревью mimo: лишний ключ ответа больше не роняет волну (drop+audit, тесты), `entities` по дельте узлов + тест алиасов одного CURIE, BioDB-гейт на свежей БД без seed, `flat_shape_claims` и `rejected` в живой сводке, контракт и отчёт выровнены | `pytest workspace; bench/audit; replay; tsc` | 1799 passed; audit 31; дельта-ревью 8/10, 11.A закрыт | этот коммит |
| 2026-12-06 | 11 | Б | 11.B: гидратация истории из `corpus_runs` + ленивый `swarm.replay` (mismatch digest = `failed`/`manifest_mismatch`), алиас `swarm_id → web_id`, `DELETE /api/runs/{id}` с отменой зума и сохранением токенов, `zoom_status`/`zoom_error`, run-scoped `/api/runs/{id}/bibtex|pack` (скоуп `lineage.run_id` + пул), `usage`-кадры и `spend_live`, таксономия ошибок и `GET /api/health?deep=1` | `pytest packages/lise-web/tests packages/lise-swarm/tests -q` | 184 passed (116 web + 68 swarm); новые тесты: restart/lazy replay, cancel ≤2 с и 0 новых вызовов, usage монотонен и равен `spend`, run-scoped экспорт + `verify_pack`/`import_pack`, изоляция пака от соседнего рана, zoom idle/running/failed, deep-health, коды 401/403/429/timeout/empty_pool | этот коммит |
| 2026-12-06 | 11 | Б | 11.B фронтенд: кнопка «Остановить запуск», живой счётчик «Токены сейчас» по usage-кадрам, run-scoped ссылки экспорта, баннер ошибки зума и отсутствующего ключа, фаза `cancelled`, обновление истории после завершения | `npx tsc --noEmit`; `npm run build`; `node scripts/contrast-check.mjs` | tsc/build ok; contrast all pairs ≥ 4.5:1; mock-only E2E на стоп, счётчик и провалившийся зум | этот коммит |
| 2026-12-06 | 11 | Б | 11.B E2E: real-стенд проверяет живой счётчик во время рана, run-scoped BibTeX/pack по HTTP, равенство `spend_live` и `spend` до зума; mock-режим — стоп, счётчик, экспорт, ошибка зума | `npm run test:e2e`; `LISE_E2E_MOCKS=1 npm run test:e2e` | real 1 passed (5 mock-only skipped) 5.3 s; mock 6 passed; консоль и 5xx пусты | этот коммит |
| 2026-12-06 | 11 | А | 11.F (основа): один локальный гейт `make check` = CI по стандарту `newproj agent` — lock, ruff/format, mypy core+5 пакетов, pytest с coverage floor 90, quickstart, bench/audit, офлайн/replay-гейты, bandit, pip-audit, detect-secrets baseline, tsc/build/contrast, E2E mock+real; хуки pre-commit/pre-push; GitHub Actions (check / test-matrix 3.11–3.12 / frontend / package wheels), CodeQL, dependency-review, Scorecard, dependabot; README/SECURITY/CONTRIBUTING/SUPPORT/CITATION/CHANGELOG/CODEOWNERS, issue forms и PR template; из репозитория удалены чужие клоны (4.3 ГБ), устаревшие worktree (993 МБ) и локальные черновики, историческая спека v0.11 ушла в `docs/archive`; `examples/quickstart.py` починен и гоняется в гейте | `make check`; `make fast`; `uv build --all-packages` + smoke-install | ALL CHECKS PASSED: 1852 passed, coverage 90.17%, bandit 0, pip-audit 0, detect-secrets hook ok, E2E real 1 + mock 10; wheels устанавливаются в чистый venv, `lise 0.18.0` | этот коммит |
| 2026-12-06 | 11 | Б | 11.B дельта-ревью (7/10, чекпойнты закрыты): доказаны три пробела — тест на вычистку алиасов при вытеснении, e2e на 204-гонку остановки, e2e на данные failed-рана, e2e на устаревший poll зума (медленный status-ответ); каждый тест проверен мутацией; добавлен тест «падение после волн» — пак failed-рана несёт свои claim'ы | `pytest workspace`; `bench/audit`; ruff/format/mypy; `tsc`; `build`; `contrast`; mock/real E2E | 1852 passed; audit 31; mock E2E 10 passed, real 1 passed; 4 мутации дают падение соответствующего теста | этот коммит |
| 2026-12-06 | 11 | Б | 11.B после ревью (три зоны, mimo max): проверка манифестов при гидратации + 409 на контент непроверяемого рана; `swarm_run_id` из первого события роя (экспорт отменённого/упавшего рана сохраняет линию); фиксированные `reason_code` вместо текста исключения в фальсификации; `zoom_status="cancelled"` и `stopped` в ответе DELETE; вычистка алиасов при вытеснении; live-токены в «Токенах» для отменённого рана; фаза из ответа DELETE, а не из факта 2xx; failed-ран грузит пул/PRISMA/экспорт; generation-проверка в pollZoom | `pytest workspace`; `bench/audit`; `tsc`; `contrast`; `npm run test:e2e`; `LISE_E2E_MOCKS=1 npm run test:e2e` | 1850 passed; audit 31; mock E2E 7 passed (добавлен reconnect 503→replay, жёсткие проверки зума и DELETE); real E2E 1 passed; ruff/format/mypy чисто | этот коммит |
| 2026-12-06 | 11 | А | 11.B Контур А: workspace + audit + офлайн/replay-гейты | `ruff check/format`; `mypy src+5 пакетов`; `pytest workspace`; `pytest bench/audit`; `live_extract_v2 --offline-verify`; `--replay-receipts --assert-baseline` | 1829 passed; audit 31; ruff/format/mypy чисто; offline-verify ok; replay exit 0 | этот коммит |

---

## 8. Чеклист самопроверки диффа перед закрытием любого захода

Перед коммитом захода исполнитель обязан проверить и получить ответ **«да»** на все 6 вопросов:

1. Каждая изменённая строка прослеживается строго к задачам текущего захода (нет попутного рефакторинга соседних модулей)?
2. Ни один существующий тест не удалён, не ослаблен и не обёрнут в `skip/xfail`?
3. Каждое новое правило валидации или отказа покрыто негативным тестом, который гарантированно падает при отключении проверки?
4. Все пути в тестах и бенчмарках работают без ручных файлов в `/tmp` и без хардкода случайных `uuid4`?
5. Все числа в отчёте и в §7 получены исполняемой командой на этом коммите (для живых прогонов моделей — `median [min..max]` на `N ≥ 5`)?
6. Контракты раздела «Производит» текущего захода реализованы с точными именами и типами, которых ждёт следующий заход?
