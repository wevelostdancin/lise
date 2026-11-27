# Результаты бенчмарков Lise

Замеры на одной машине: Python 3.13.18, SQLite 3.54.1, macOS 27.2.1 arm64,
8 CPU, WAL + synchronous=FULL (как в продукте). Методика и сценарии — в
[README.md](README.md); сырые сэмплы — в [results-final.json](results-final.json)
и [results-baseline-quick.json](results-baseline-quick.json).

Это не capacity planning: важны соотношения и форма кривых, а не абсолютные
микросекунды на другом железе. L0-сценарии используют фейковый транспорт
(сеть выключена), поэтому измеряют Lise, а не источник.

## Итог в трёх пунктах

1. **Узкое место записи — не Python, а коммит на сущность.** attach_paper
   ~616 µs, attach_claim ~588 µs, из них ~300 µs — COMMIT (профиль: 19 612
   commit на 13k сущностей). Один внешний write_transaction даёт 1.45x
   (426 µs) и 1.65x (357 µs); батч-API — главный рычаг, а не «переписать на
   Rust».
2. **Главный выигрыш L0 уже получен: JATS ускорен в 13x, пайплайн — в 2x,
   citecheck — в 9x.** Остались: keyset-пагинация (20 ms -> 0.02 ms), запрос
   list_topics (194 -> 76 ms, с covering-индексом 26 ms), двухфазная проверка
   отзывов (583 -> 83 запроса) и разделение читателей/писателя.
3. **Потолок SQLite — один писатель.** 4 потока не ускоряют запись (0.87x на
   общем kernel, 0.85x на раздельных). До ~400 tx/s нужен один писатель +
   батчи; Postgres — только по измеренному триггеру, не «на всякий случай».

## Что уже оптимизировано (было -> стало)

| Метрика | До | После | Выигрыш |
|---|---:|---:|---:|
| JATS parse 129 KiB | 52.2 ms | 3.8 ms | **13.7x** |
| JATS parse 515 KiB | 205.4 ms | 15.4 ms | **13.3x** |
| JATS parse 2 MiB | 203.6 ms* | 65.2 ms | 3.1x* |
| raw_span, 10k запросов (2 MiB) | 281 ms | 35.8 ms | **7.8x** |
| Pipeline, 100 статей (quick) | 11.18 ms/статья | 4.15 ms/статья** | 2.7x |
| Pipeline, 400 статей (full, metadata+JATS) | 4.38 ms/статья | 2.22 ms/статья | 2.0x |
| citecheck, 500 рёбер (quick) | 68.0 ms | 7.2 ms | **9.4x** |
| Retraction cold, 200 статей (quick) | 203 ms | 103 ms | 2.0x |
| list_topics, 50k статей / 200 тем | 193.5 ms | 75.8 ms | **2.55x** |
| Cache fill, 50k записей | 59.7 µs/запись | 7.5 µs/запись | **7.9x** |

\* Для 2 MiB «до» — замер после первого этапа NFC-оптимизации; исходный
baseline на этом размере не снимался.
\** Quick-цифра «после» — после первого этапа; финальный full-замер
(2.22 ms/статья) включает одноточечный fast path и bisect.

Что именно изменено:

- JATS: ASCII/одноточечный fast path, NFC по частям вместо посимвольного,
  bisect в OffsetMap.raw_span/block_at, ленивое построение runs.
- citecheck: текст артефакта читается/хешируется один раз на статью за вызов
  (было — на каждое ребро).
- Кэш адаптеров: записи складываются в put_many по чанку (7.9x на вставке),
  cold-retraction ускорился вдвое.
- list_topics: COUNT внутри веток UNION ALL вместо материализации membership
  (2.55x без изменения схемы).
- RetractionWatcher.apply: не переписывает payload, если состояние уже
  совпадает с вердиктом (иначе лишний UPDATE + FTS-триггер на каждой статье).

## Полный масштаб (full)

50 000 статей / 200 тем / 50 сессий; 100 000 claim; 20 000 статей для записи.

| Метрика | Значение |
|---|---:|
| attach_paper, одна транзакция на сущность | 616 µs |
| attach_paper, один внешний tx | 426 µs |
| attach_claim, одна транзакция | 588 µs |
| attach_claim, один внешний tx | 357 µs |
| attach_claim с проверкой 48 KiB артефакта | 558 µs |
| hypothesis + 50 evidence + close | 9.28 ms (≈186 µs/ребро) |
| page(50, offset 0) | 0.58 ms |
| page(50, offset 49 900) | 20.1 ms (план: SCAN e) |
| page(50), keyset по rowid | **0.018 ms** |
| count(papers) | 0.92 ms |
| FTS селективный токен | 0.07 ms |
| FTS токен, совпадающий со всеми («study») | 55.8 ms |
| list_entities(50) | 0.59 ms |
| get_many(100) | 1.23 ms |
| list_topics (200 тем), текущий SQL | 75.8 ms |
| list_topics + partial index (topic_id) + ANALYZE | 92.3 ms (хуже) |
| list_topics + covering (topic_id, kind) + ANALYZE | 26.0 ms |
| by_topic до новых индексов | 3.0 ms |
| by_topic после partial index (topic_id) | 28.1 ms (**регрессия**) |
| export_bibtex (тема, 200 статей) | 27.9 ms |
| avg payload статьи | 1 387 B |
| размер корпуса (50k статей, WAL) | 153.9 MB (2.97 KB/строка) |

