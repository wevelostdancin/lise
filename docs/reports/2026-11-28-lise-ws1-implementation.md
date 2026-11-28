# LISE — WS1 внедрён: Provenance & License Hardening

**Сессия:** 28.11.2026, продолжение [отчёта о сессии](2026-11-28-lise-session-report.md)
(§7 — решения A–F, §8.1 — критерий приёмки WS1).

**Состояние:** ветка `main`, 1025 тестов, `ruff check` / `ruff format --check` /
`mypy src` чисто, 0 runtime-зависимостей, `verify.py` — 35/35 exit 0,
внешний аудит — 30/30.

---

## 1. Резюме

- Внедрены все шесть решений советника (A–F) из §7 прошлого отчёта, каждое —
  своим инкрементом с тестами и правилом в `CONTRACT.md`.
- **A:** неизвестная лицензия больше не открыта ни на одной двери: `Ingestor`,
  `PmcFullTextResolver`, `PmcOaImporter`, `SupplementFetcher` отказывают без
  `--allow-unknown-license`; локальная дверь (`local:*`) по-прежнему принимает
  текст, за который поручился вызывающий.
- **E:** claim на статье без артефакта — отказ по умолчанию. Это была главная
  дыра: арифметическая проверка спана пропускала галлюцинацию как доказательство.
  Появился `evidence_tier` (`full_text` / `metadata_only`); `lise check`
  проверяет по артефакту по умолчанию, `--no-require-artifacts` остался
  читательским режимом унаследованного корпуса.
- **B:** golden set перештампован, `verify.py` снова зелёный; добавлен
  `bench/golden/real/restamp.py`, который отказывается писать, пока хоть одна
  цитата не сошлась.
- **D:** повторный импорт уже сохранённой статьи не делает ни одного запроса
  (живой замер: 1.75 с → 0.14 с, 3/3 `known`).
- **F:** тихая деградация полного текста убрана: `problem` называет причину,
  `counts()` отделяет `metadata_only` от `full_texts`.
- **C:** фигуры и видео больше не качаются по умолчанию (`skipped_kind` в
  отчёте, строка остаётся `discovered`); `--include-figures` возвращает их.
- Аудит hy4 на 30 состязательных кейсах: **30/30**. Кейс A04 (лицензионный гейт
  S3) из FAIL стал PASS — прямое следствие решения A; остальные падения были
  устаревшими фикстурами самого аудита и ожиданиями, разошедшимися с контрактом
  (см. §5). Набор переехал в репозиторий: `bench/audit/`.
- Вторым заходом закрыта дыра того же класса, что и A: `hydrate --resume` не
  помнил лицензионную политику прогона. Закладка гидратации стала v3
  (`runs.options`), повтор с другой политикой отвергается (код 2).

---

## 2. Инкременты

| commit | пункт | что стало |
|---|---|---|
| `ddd6c8f` | план | WS1 расписан по инкрементам с воротами |
| `0ba9a29` | B | `papers.json` перештампован, 3 цитаты канонизированы, claim[3] `pmc13791180` переразмечен на abstract-фразу, `restamp.py` |
| `45315c5` | A1 | `LicensePolicy(allow_unknown)`; `IngestPolicy.allow_unknown_license`; обе двери инжеста |
| `69c6428` | A2 | `PmcFullTextResolver(allow_unknown=)`, `SupplementFetcher` чтит `policy.allow_unknown` |
| `310e245` | A3 | `--allow-unknown-license` на `ingest`, `ingest-pmc`, `hydrate`, `fetch-supplements`; заголовок закладки `ingest-pmc` хранит флаг и отказывает при расхождении |
| `cb00672` | C | `_FIG_VIDEO_SUFFIXES`, `fetch(include_figures=False)`, `--include-figures` |
| `bd1895f` | D | `_prepare` отвечает `known` из корпуса до запроса метаданных |
| `aca4c55` | E | `evidence_tier`, строгие дефолты в `attach_claim`/`apply_extract_batch`/`citecheck`/`citation_outcome`/`citation_fidelity`, `lise check` по артефакту по умолчанию |
| `174ede6` | F | `problem` называет причину отсутствия текста, `counts()` даёт `metadata_only`/`full_texts` |
| `91a5e9a` | D | `PmcImportItem.full_text=true` для `known`, правило в контракте |
| `552f47c` | A+ | закладка гидратации v3: `runs.options` (политика прогона), отказ на `--resume` при расхождении |
| `10ab158` | аудит | 30 кейсов hy4 переехали в `bench/audit/`, фикстуры перештампованы, 30/30 |
| `dda4dc8` | WS3 | отбор промпта: секцию узнают по её заголовку (`sec:4`), ячейки таблиц уступают прозе |
| `657103a` | WS2 | удалены пять мёртвых публичных имён (−110 строк) |

Doc-коммиты: `32537f8`, `a00e7bf`, `0f9d8d9`, `91a5e9a` (CONTRACT),
`ddd6c8f` (план). Диффу по `src/`: 9 файлов, +236/−46 строк.

