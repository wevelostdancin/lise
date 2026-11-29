# LISE — M3: канонизация сущностей и живая матрица

**Сессия:** 29.11.2026. Инкремент из [PLAN.md](../plans/PLAN.md): матрица
противоречий сравнивала фасеты **строками**, поэтому «KD» и «ketogenic diet»
расходились в `scope_difference`, а одно написание на двух разных сущностях
могло сойти за одно условие. Сравнение переведено на канонический id; на
реальном корпусе получены первые **2 противоречия**, на контролях — 0 ложных.

---

## 1. Что сделано

| часть | что | где |
|---|---|---|
| сравнение | фасет сравнивается по сущности: имя из индекса корпуса → id узла; при неоднозначности решают `mentions` claim'а, иначе сравнение падает обратно на нормализованный текст | [src/lise/resolve.py](../../src/lise/resolve.py) |
| выход | у каждого claim'а в матрице появился `mentions` — id сущностей, на которые он ссылается | там же, [CONTRACT.md](../../CONTRACT.md) |
| живой корпус | 8 курируемых сущностей (myricetin, HDL-cholesterol, …), 25 `mentions` на 16 claim'ах, гипотеза про HDL и 16 evidence-рёбер | `/tmp/lise-real/relevance.db` |
| воспроизведение | `bench/m3/run.py`: сущности → `mentions` → гипотеза → рёбра → матрица и два контроля | [bench/m3/run.py](../../bench/m3/run.py) |
| квитанция | сводки live / no-alias / ambiguous | [bench/results-m3-2026-11-29.json](../../bench/results-m3-2026-11-29.json) |

Правило сравнения (в `CONTRACT.md`, `lise.resolve`):

- **уникальное имя решается само**: если написание фасета принадлежит ровно
  одному узлу корпуса, ключом становится его id — «myricetin supplementation» и
  «myricetin» одной сущности равны, даже если claim не упоминает её в цитате;
- **одно имя на двух узлах решают `mentions` claim'а**: если среди упомянутых
  сущностей ровно одна владеет написанием, ключ — она; если ни одна или
  несколько — значение остаётся неразрешённым;
- **смешанный случай строгий**: разрешённая сторона против неразрешённой — это
  **не равно**, а не «сравним строки». Иначе «KD» (кетогенная диета) против «KD»
  (болезнь почек) без меншена дал бы ложное противоречие. Ложный пропуск лучше
  ложного срабатывания: матрица — это вопрос человеку, а не приговор;
- **неразрешённые с обеих сторон** сравниваются по нормализованному тексту
  (NFKC, свёрнутые пробелы, casefold) — ровно то, что матрица делала до
  сущностей; `insufficient_scope` и `supersession` не тронуты.

## 2. Живой замер

Гипотеза: «Does myricetin supplementation improve HDL-cholesterol in mice?»,
статья PMC11547919 (мета-анализ мирицетина), 16 проверенных claim'ов, 16
рёбер доказательства (1 `supports`, 3 `refutes`, 12 `neutral`), 120 пар.

| | contradiction | scope_difference | insufficient_scope | agree |
|---|---:|---:|---:|---:|
| **live** | **2** | 0 | 0 | 118 |
| без alias «HDL-cholesterol levels» | 0 | 2 | 0 | 118 |
| неоднозначное написание (2 узла) | 0 | 2 | 0 | 118 |

Два противоречия — это пары одного и того же исхода с противоположным
направлением:

1. «Myricetin supplementation did not significantly affect HDL-cholesterol
   levels» (`no_effect`, refutes) против «Excluding the first arm of the
   Nallappan et al. (2023) study led to a significant improvement in
   HDL-cholesterol levels» (`increase`, supports) — нулевой pooled-результат
   против положительного после исключения одного плеча;
2. «Myricetin doses below 100 mg/kg significantly reduced HDL-cholesterol»
   (`decrease`, refutes) против того же `increase`.

Это не два разных условия: система, вмешательство, исход и дизайн у пар
совпадают, различается только направление. Именно такую пару человек и должен
увидеть.

