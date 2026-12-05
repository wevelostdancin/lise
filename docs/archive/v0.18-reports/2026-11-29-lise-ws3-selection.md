# LISE — WS3: селектор под вопрос

**Сессия:** 29.11.2026. Инкремент WS3-a из [PLAN.md](../plans/PLAN.md): пул
полного чтения (12–20 проверенных claim'ов на статью) существует, но сжатие до
короткого списка **без вопроса** стоило −5 matched (26/35). Здесь вопрос
подаётся, а релевантность становится **ребром доказательства**, а не score.

---

## 1. Что сделано

| часть | что | где |
|---|---|---|
| шов выбора | `build_selection_prompt`, `parse_selection`, `select_for_paper`, `apply_selection`; модель выбирает среди уже проверенных claim'ов и не пишет новых | [src/lise/select.py](../../src/lise/select.py) |
| чтение claim'ов | `CorpusStore.claims_of(paper_id)` — claim'ы одной статьи в порядке вставки, без листания корпуса | [src/lise/store.py](../../src/lise/store.py) |
| продуктовая дверь | `lise select-evidence --hypothesis H --paper P`: вопрос по умолчанию — `hypothesis.text`, рёбра пишутся `add_evidence`, `add_run` с payload `selection` | [src/lise/cli.py](../../src/lise/cli.py) |
| разметка вопросов | 35 коротких вопросов, по одному на размеченный claim | [bench/golden/real/questions.json](../../bench/golden/real/questions.json) |
| замер | `select_eval.py`: на вопрос — один вызов модели, победа = выбранный claim, чья цитата совпала с размеченной по правилу скорера | [bench/golden/real/select_eval.py](../../bench/golden/real/select_eval.py) |

Правила шва (в `CONTRACT.md`, раздел `lise.select`): индекс ответа
разрешается обратно в id из **показанного** списка; выдуманный индекс, дубль,
чужой relation или пустое обоснование — отказ; пустой список — валидный ответ
(«ни один claim не отвечает»); `apply_selection` пишет только `add_evidence` и
не создаёт claim'ов, поэтому провенанс не меняется.

---

## 2. Замер: query-recall

Пул — батчи полного чтения `deepseek-2026-11-29-b20` (133 claim'а, 8 статей).
Модель — `deepseek/deepseek-v4.1-flash-1017`, одна свежая сессия. Вопрос
подаётся вместо гипотезы, текст статьи не отправляется.

| paper | вопросов | по цитате | среднее выбранных |
|---|---:|---:|---:|
| pmc13656753 | 5 | 5 | 3.0 |
| pmc13774026 | 5 | 5 | 2.2 |
| pmc11547919 | 4 | 4 | 4.5 |
| pmc13773271 | 5 | 5 | 3.8 |
| pmc13661952 | 4 | 3 | 3.5 |
| pmc13724396 | 4 | 2 | 2.5 |
| pmc13716009 | 4 | 4 | 3.8 |
| pmc13791180 | 4 | 3 | 3.5 |
| **итого** | **35** | **31** | **3.31** |

- **query-recall = 31/35 = 0.886** (ворота были ≥30/35);
- цена: 76 997 prompt / 34 053 completion токенов на 35 вопросов — один вызов
  на вопрос, ни одного чтения 40k-статьи;
- выбранных в среднем 3.3 на вопрос: селектор не сыплет всем подряд, но и не
  берёт ровно один — «нейтральные» claim'ы он тоже помечает.

> После WS3-c (лексикон сокращений, `8b4c3a6`) MRR на этом же наборе — 0.882,
> recall не изменился; файл `bench/results-relevance-2026-11-29.json` обновлён.
> Замер селектора `bench/results-select-2026-11-29.json` этим не тронут.

### Четыре «промаха» — это матчер, а не селектор

Все четыре промаха вручную проверены по цитатам: селектор выбрал **тот же
факт**, но в другом предложении статьи, и `overlap` не сработал.

| промах | что выбрал селектор |
|---|---|
| `pmc13661952[0]` (заболеваемость) | `During a mean follow-up period, a total of 10,766 (4.06%) participants experienced incident all-cause depression among 265,311 included individuals` — тот же факт из Results, размечено предложение из Abstract |
| `pmc13724396[1]` (ответ на EIM) | `After two cycles, the hemangioma-like hepatic lesions had enlarged... assessed as PD` — тот же вывод, соседнее предложение |
| `pmc13724396[3]` (ответ на анилотиниб+синтилимаб) | `Imaging on October 25, 2024 showed partial shrinkage of hepatic lesions...` — тот же факт, другое предложение |
| `pmc13791180[0]` (клиренс тромбоцитов) | `80% to 90% of circulating and transfused platelets were cleared within an hour` — то же число и тот же вывод из Discussion |

То есть **по цитате 31/35, по смыслу 35/35** (ручная сверка четырёх, не
машинная метрика). Это тот же дефект измерения, что и в WS3-учёте: один факт
живёт в статье 3–4 раза. Вывод для плана: селектор готов; следующий рычаг —
матчер/разметка, а не ещё один слой отбора.

---

## 3. Живая дверь (продуктовый путь)

`lise select-evidence` на `real2.db`: гипотеза «Does myricetin lower blood
glucose in rodent models of metabolic disease?», статья `pmc11547919` — **6
связей** (2 `supports`, 4 `neutral`), один вызов, 17 477 prompt токенов.
Токенов больше, чем в замере, потому что в корпусе лежат claim'ы **восьми
прогонов** этой статьи (v4, v5, v6, v7, b20 …), а не одного: продукт должен
извлекать статью один раз. Это видно и в отчёте: `claims_of` вернул все
накопленные claim'ы статьи, и промпт вырос с ~2k до 17k токенов.

---

## 4. Что это меняет

1. **Отбор принадлежит вопросу** — подтверждено числом: 31/35 против 26/35 у
   слепого селектора, при цене один вызов на вопрос и без чтения статьи.
2. **Релевантность — ребро, не score.** `supports`/`refutes`/`neutral` пишутся
   в граф через `add_evidence`; ранжирование остаётся метаданными прогона.
   Промпт требует искать и опровергающее — будущий M5 получает механизм, а не
   обещание.
3. **Матчер — следующий рычаг.** 35/35 по смыслу против 31/35 по цитате; пока
   разметка привязана к одному предложению, любая метрика «попадания» занижает
   результат.
4. **Корпус не должен копить claim'ы повторных прогонов.** Для продукта —
   одна экстракция на статью; для бенчмарка — отдельные копии корпуса.

---

## 5. Проверки

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests        # All checks passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff format --check src tests  # 84 files formatted
UV_CACHE_DIR="$PWD/.uv-cache" uv run mypy src                    # 43 files, no issues
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q            # 1075 passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q  # 30 passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/golden/real/verify.py \
  --db /tmp/lise-real/real2.db                                   # 35/35, exit 0
```

Замер селектора: 35 вызовов, квитанции — `bench/results-select-2026-11-29.json`
(по строке на вопрос: выбранные claim'ы, relation, обоснование, токены).

---

## 6. Где смотреть

- [src/lise/select.py](../../src/lise/select.py) — шов выбора и правила отказа.
- [CONTRACT.md](../../CONTRACT.md) — разделы `lise.select` и `lise.cli`.
- [bench/results-select-2026-11-29.json](../../bench/results-select-2026-11-29.json)
  — машинный отчёт замера.
- [bench/golden/real/questions.json](../../bench/golden/real/questions.json) —
  35 вопросов (данные, не код).