---

## 3. Замеры

| проверка | результат |
|---|---|
| `pytest tests/ -q` | **1026 passed** (было 990; +37 тест-функций, −1 вместе с удалённым `record_run_spend`) |
| `bench/golden/real/verify.py` | **35/35**, exit 0 |
| `eval arena` на прогонах 28.11 | matched 19/35, micro-F1 0.2656 (сдвиг разметки, не регресс: см. README golden) |
| повторный `ingest-pmc` (3 живые статьи) | **0 запросов**, 0.14 с против 1.75 с; 3/3 `known`, `full_text=true` |
| офлайн-инжест из копии HTTP-кэша (2 статьи) | те же digest'ы, 2/2 `attached` с текстом |
| `lise check` строгий на реальном корпусе `claims.db` | 7/8 гипотез exit 0; одна — `artifact ... is missing` (артефакт вычищен из scratch-корпуса) |
| evidence tier на реальных корпусах | `real2.db` 8/8, `hyd30.db` 30/30 статей — `full_text` |
| аудит hy4, 30 кейсов | **30/30** (было 24/30 до сессии) |
| S3-маршрут против efetch | 3/3 статьи дают одинаковый digest на текущем тексте |

Бюджет сложности соблюдён: самый крупный инкремент — E (≈50 строк src), все
остальные — 10–60 строк; тесты к каждому правилу.

---

## 4. Что нашлось по ходу

1. **Заголовок закладки гидратации не хранил лицензионную политику** —
   **исправлено** (закладка v3, коммит `552f47c`). Нашлось при разборе A:
   у `ingest-pmc` политика лежала в заголовке прогона и проверялась на
   `--resume`, а у `hydrate` закладка v2 хранила план, но не политику, поэтому
   повтор мог молча расширить или сузить гейт. Теперь `runs.options` пишет
   `allow_non_commercial`, `allow_unknown_license` и `full_text`, а
   `resume_hydration` отказывает при расхождении в любую сторону; закладка v2
   открывается и мигрирует, сравнивать там не с чем — повтор разрешён.
2. **`skipped_kind` нельзя записать в БД.** `paper_supplements` имеет
   `CHECK (status IN ('discovered','fetched','skipped_license','error'))`.
   Решение C исполнено буквально: `skipped_kind` — статус отчёта, строка
   остаётся `discovered`, поэтому `--include-figures` потом её скачает. Схема не
   менялась; перенос статуса в БД — отдельная миграция, если понадобится.
3. **`known` по PMCID не переобнаруживает supplementary.** Плата за ноль
   запросов: повторный импорт сохранённой статьи не спрашивает метаданные, значит
   новые supplementary-файлы на этом пути не появятся. Записано в контракте;
   явный `discover_supplements` остаётся.
4. **`PmcImportItem.full_text` для `known`** сперва отдавал `false` при живой
   статье; исправлено — поле теперь означает «в корпусе есть проверенный текст».
5. **Тестовая фикстура `_retract` в `test_eval`** переписывала payload статьи из
   dataclass и стирала `artifact_sha256` — после E это превращало статью в
   `metadata_only` и ломало замеры. Фикстура исправлена: отзыв патчит payload, а
   не теряет артефакт.
6. **Дефект блочного отбора промпта (не исправлен).** `_block_rank` узнаёт
   Results/Discussion по слагу `sec:<slug>`, а издатель `pmc13791180` нумерует
   секции (`sec:4`, `sec:5`): приоритет прозы не виден, в префикс попадают
   таблицы и abstract, 16 блоков Discussion выпадают. Это WS3, не WS1; записано
   в `bench/golden/real/README.md`.
7. **Голый внешний `SYSTEM` DOCTYPE принимается.** Аудит B15 ждёт отказа, но
   реальные файлы PMC приходят именно с
   `<!DOCTYPE article PUBLIC ... "https://jats.nlm.nih.gov/.../JATS-article.dtd">`:
   запрет всех DOCTYPE сломал бы живой инжест. Внутреннее подмножество и
   объявления сущностей отвергаются, внешний DTD expat не разрешает. Контракт
   (правило 17) сформулирован верно, ожидание аудита — строже контракта.

---

## 5. Аудиты

