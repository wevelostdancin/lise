# WS2 — слияние двух закладок в `BookmarkQueue`

Источник: план §8.3 («Слить `PmcQueue` + `HydrationQueue` в `BookmarkQueue`:
~350 LOC, −1 БД»), критерий M2 (финал WS2) и открытый хвост из
[отчёта о бюджете claim'ов](../reports/2026-11-29-lise-ws3-claim-budget.md), §6.

Статус: **инкременты 1–3 сделаны** (29.11.2026).

- инкремент 1 — `22792fc`: `src/lise/ingest/bookmark.py`, схема v4, миграции
  v1/v3→v4 и `absorb`, 19 тестов в `tests/test_bookmark.py`; поведение команд
  не менялось;
- инкремент 2 — `30b4254`: импортёр и CLI `ingest-pmc` переведены на
  `BookmarkQueue`, `pmc_queue.py` удалён, тесты перенесены (не удалены),
  аудит переведён на новый путь, раздел контракта заменён на
  `lise.ingest.bookmark`; живой реплей: 3 версии `known`, повтор — 0 запросов,
  0.158 с;
- инкремент 3 — `567226a` + `ea266e0`: гидратация и `hydrate`/`--resume`
  переведены на `BookmarkQueue`, `hydration_queue.py` удалён (−324 строки),
  тесты перенесены (1058 → 1059, ни один не удалён), аудит B19 и
  `conftest.py` переведены на `<db>.bookmark.db`/v4. Терминальные причины
  гидратации (`not_found`, `no_route`) остались в закладке своим именем, а не
  свернулись в `skipped`: отчёт возобновлённого прогона обязан говорить, почему
  строка закрыта.

Остался инкремент 4 (удаление дублей, сжатие контракта, самодостаточная
фикстура аудита). Инкременты выполняются по одному, каждый — свой коммит и
полные ворота; откат любого инкремента не трогает предыдущий.

---

## 1. Что есть сейчас

| | `PmcQueue` ([pmc_queue.py](../../src/lise/ingest/pmc_queue.py), 317 строк) | `HydrationQueue` ([hydration_queue.py](../../src/lise/ingest/hydration_queue.py), 324 строки) |
|---|---|---|
| файл по умолчанию | `<db>.ingest-pmc.db` ([cli.py](../../src/lise/cli.py) 1482) | `<db>.hydrate.db` (cli.py 1568) |
| схема | `QUEUE_SCHEMA_VERSION = 1` | `QUEUE_SCHEMA_VERSION = 3` |
| `runs` | run_id, created/updated, session_id, `source` (поток версий), `options` (политика лицензий) | run_id, created/updated, session_id, `topic_id`, `options` (политика прогона v3) |
| `items` | ключ `(run_id, version)` — `PMC123.4` | ключ `(run_id, openalex_id)` + идентификатор, `identifiers` JSON, title, year, quartile, `pmc_version` |
| статусы | `SETTLED`: attached/known/skipped_retracted/skipped_license/skipped_incomplete/not_found; `RETRYABLE`: pending/error | `RETRYABLE`: pending/error; `REVISITABLE`: + known/attached/enriched |
| общие поля item | status, paper_id, attempts, last_error, corpus_run_id, updated_at | те же |
| потребители | [pmc_s3.py](../../src/lise/ingest/pmc_s3.py), CLI `ingest-pmc` | [hydrate.py](../../src/lise/ingest/hydrate.py), CLI `hydrate`/`--resume` |

Общего уже больше, чем разного: `meta` + `runs` + `items` с одинаковыми
полями прогресса, оба пишут `options` и отказывают на `--resume` при
расхождении политики, оба копируют helper `_now`, `queue_path`, `counts`,
`record_many`, миграции и `close`.

## 2. Решение

Один модуль `src/lise/ingest/bookmark.py` с классом `BookmarkQueue`,
одна схема **v4** и один файл по умолчанию `<db>.bookmark.db`:

```
runs(run_id PK, kind TEXT, created_at, updated_at, session_id, topic_id,
     source TEXT DEFAULT '{}', options TEXT DEFAULT '{}')
items(run_id, work_key, status, payload TEXT DEFAULT '{}', paper_id,
      attempts, last_error, corpus_run_id, updated_at,
      PRIMARY KEY (run_id, work_key))
```

- `kind` — ``pmc-import`` или `hydration``: он говорит, какое подмножество
  статусов и какие поля `payload` законны, и запрещает смешать прогоны двух
  видов в одном run_id;
- `work_key` — `version` для импорта и `openalex_id` для гидратации: ключ
  работы, а не таблица;
- `payload` — данные, которые нужны только своему виду
  (`identifier`, `identifiers`, `title`, `year`, `quartile`, `pmc_version`);
  их разбор и набор обязательных полей проверяет `kind`, а не схема;
- миграция: v1 (pmc) и v3/v2/v1 (hydrate) открываются и переносятся в v4 с
  сохранением строк, `options`, `source`/`topic_id`; неизвестная версия —
  отказ, как сейчас.

**Что сознательно не делаем** (YAGNI): не переименовываем CLI-флаги и команды;
не меняем семантику статусов (каждый вид сохраняет свой словарь и свои правила
`retryable`/`revisit`); не сливаем закладку с самим корпусом (sidecar остаётся
sidecar'ом: `--queue` по-прежнему переопределяет путь); не трогаем
`fulltext`-таблицу пула.

## 3. Инкременты

| # | что | трогает | критерий приёмки |
|---|---|---|---|
| 1 | `BookmarkQueue` + схема v4 + миграции v1/v3→v4, старые модули ещё живы | новый `src/lise/ingest/bookmark.py`, новый `tests/test_bookmark.py` | v1-закладка pmc и v3-закладка hydrate переносятся без потери строк/options; повторное открытие идемпотентно; неизвестная версия — отказ; ruff/format/mypy/pytest |
| 2 | `PmcQueue` → `BookmarkQueue` (pmc_s3.py, CLI `ingest-pmc`), удаление `pmc_queue.py` | pmc_s3.py, cli.py, tests/test_ingest_pmc_queue.py | живой `ingest-pmc` повторно: 0 запросов, `known N`; аудит A/B-серии 30/30; `queue_path` для pmc отдаёт новый путь; тесты перенесены, не удалены |
| 3 | `HydrationQueue` → `BookmarkQueue` (hydrate.py, CLI `hydrate`/`--resume`), удаление `hydration_queue.py` | hydrate.py, cli.py, tests/test_hydrate.py | `--resume` с чужой политикой по-прежнему код 2; v2-закладка мигрирует; офлайн-повтор гидратации даёт те же digest'ы; аудит B19 обновлён на v4 |
| 4 | убрать дубли (`_now`, `queue_path`, `counts`/`record_many` в двух местах), сжать два раздела CONTRACT в один, обновить README/бенчи | CONTRACT.md, bench/audit/conftest.py (копирование sidecar'ов), docs | `wc -l src` фиксирует −250…−300 строк; одна закладка на корпус; ruff/format/mypy/pytest/verify.py/audit |

Порядок жёсткий: 2 и 3 меняют общий модуль и CLI, поэтому последовательно.
Инкремент 1 не меняет поведение ни одной команды — это чистый фундамент.

## 4. Риски и где они ловятся

| риск | как поймать |
|---|---|
| потеря прогресса при миграции (v1/v3 → v4) | тест: до/после — те же `counts()`, те же статусы и `options`; миграция на копии живой закладки |
| разные словари статусов начнут пересекаться | `kind` валидирует статус при записи; тест «чужой статус для своего вида — отказ» |
| `--resume` тихо расширит лицензионный гейт | существующие тесты политики (закладка v3) переносятся без ослабления; аудит B19 |
| аудит и фикстуры хардкодят `.hydrate.db`/схему v3 | bench/audit/conftest.py:87, test_B_stability.py:279–296 обновляются в инкрементах 3–4 |
| CLI-пути по умолчанию ломают существующие sidecar'ы | в инкременте 1: если есть старая закладка и нет новой — мигрировать её (и сказать об этом в отчёте команды), а не молча начать с нуля |
| «−350 LOC» достигается удалением тестов | удалённых тестов нет: `pytest --collect-only -q | wc -l` не должен упасть; строки тестов переносятся |

## 5. Ворота каждого инкремента

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff format --check src tests
UV_CACHE_DIR="$PWD/.uv-cache" uv run mypy src
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q          # 1036 сейчас
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/golden/real/verify.py --db /tmp/lise-real/real2.db
```

Плюс к ним — живые проверки: повторный `ingest-pmc` (0 запросов) после
инкремента 2 и офлайн-повтор `hydrate --resume` после инкремента 3.

## 6. Ожидаемый результат

- −1 SQLite-файл на корпус (`<db>.bookmark.db` вместо двух sidecar'ов);
- −250…−300 строк `src`, один словарь прогресса вместо двух, одна миграция;
- поведение команд и правила провенанса не меняются: отказы на расхождении
  политики, терминальные статусы и `retryable` сохраняются как есть.