**Что делает канонизация.** Без alias'а обе пары — `scope_difference` с
причиной «outcome differs: HDL-cholesterol vs HDL-cholesterol levels»: старое
сравнение строк. То есть 2 из 2 противоречий получены именно каноническим
сравнением, а не совпадением написаний.

**Контроли (0 ложных):**

- **no-alias** — тот же корпус, alias удалён: 0 противоречий, те же две пары
  стали `scope_difference`; матрица не выдумывает сущность, которой нет;
- **ambiguous** — второй узел другого типа владеет тем же написанием: 0
  противоречий, `scope_difference`; неоднозначность не угадывается;
- **unit** — одно написание на двух сущностях → `scope_difference` с причиной
  «names different entities on each side»; разрешённая сторона против
  неразрешённой → `scope_difference`; `insufficient_scope` сохранён
  (существующие тесты не менялись).

## 3. Честность замера

- **рёбра доказательства ставил не CLI.** Ключа провайдера в среде не было,
  поэтому отношения 16 claim'ов оценил субагент харнесса (deepseek-v4.1-flash)
  по тому же правилу, что `select-evidence`: supports/refutes/neutral +
  обоснование. Прогон записан манифестом `m3-select-hdl` с
  `payload.kind = "selection"` и пометкой, что вызов был внешним; это не
  выдаётся за продуктовую дверь;
- **сущности предложены моделью, курированы до матрицы.** Hy4 Flash предложил
  записи по заголовку, аннотации и значениям фасетов; я оставил только
  настоящие синонимы (сокращения, которые статья определяет: HDL, BG, TC, TAG,
  T2DM) и выбросил описания условий, которые выдавались за alias'ы
  («CL-13 tumor growth» как синоним «tumor growth» — это разные исходы).
  Курирование шло **до** первого запуска матрицы, порядок зафиксирован в
  `bench/m3/run.py`;
- **покрытие меншенов неполное** (13 из 16 claim'ов). Пропуск меншена может
  понизить противоречие до `scope_difference` — это видно в no-alias контроле
  и является осознанной ценой строгого правила, а не багом.

## 4. Что это меняет

1. **Матрица теперь про субъекты, а не про написания.** «KD» = «ketogenic
   diet» — равенство, «KD» на двух сущностях — различие с причиной. Это и было
   обещание M3.
2. **Канонизация — данные, а не код.** Механизм alias'ов существовал
   (`attach_entity` сливает алиасы, конфликт имени — отказ); инкремент научил
   матрицу им пользоваться. Новых таблиц и миграций нет.
3. **Корпусу нужна сущностная работа.** На восьми статьях — 8 сущностей одного
   мирицетинового кластера; остальные статьи без словаря. Веха M3 (≥150
   claim'ов, ≥50 mentions, ≥5 refutes, 3 расхождения) требует расширить
   словарь и меншены на весь корпус — это следующий инкремент, не этот.

## 5. Проверки

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests        # All checks passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff format --check src tests  # 84 files formatted
UV_CACHE_DIR="$PWD/.uv-cache" uv run mypy src                    # 43 files, no issues
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q            # 1092 passed (+5)
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q  # 30 passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/golden/real/verify.py \
  --db /tmp/lise-real/real2.db                                   # 35/35, exit 0
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/m3/run.py \
  --db /tmp/lise-real/relevance.db --json bench/results-m3-2026-11-29.json  # 2 / 0 / 0
```

## 6. Где смотреть

- [src/lise/resolve.py](../../src/lise/resolve.py) — `_name_index`,
  `_canonical_node`, `_same_value`; [CONTRACT.md](../../CONTRACT.md) —
  `lise.resolve`.
- [bench/m3/run.py](../../bench/m3/run.py) — воспроизведение живого замера и
  контролей; [entities.json](../../bench/m3/entities.json) и
  [relations.json](../../bench/m3/relations.json) — входные данные.
- [bench/results-m3-2026-11-29.json](../../bench/results-m3-2026-11-29.json) —
  машинные сводки трёх прогонов.
