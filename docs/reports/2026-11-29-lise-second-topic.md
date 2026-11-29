# LISE — вторая тема: omega-3 и депрессия

**Сессия:** 29.11.2026. Шаг 5 плана: проверить, что корпусный скачок не только
про кетодиету.

**Маршрут:** superpowers (ingest → extract → verification); извлечение —
deepseek, novelty — hy4 + mimo.

---

## 1. Что сделано

Запрос в OpenAlex: «omega-3 supplementation major depressive disorder randomized
controlled trial», фильтры `is_oa, has_doi, has_pmcid, type:article`.

| шаг | результат |
|---|---|
| поиск + инжест | 24 запрошено, **16 полных текстов**, 7 пропущено политикой, 1 ошибка |
| извлечение | **16/16 статей, 160 claim'ов**, 0 отказов |
| сущности | 9 курированных сущностей темы, **175 mentions** |
| кластеры | **54/160 claim'ов** с кластером, 9 ключей, **5 пересекают статьи**, **32 claim'а с prior art** |
| крупнейший кластер | omega-3 → clinical_outcome: **33 claim'а, 8 статей** |
| novelty | 12 claim'ов с prior: **novel 4, known 2, contested 3, unstable 2**, ошибка 1, согласие 0.909, **false-novel 3/4** |

## 2. Главный вывод: инжест и извлечение темо-слепы, сущности — нет

После инжеста и извлечения в новой базе было **0 кластеров**: `cluster_key`
ищет плечо интервенции среди сущностей корпуса, а у второй темы их не было.
Это не баг ingestion — это граница продукта: **слой сущностей пока
курируется под тему**.

После 9 курированных сущностей (`omega-3 fatty acids`, `EPA`, `DHA`,
`major depressive disorder`, `depressive symptoms`, `placebo`,
`antidepressant`, `remission`, `treatment response`) появились 54
кластеризованных claim'а и 5 ключей, пересекающих статьи. То есть механизм
переносится, но требует темо-специфичного словаря.

## 3. Novelty на второй теме

12 claim'ов с prior art, hy4 + mimo, reasoning `low`:

| итог | claim'ов |
|---|---:|
| known | 2 |
| contested | 3 |
| novel | 4 |
| unstable | 2 |
| ошибка | 1 |
| **false-novel** | **3 из 4 (75 %)** |

Три false-novel — та же болезнь, что на кето, но в других формах:

- **анализ, а не находка (2):** «FADS SNP-анализ воспроизвёл направление и
  величину» и « omission rs174564 ослабило эффект до нуля» — судья справедливо
  говорит `novel`, потому что такого анализа в prior'ах нет, но эффект
  omega-3 на MDD уже известен;
- **другое вмешательство (1):** «adequate antidepressant dosing увеличил шансы
  MADRS-ответа» — кластер сматчил `antidepressant`, а не omega-3; судья снова
  прав про конкретную находку, метрика — про кластер.

То есть 75 % вместо 100 % на кето — не «вторая тема лучше», а другой состав
claim'ов; механизм ложной новизны тот же: **ключ грубее claim'а**, только
формы другие (анализ, компаратор, конечная точка).

## 4. Чего это не доказывает

- 16 статей — меньше плана (20–30), и это один запрос;
- 106 из 160 claim'ов остались без кластера: 9 сущностей покрывают не всё;
- novelty — 12 claim'ов, один прогон, low effort; stability не измерялась;
- матрица противоречий на второй теме не строилась: нет гипотезы и рёбер
  доказательств, а без них `contradiction_matrix` — это не замер, а ноль.

## 5. Что это меняет в плане

1. **Вторая тема не закрыта, но начата:** инжест и извлечение переносятся,
   слой сущностей — ручной и обязательный.
2. **Перед 20–30 статьями** нужно либо расширить словарь темы, либо прогнать
   онтологическую привязку (`lise.grounding`) и посмотреть, сколько имён
   закроется автоматически.
3. **M4-вывод подтверждён на втором домене:** false-novel — про грубость
   ключа, а не про модель. Это усиливает предложение
   [ключа v2](../plans/2026-11-29-novelty-key-v2.md).

## 6. Воспроизведение

```bash
set -a; . ./.env.local; set +a
.venv/bin/python bench/m6/search_ingest.py --db /tmp/lise-real/second.db \
  --query "omega-3 supplementation major depressive disorder randomized controlled trial" \
  --limit 24 --session second
.venv/bin/python bench/m6/extract_new.py --db /tmp/lise-real/second.db \
  --session second --model deepseek/deepseek-v4.1-flash-1017 --workers 2
.venv/bin/python bench/m6/second_topic.py --db /tmp/lise-real/second.db \
  --entities bench/m6/entities-omega.json
.venv/bin/python bench/m6/cluster_census.py --db /tmp/lise-real/second.db \
  --json bench/results-second-clusters-2026-11-29.json
```

## 7. Проверки

```bash
.venv/bin/ruff check src tests                 # All checks passed
.venv/bin/ruff format --check src tests        # 96 files already formatted
.venv/bin/mypy src                             # 49 files, no issues
.venv/bin/python -m pytest tests/ -q           # 1241 passed
```

Кода продукта шаг не менял: новые файлы — bench-скрипт и словарь темы.
