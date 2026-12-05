# LISE — расширение корпуса: +6 статей, +113 claim'ов, субстрат не появился

**Сессия:** 29.11.2026. Шаг 2 после повторного замера golden set: расширить корпус,
чтобы разблокировать M4, M6 и третье расхождение. Корпус вырос, гейт не потерял
ни одного claim'а — но prior-art субстрат остался пустым, и причина теперь
названа точно: **сравнение фасетов строками**, а не сущностями.

---

## 1. Что сделано

| шаг | что | результат |
|---|---|---|
| отбор | Europe PMC: `TITLE:"ketogenic diet"` + tumor, `OPEN_ACCESS:y`, CC BY | 6 статей 2016–2021 |
| ingest | `lise ingest` в копию корпуса (`expanded.db`) | 6/6 full text, 0 metadata-only |
| извлечение | продуктовый промпт `c37be648f30f`, субагент hy4-flash max | **113 claim'ов, 0 отвергнуто гейтом, 0 цитат мимо** |
| судейство | `lise.select` промпт, субагент mimo max | 32 ребра: 14 supports, 3 refutes, 15 neutral |
| замер | `facet_gap`, `prior_art` на `expanded.db` | см. §2 |

Инструмент: [bench/m6/expand.py](../../bench/m6/expand.py) — build/apply
извлечения и `select-build`/`select-apply` для рёбер. Промпты не коммитятся
(собираются из корпуса), ответы и манифесты — да.

Одна из шести статей (PMC7533860) оказалась не про опухоли: крысиная модель
Альцгеймера, 0 отобранных claim'ов. Остальные пять — мышиные опухолевые модели.

## 2. Числа

| метрика | было | стало |
|---|---:|---:|
| статей | 10 | **16** |
| claim'ов | 163 | **276** |
| полных пять фасетов | 70 (43 %) | **183 (66 %)** |
| evidence кето-гипотезы | 50 | **82** |
| relations (supports/refutes/neutral) | 9 / 7 / 34 | **23 / 10 / 49** |
| пар в матрице | 1225 | **3321** |
| contradiction | 0 | **0** |
| scope_difference | 63 | **230** |
| prior-art ключей, пересекающих статьи | 0 | **0** |

Prior art на расширенном корпусе (257 точных ключей, 249 «finding», 240
«pair», 11 канонических) — **ни один ключ не пересекает две статьи или две
даты**: [results-m6-expanded-prior-art-2026-11-29.json](../../bench/results-m6-expanded-prior-art-2026-11-29.json).

## 3. Почему субстрат не появился

Правило специфичности (M5-эпохи, `c37be648f30f`) сработало сильнее, чем
ожидалось: значения фасетов теперь называют **плечо и компаратор**, а исход —
точное измерение:

- `intervention`: «metronomic CP combined with LCT-MCT8 KD vs CTRL, LCT or
  LCT-MCT10 KD», «KD compared with ND», «KD-R + DON versus KD-R»;
- `outcome`: «growth of transgenic melanoma (RET)», «bioluminescence photon
  score», «percentage of Ki-67 proliferating cells».

В старом корпусе было «ketogenic diet» и «tumor growth» — строки совпадали
внутри статьи. Теперь каждая статья формулирует свои условия по-своему, и
строковое равенство не срабатывает **ни разу** даже на паре
(intervention, outcome). Расширение корпуса было необходимым, но не достаточным:
матчер, а не объём — вот что стоит между M4 и его числами.

Матрица это подтверждает: scope_difference вырос 63 → 230, contradiction
остался 0. Это не деградация, а более честная картина: условия стали точнее,
и различий стало видно больше.

## 4. Что это меняет

1. **Третье расхождение по-прежнему недостижимо** — и теперь ясно, что дело не
   в числе статей (16 достаточно, чтобы перекрыться по теме), а в том, что
   «одинаковые условия» нельзя установить равенством строк.
2. **M4 по-прежнему `blocked`, но причина уточнена:** не «мало статей», а
   «фасеты не канонизируются». Разблокировка — вариант B из первого разбора:
   значение фасета → сущность (`ketogenic diet` → CURIE), плюс разбор
   «X versus Y» на плечо и компаратор, чтобы сравнивать плечи, а не фразы.
3. **M6 ближе:** 16 статей из 50, отчёт-бандл работает; механический остаток —
   объём, а не новый код.

## 5. Честность замера

- **одно извлечение на статью**, модели hy4-flash; протокол 3–5 прогонов не
  соблюдён — числа указывают, а не приговаривают;
- **судейство моделью** (mimo), не человеком; 0 отобранных у одной статьи —
  осознанный отказ, а не сбой;
- **корпус в копии** `/tmp/lise-real/expanded.db`: прежние квитанции (163
  claim'а) остаются воспроизводимыми на исходной БД;
- **ingest шёл по сети** (Europe PMC, CC BY), лицензии проверены политикой
  ингеста.

## 6. Проверки

```bash
.venv/bin/ruff check bench/m6/expand.py             # All checks passed
PYTHONPATH=src .venv/bin/python bench/m6/expand.py --db /tmp/lise-real/expanded.db \
  --dir bench/m6/expand apply                        # 113 claims, 0 rejected
PYTHONPATH=src .venv/bin/python bench/m3/facet_gap.py --db /tmp/lise-real/expanded.db
  # 276 claims, 183 complete; keto: 82 claims, 0 contradictions, 230 scope
PYTHONPATH=src .venv/bin/python bench/m3/prior_art.py --db /tmp/lise-real/expanded.db
  # verdict: no prior-art substrate
```

## 7. Где смотреть

- [bench/m6/expand.py](../../bench/m6/expand.py) — весь конвейер расширения;
- [bench/m6/expand/](../../bench/m6/expand/) — ответы извлечения и судейства;
- [results-m6-expanded-facets-2026-11-29.json](../../bench/results-m6-expanded-facets-2026-11-29.json) — матрица и полнота;
- [results-m6-expanded-prior-art-2026-11-29.json](../../bench/results-m6-expanded-prior-art-2026-11-29.json) — субстрат.
