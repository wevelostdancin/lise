# 2026-12-05 — Заход 0: архив отчётов, воспроизводимые корпуса и сгенерированный SCORECARD

| поле | значение |
|---|---|
| commit | a04d785 (поставка) + коммит с правками по ревью mimo |
| corpus_id | golden_8, conflict_v1, human_sr_v1 |
| n | 52 архивных отчёта; 3 корпуса; 18 строк scorecard |
| model | — (офлайн-замер, 0 сетевых вызовов) |
| prompt_version | — |
| mode | offline_replay |

## 1. Контекст и проверяемый вопрос

Заход 0 по PLATFORM_ROADMAP: убрать навигационный шум 52 исторических отчётов,
устранить ручной перенос чисел в SCORECARD и снять зависимость бенчмарков от
исчезающего /tmp/lise-real и случайных uuid4. Пороги названы до прогона
(§5 «Ворота приёмки Захода 0»):

1. Контур А зелёный (ruff, формат, mypy, pytest).
2. С пустым .bench-cache и без /tmp/lise-real пересборка и проверка golden_8,
   conflict_v1, human_sr_v1 — exit 0, 0 сетевых вызовов.
3. bench/build_scorecard.py --check — exit 0.
4. В docs/reports не остаётся неструктурированных старых отчётов.

## 2. Метод и корпус

- 52 файла 2026-11-*.md перенесены git mv в docs/archive/v0.18-reports/,
  добавлен INDEX.md; docs/reports/TEMPLATE.md фиксирует 7 разделов и шапку
  метаданных; docs/notes/ создан для заметок, не являющихся замерами.
- bench/corpora/manifest.json + loader.py: ensure_corpus(id) идемпотентно
  материализует корпус в .bench-cache, сверяет sha256 входов и пересобирает
  производные артефакты через существующие builder-скрипты.
  - golden_8: 8 JATS CC BY (915 KB распакованных, 196 KB gzip), пересборка
    real2.db и проверка 35/35 цитат.
  - conflict_v1: 49 статей / 805 claim-ов из bench/m6 + bench/m7 артефактов,
    digest 116 входных файлов, проверка recall по gold 32 парам.
  - human_sr_v1: систематический обзор PMC4861343 (PLOS ONE 2016, CC BY) и
    7 первичных текстов CC BY; таблица истины из 12 строк выписана из таблиц
    самого обзора (не перечитыванием статей).
- bench/build_scorecard.py + bench/scorecard_rows.json: 19 строк собираются из
  13 JSON-квитанций по указанным путям; --check падает при расхождении.
- Починены: bench/m3/accept_v8.py (адресация по pmcid + префиксу цитаты,
  корпус из loader), bench/conflict/rebuild_corpus.py (дефолт в .bench-cache,
  synthetic_offsets.json), README.md (убрано захардкоженное число тестов),
  .gitignore (.bench-cache/).

## 3. Числа

| ворота | команда | результат |
|---|---|---|
| Контур А | ruff / format / mypy / pytest | 0 / 0 / 0 / 0; 1329 passed (было 1318) |
| корпуса офлайн | loader --check all --cache .bench-cache/offline-gate | exit 0, 0 сетевых вызовов |
| golden_8 | rebuild + verify | 8 статей, 35/35 цитат |
| conflict_v1 | rebuild + check | 49 статей / 805 claim-ов / 603 mentions; recall 9/32 (0.281), extra 77 |
| human_sr_v1 | rebuild + verify | review PMC4861343, 12 строк истины, 7 первичных текстов CC BY |
| scorecard | build_scorecard.py --check | ok, 19 строк из 13 квитанций |
| архив | git mv + INDEX | 52 файла, INDEX на 52 строки |

Сопутствующие измерения:

- 354 из 805 claim-ов conflict_v1 (44%) несут синтетические оффсеты [0, len(quote)]:
  в дампах expansion/M7 спаны не записывались; теперь факт лежит в
  synthetic_offsets.json, а не маскируется.
- Тестов стало 1329 (+11): 11 тестов манифеста/корпусов (включая негативные:
  подмена байта входа, устаревший маркер, испорченная БД); accept_v8
  тестов не добавляет, но перестал зависеть от /tmp.
- README больше не дублирует число тестов; единственный источник — pytest и
  сгенерированный SCORECARD.

## 4. Пределы

- **Порог human_sr 10–15 CC BY не достигнут: 7.** Проверены четыре обзора:
  PMC4861343 — 7/12, PMC7400909 — 6/14, PMC7705738 — 7/12, PMC5464580 — 1/15.
  Ограничение внешнее (лицензии первичных статей), а не инженерное; корпус
  сохраняет все 12 строк истины и раздаёт только CC BY тексты. Цель записана
  в manifest.target_primaries и в §6 roadmap.
- **Опубликованный recall 25/32 на конфликтном корпусе не воспроизводится:**
  он требовал словаря I7, применённого к базе в /tmp. Воспроизводимый baseline
  теперь 9/32: он вынесен отдельной строкой в SCORECARD (из квитанции
  bench/results-corpus-check-2026-12-05.json), а у 25/32 стоит оговорка.
- **Внешний аудит bench/audit по-прежнему требует /tmp/lise-real**
  (conftest.py: REAL = Path('/tmp/lise-real')). В объём Захода 0 не входил;
  вынесен в §6 как первый follow-up, иначе ворота «ноль /tmp» неполны.
- **Квитанции bench/results-*.json всё ещё ссылаются на /tmp-пути** в поле db;
  числа из них воспроизводимы только через пересборку корпуса, а не буквально.
- human_sr_v1 — один обзор одной темы (кетодиета, мыши); перенос на клинику не
  проверялся.

## 5. Решение

Ревью mimo (max) дало вердикт «принять с правками»; правки внесены в этот
коммит: baseline 9/32 добавлен в SCORECARD, кэш корпусов валидируется по
входам и счётчикам, добавлены негативные тесты лоадера.

Заход 0 закрыт по воротам 1–4 с тремя зафиксированными отклонениями
(human_sr 7 вместо 10–15; recall 9/32 вместо 25/32; audit остаётся на /tmp).
Отклонения не ослабляют правила отказа и не меняют поведение ядра: src/lise/
не тронут. Следующий шаг — Заход 1 (схема v8, DomainPack, StudyContext),
который потребляет conflict_v1 и human_sr_v1.

## 6. Воспроизведение

    export UV_CACHE_DIR="$PWD/.uv-cache"
    uv sync --extra dev
    rm -rf /tmp/lise-real .bench-cache/gate
    uv run python -m bench.corpora.loader --check all --cache .bench-cache/gate
    uv run python bench/build_scorecard.py --check
    uv run python bench/m3/accept_v8.py
    uv run ruff check src tests && uv run ruff format --check src tests
    uv run mypy src && uv run pytest tests/ -q

## 7. Проверки ворот

ruff check: All checks passed; ruff format --check: 101 файл уже отформатирован;
mypy: 51 файл без замечаний; pytest: 1329 passed (11 новых тестов, 0 удалённых).
loader --check all: exit 0 при пустом .bench-cache и отсутствующем /tmp/lise-real.
build_scorecard.py --check: scorecard: ok (19 rows); accept_v8: exit 0.
docs/reports: TEMPLATE.md и этот отчёт (архив старых отчётов — в docs/archive/v0.18-reports).
