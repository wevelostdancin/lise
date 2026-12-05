# LISE — лексикон сокращений: длинная форма находит аббревиатуру

**Сессия:** 29.11.2026. Инкремент после WS3-b и M3: индекс искал ровно те
слова, что написали в вопросе. Вопрос «high-density lipoprotein» не находил
claim, который говорит «HDL-cholesterol», «beta-hydroxybutyrate» — claim с
«βHB», «3-oxoacid CoA-transferase 1» — claim с «OXCT1». Словарь сокращений
теперь читается из самого корпуса: имя сущности раскрывается в остальные имена
той же сущности, греческие буквы получают латинское написание.

---

## 1. Что сделано

| часть | что | где |
|---|---|---|
| словарь | `fold` (NFKC, casefold, β→beta), `phrase` (имя как фраза FTS5), `synonyms` (имя → имена того же узла), `query_extras` (имена в запросе + греческие пары) | [src/lise/lexicon.py](../../src/lise/lexicon.py) |
| поиск | `find_claims`/`find_papers` добавляют `query_extras` **только во второй ярус** (OR); строгий AND остаётся словами запроса | [src/lise/store.py](../../src/lise/store.py) |
| замер | 8 запросов, из которых 5 написаны длинной формой, которой в пуле claim'ов нет | [bench/golden/real/abbrev_eval.py](../../bench/golden/real/abbrev_eval.py) |
| правило | в `CONTRACT.md` раздел `lise.lexicon` и правило `lise.store` | [CONTRACT.md](../../CONTRACT.md) |

Правила словаря:

- **источник — индекс имён корпуса, а не словарь в коде**: раскрытие работает
  только там, где сущности уже заведены; без них длинная форма по-прежнему не
  находится (это проверяется тестом и режимом `--no-expansion`);
- **имя, которое делят два узла, выбрасывается**: раскрытие угадало бы, какую
  сущность имел в виду запрос, а неверный синоним хуже его отсутствия;
- **расширение не меняет AND**: строгий ярус — ровно слова запроса, синонимы
  живут только в OR, поэтому ранжирование не размывается;
- **греческие буквы — пары, а не транслитерация индекса**: запрос «beta»
  получает токен «β», запрос «β» — «beta»; индекс не переписывается.

## 2. Замер

Восемь запросов; попадание — ожидаемый claim в top-10 (маркер в тексте):

| запрос | rank с расширением | было |
|---|---:|---:|
| type 2 diabetes mellitus | 1 | — |
| 3-oxoacid CoA-transferase 1 | 1 | — |
| high-density lipoprotein | 1 | — |
| beta-hydroxybutyrate | 2 | — |
| β-hydroxybutyrate dehydrogenase | 1 | — |
| von Willebrand factor | 1 | 1 |
| ketogenic diet | 1 | 1 |
| T2DM | 1 | 1 |

**hit@10: 8/8 с расширением против 3/8 без него.**

Регрессии на размеченном наборе нет, а ранжирование даже улучшилось:

| метрика (35 вопросов) | WS3-b | сейчас |
|---|---:|---:|
| recall@10 по цитате | 31/35 = 0.886 | **31/35 = 0.886** |
| recall@10 по разметке | 35/35 = 1.0 | **35/35 = 1.0** |
| MRR@10 | 0.854 | **0.882** |
| precision@10 (потолок 0.197) | 0.189 | **0.191** |
| статья top-1 | 35/35 | **35/35** |

Прирост MRR объясним: длинные формы в вопросах теперь находят claim'ы, которые
раньше поднимались только по общим словам, — первое релевантное поднимается
выше.

## 3. Trigram: измерен и не построен

Идея из разведки предлагала `tokenize='trigram'` для подстрочных вариантов.
Проверено на тех же восьми запросах на копии корпуса: **3/8 с trigram, ровно
как без него**. Причина структурная: trigram ищет подстроку, а «βHB» и
«beta-hydroxybutyrate» не имеют общих трёхграмм; то, что trigram мог бы дать
(«hydroxybutyrate» внутри «β-hydroxybutyrate»), `unicode61` уже даёт после
разбиения по дефису. Второй индекс (и миграция схемы) не куплен без замера.

## 4. Честность

- **зависимость от словаря**: расширение — не магия, а данные. В корпусе, где
  сущности не заведены, длинная форма не находится; это видно в
  `abbrev_eval.py --no-expansion` (3/8) и закреплено тестом
  `test_find_claims_needs_the_entity_to_expand_a_long_form`;
- **неоднозначность не угадывается**: имя на двух узлах выпадает из словаря;
- **цена**: индекс имён читается на каждый запрос (полный `all_entity_names`);
  на сотнях имён это доли миллисекунды, на десятках тысяч — отдельное решение с
  замером, что и записано в контракте;
- **AND не тронут**: расширение не может «дотянуть» claim, который не содержит
  ни одного слова запроса, если совпадение было только по синониму — оно
  приходит во втором ярусе и ранжируется bm25.

## 5. Проверки

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests        # All checks passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff format --check src tests  # 86 files formatted
UV_CACHE_DIR="$PWD/.uv-cache" uv run mypy src                    # 44 files, no issues
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q            # 1102 passed (+10)
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q  # 30 passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/golden/real/verify.py \
  --db /tmp/lise-real/real2.db                                   # 35/35, exit 0
uv run python bench/golden/real/abbrev_eval.py \
  --db /tmp/lise-real/relevance.db --out bench/results-abbrev-2026-11-29.json  # 8/8 vs 3/8
```

## 6. Где смотреть

- [src/lise/lexicon.py](../../src/lise/lexicon.py) — словарь;
  [src/lise/store.py](../../src/lise/store.py) — расширение во втором ярусе.
- [CONTRACT.md](../../CONTRACT.md) — `lise.lexicon`, правило `lise.store`.
- [bench/results-abbrev-2026-11-29.json](../../bench/results-abbrev-2026-11-29.json) —
  замер сокращений; [bench/results-relevance-2026-11-29.json](../../bench/results-relevance-2026-11-29.json) —
  контроль на 35 вопросах.