## L0: JATS, пайплайн, отзывы, кэш

**JATS.** Синтетический ровный JATS: 3.8 ms/129 KiB, 15.4 ms/515 KiB,
65.2 ms/2 MiB (≈30 MB/s). Реальный EPMC JATS (126 KiB, 48 109 символов,
60 блоков, **454 run** из-за inline-разметки) — 10.5 ms, то есть в 7.5 раза
дороже на символ, чем ровный synthetic. Карта смещений — 25% текста
(515 KiB на 2 MiB), у реального EPMC — 40.6 KiB на 48 KiB текста (84%).
Пик памяти 18.2 MB на 2 MiB входа (≈9x) — не растёт квадратично, но для 8 MiB
лимита это ~70 MB на документ.

**Пайплайн (400 статей, 200 полных текстов, фейковая сеть, pacing выключен):**

| Режим | µs/статья | запросов | что внутри |
|---|---:|---:|---|
| только метаданные | 539 | 9 | батч PubMed/EPMC |
| метаданные + JATS | 2 219 | 209 | 200 fullTextXML + парсинг |
| метаданные + JATS + отзывы | 2 904 | 445 | +200 Crossref (по одному DOI) |

В продакшене pacing — реальный лимит: EPMC 0.2 s/запрос, то есть 200 полных
текстов на одном хосте — это ≥40 s даже без CPU. PubMed 0.4 s/запрос,
arXiv 3 s/запрос. Батчи помогают только метаданным; полный текст — по одному
запросу. Отсюда рекомендации: (1) не тянуть full text для всех статей подряд,
сначала metadata+abstract, full text — только для отобранных; (2) перекрывать
сетевой sleep парсингом/записью; (3) двухфазная проверка отзывов.

**Отзывы.** 500 статей: холодный кэш 248 ms / 583 запроса (OpenAlex 40,
Crossref 500, PubMed 3, EPMC 40); тёплый кэш 64 ms. Crossref — 1 запрос на DOI
(батча нет), при pacing 0.05 s это ≥25 s на 500 статей. В пайплайне с
retraction_check=True 200 из 445 запросов — Crossref. Семантика «clean
запрещён при сбое источника» сохраняется, но 4 источника на каждую статью —
избыточно: OpenAlex/PubMed/EPMC отвечают батчами, Crossref нужен точечно.

**Кэш.** 50k записей: per-item 59.7 µs против put_many 7.5 µs (7.9x), 17.5 MB
(350 B/запись), get 0.02 ms, get_many(500) 2.8 ms, stats 5.0 ms (полный COUNT).

## Чтение, темы, пагинация

- **OFFSET-пагинация линейна:** offset 49 900 — 20.1 ms и SCAN e; keyset по
  rowid — 0.018 ms. Для UI это разница между «листается» и «подвисает»;
  before_id можно добавить как совместимый параметр без схемы.
- **list_topics:** 193.5 ms было, 75.8 ms после переписывания COUNT по веткам.
  Partial index (topic_id) не помогает (92 ms) и ломает by_topic (3 -> 28 ms);
  covering (topic_id, kind) даёт 26 ms для list_topics, но by_topic остаётся
  28 ms, пока _TOPIC_SCOPE с OR не переписан/не закреплён индекс. Поэтому
  индекс — только вместе с schema v3 и переписанным scope, иначе это регрессия.
- **FTS:** селективный запрос 0.07 ms; запрос, совпадающий со всем корпусом,
  55.8 ms. Это потолок текущего плана (join к heap на все совпадения), не
  свойство FTS5.
- **count(papers)** 0.92 ms — полный проход; при росте до 1M строк станет
  заметно, если вызывать на каждый рендер.

## Параллелизм и запись

| Режим | µs/op | ускорение |
|---|---:|---:|
| 1 поток | 472 | 1.00x |
| 4 потока, один kernel | 544 | 0.87x |
| 4 потока, 4 kernel на одном WAL | 553 | 0.85x |
| 4 потока, pre-warmed DB | 567 | 0.83x |

Причины: один писатель SQLite; общий RLock в kernel сериализует и чтения
относительно записей; COMMIT/fsync на каждую сущность. Вывод: один
процесс-писатель + очередь батчей, читатели — на отдельных read-only
соединениях; Postgres — по триггеру (>30% duty cycle писателя или >~500
устойчивых записей/с, либо multi-host). synchronous=NORMAL в замерах даёт
нестабильные 1.05–1.35x и меняет гарантию durability — оставить opt-in, не
включать молча.