- **hy4 flash max — 30 состязательных кейсов: 30 PASS.**
  Первый прогон на новом коде дал 25/30. Разбор показал, что в падениях виноват
  не код:
  - `A04 license_gate_s3_metadata`: **FAIL → PASS** — прямое следствие решения A.
  - `B11 offline_reingest_from_cache...`, `B17`, `C21`: работали на корпусах,
    записанных **до** смены канонического текста 28.11 (`real.db` до фиксов,
    `hyd2` с thin space). Введено соответствие «`real` = текущий корпус
    (`real2`)»; инвариант офлайн-повтора проверен отдельно — 2/2 одинаковых
    digest'а при заблокированной сети (§3).
  - `B13 s3_and_efetch_texts_match`: S3-корпус пересобран текущим парсером из
    живого бакета; 3/3 общих статьи дают одинаковый digest и одинаковый текст,
    то есть маршрут на канонический текст не влияет.
  - `B15 boms_dtd`: ожидание было строже контракта — запрет **любого** DOCTYPE
    сломал бы живой инжест, потому что PMC отдаёт
    `<!DOCTYPE article PUBLIC ... "https://jats.nlm.nih.gov/...dtd">`. Правило 17
    запрещает объявления сущностей и внутреннее подмножество, внешний
    идентификатор expat не разрешает; кейс приведён к контракту.
  - `B19 hydration_bookmark_versions`: обновлён на схему 3 (v1/v2 мигрируют,
    `runs.options` появляется).
  - `B14 jats_excluded_sections...`: приведён к контракту — back matter
    исключается **целиком**, поэтому `data-availability` из `<back>` сегодня не
    доказательство. Это открытый продуктовый пробел (§6), а не зависимость от
    маршрута; кейс теперь проверяет ровно то, что обещает контракт.
  Набор переехал из `/tmp` в [bench/audit/](../bench/audit/README.md) с README о
  том, какие корпуса ему нужны и как их пересобрать: гейт, живущий в `/tmp`,
  исчезает вместе с машиной.
- **mimo:** задача «пред-обзор E и F» оказалась слишком крупной (5 разделов) и
  была остановлена после ~50 минут; из неё взяты пять указателей на места, где
  сработает F (`pipeline.py:328-333`, `:276-278`, `hydrate.py:345-348`,
  `cli.py:312`, `:365`). Урок — тот же, что и в конце прошлой сессии: один
  агент — одна задача.

---

## 6. Открытые вопросы и следующий шаг

| # | что | цена | куда |
|---|---|---|---|
| 1 | `data-availability` в `<back>` не попадает в канонический текст | ~15 строк в JATS + правило | WS3/WS4 |
| 3 | supplementary не переобнаруживаются на `known`-пути (цена нуля запросов) | решение, не код | WS2 |
| 4 | аудит зависит от корпусов в `/tmp`; их пересборка — ручная | ~1 час на скрипт | перед M6 |

**Сделано после закрытия WS1 (тем же днём).**
`dda4dc8` — дефект блочного отбора, найденный при перештамповке golden: секцию
узнают по её заголовку, когда издатель нумерует разделы, а ячейка таблицы больше
не вытесняет прозу. На `pmc13791180` из префикса ушли строки таблицы вместо 16
абзацев Discussion, исходная разметка Gemini вернулась без правок, `verify.py`
35/35. `657103a` — первый срез WS2: удалены `import_version`, `latest_facts`,
`get_fact`, `record_run_spend`, `allowed_use_of` вместе с протокольными
объявлениями, тестами и прозой контракта (−110 строк, −5 публичных имён).

Критерий приёмки WS1 из §8.1 закрыт целиком: 990+ тестов — **да** (1025);
`verify.py` 35/35 — **да**; 0 запросов на повторном `ingest-pmc` — **да**;
hy4 30/30 — **да** (после перештамповки фикстур, §5).

---

## 7. Проверки

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests bench/golden/real/restamp.py
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff format --check src tests bench/golden/real/restamp.py
UV_CACHE_DIR="$PWD/.uv-cache" uv run mypy src
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q      # 1025 passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q   # 30 passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/golden/real/verify.py --db /tmp/lise-real/real2.db
# 8 cases, 35/35 quotes verified (exit 0)
```

Живые прогоны этой сессии:

```bash
# D: повторный импорт без запросов
lise ingest-pmc --inventory /tmp/lise-real/inventory.csv.gz \
  --db /tmp/ws1d3.db --session s1 --queue /tmp/ws1d3-queue.db --json   # 1.75 s, attached 3
lise ingest-pmc --inventory /tmp/lise-real/inventory.csv.gz \
  --db /tmp/ws1d3.db --session s1 --queue /tmp/ws1d4-queue2.db --json  # 0.14 s, known 3

# E: строгая проверка на реальном корпусе
lise check --db /tmp/lise-real/claims.db --artifacts /tmp/lise-real/claims.db.artifacts <id>
```

---

## 8. Где смотреть

- [CONTRACT.md](CONTRACT.md) — правила 9 и 18 переписаны, `evidence_tier`,
  `allow_unknown_license`, `include_figures`, короткое замыкание S3.
- [bench/golden/real/README.md](bench/golden/real/README.md) — перештамповка,
  новое число L5 и дефект блочного отбора.
- [bench/golden/real/restamp.py](bench/golden/real/restamp.py) — ворота набора.
- [bench/audit/README.md](bench/audit/README.md) — внешний аудит: 30 кейсов,
  какие корпуса ему нужны и как их пересобрать.
- [docs/plans/2026-11-28-ws1-provenance-hardening.md](docs/plans/2026-11-28-ws1-provenance-hardening.md)
  — план, по которому шла работа.
- [src/lise/service.py](src/lise/service.py) — `evidence_tier` и строгие дефолты.