## Сверка с рекомендациями Gemini-советника

Подтверждено замерами:

- **keyset-пагинация** — 20.1 ms -> 0.018 ms (≈1100x), без новых индексов;
- **двухфазная проверка отзывов** — 583 запроса, из них 500 Crossref; экономия
  ~7x запросов и ~10–25 s в продакшене при сохранении семантики;
- **один писатель + батчи, не Postgres сейчас** — 4 потока дают 0.83–0.87x;
- **bisect в OffsetMap** — 7.8x на 2 MiB; **одноточечный JATS fast path** —
  ещё 3.3x сверху;
- **FTS/plan blind spot** — 55.8 ms на match-all; **inline-heavy JATS** — реальный
  EPMC в 7.5x дороже на символ, чем synthetic;
- **кэш артефактов в citecheck** — уже внедрён, 68 -> 7.2 ms (9.4x).

Опровергнуто или требует поправки:

- **partial index (topic_id) как в спеке** — не помогает list_topics (92 ms
  против 76 ms) и регрессирует by_topic (3 -> 28 ms). Нужен covering
  (topic_id, kind) **вместе** с переписанным _TOPIC_SCOPE/by_topic, иначе
  не внедрять.
- **«12 ms list_topics»** — достигается только covering-индексом; в текущем
  сервисе с SUM-агрегацией и существующим планом — 26 ms; 12 ms требует ещё
  переписать latest и ветки. Проверять на 50k после каждого шага.
- **artifact LRU для attach_claim** — при 48 KiB артефакте проверка не даёт
  измеримого прироста (558 µs с артефактом против 588 µs без): узкое место —
  COMMIT, а не чтение файла. Для артефактов в сотни KiB вывод может измениться.
- **synchronous=NORMAL** — выигрыш нестабилен (1.05–1.35x), риск durability
  выше, чем польза; не включать по умолчанию.
- **стриминг JATS/отказ от runs** — не нужно: 65 ms на 2 MiB при EPMC pacing
  200 ms/статью; runs нужны для raw_span.

## Слабые стороны и приоритеты

**P0 — дешёво и с большим выигрышем (сделано в этом инкременте):** JATS fast
paths + bisect, кэш текста в citecheck, батч-запись кэша адаптеров, COUNT в
ветках list_topics, пропуск лишнего UPDATE в apply.

**P1 — следующие безопасные шаги:**

1. before_id (keyset) для page/list_entities — 1100x на глубокой странице,
   совместимое добавление параметра.
2. Двухфазный retraction watcher: батч-источники сначала, Crossref — только
   при not_found/positive/error; сохранять sources_checked в evidence.
3. Один писатель + read-only соединения для чтения (readers не должны ждать
   write-lock); батч-API attach_papers/claims/evidence.
4. Селективный full text в пайплайне (metadata+abstract -> отбор -> full text).

**P2 — только по измеренному триггеру:**

- schema v3: covering (topic_id, kind) / (session_id, kind), переписать
  _TOPIC_SCOPE и by_topic, проверить 50k; иначе индекс не добавлять.
- FTS plan для match-all (rank-подзапрос / UNINDEXED kind).
- Кэш нормализованных артефактов в attach_claim только если артефакты
  вырастут до сотен KiB и профиль покажет чтение/хеш >20% времени.
- Postgres — при устойчивых >400–500 tx/s или multi-host; шов уже есть
  (LiseStore/CorpusStore), но locked()/write_transaction() типизированы
  sqlite3.Connection и требуют абстракции перед миграцией.

## Что мерить дальше

1. Реальный inline-heavy JATS (PMC с 10–30 inline-тегами на параграф): сейчас
   454 run на 48 KiB; проверить parse/map/raw_span на 1–5 MiB.
2. Pipeline с retraction_check=True на реальной сети: подтвердить оценку
   40 s/200 full texts (EPMC pacing) и 25 s/500 Crossref.
3. Читательская latency под писателем: 3 reader-потока (page/search/list_topics)
   + 1 writer батчами по 50 claims; до/после read-only соединений.
4. Enrichment: повторный attach 5k статей с новыми идентификаторами
   (_enrich_paper + FTS AFTER UPDATE).
5. WAL checkpoint stalls и рост -wal под батчами.
6. FTS match-all после rank-подзапроса; проверить, что план не читает heap на
   все совпадения.

## Воспроизведение

    uv run python bench/run.py --quick                 # ~1 минута
    uv run python bench/run.py --full --json bench/results-final.json
    uv run python bench/run.py --only jats --profile jats
    uv run python bench/run.py --quick --only jats --real-jats /path/to/epmc.xml

Бенчмарки не входят в pytest/CI: тайминги на общем CI — флейки; проверки
корректности живут в tests/, производительность — здесь.
