# LISE — M4: продуктовый novelty и второй заход в кластеры

**Сессия:** 29.11.2026. Шов `lise.novelty` построен (отдельный коммит), затем
второй заход в данные: +6 статей, +89 claim'ов. Кластер KD | tumor growth вырос
всего на один claim — и это главный результат: дело не в числе статей, а в
формулировке исхода.

---

## 1. Продуктовый шов

- [src/lise/novelty.py](../../src/lise/novelty.py): `prior_claims` (кластер +
  cutoff), `build_novelty_prompt`, `parse_novelty`, `prepare_novelty` /
  `report_novelty` / `judge_novelty`, три варианта вопроса;
- CLI `lise novelty --claim ID [--as-of DATE] [--variants N]`, read-only;
- 16 тестов, CONTRACT раздел `lise.novelty`. Коммит `6c2ad02`.

## 2. Второй заход в кластеры

6 статей CC BY (2015–2024), отобранных по abstract-запросу «ketogenic diet +
tumor + mice», ингест в `expanded.db`, извлечение hy4-flash max:

| | |
|---|---:|
| статей добавлено | 6 |
| claim'ов добавлено | **89** |
| гейт отверг | **0** |
| корпус | **22 статьи, 365 claim'ов** |

Статьи специально взяты с отрицательными находками (KD не влияет на
медуллобластому, минимально влияет на опухоль печени, ускоряет рак яичников) —
это то, из чего делается настоящий prior art.

## 3. Что стало с кластером

| | до | после |
|---|---:|---:|
| claim'ов в KD\|tumor growth | 18 | **19** |
| статей | 6 | 6 |
| даты | 2016–2026 | **2015–2026** |

**89 новых claim'ов дали кластеру один.** Причина та же, что и в прошлый раз:
кластер собирается по вхождению имени сущности в значение фасета, а новые
работы пишут исход как «tumor weight», «bioluminescence», «ID8 tumor growth»
или конкретную модель. Строгий матчер их не берёт, и это правильное поведение:
«tumor weight» — не «tumor growth», а склеивать их без словаря исходов — гадать.

## 4. Живой прогон novelty

Три claim'а PMC13773271 (2026-11-16), у каждого **5 более ранних** claim'ов
кластера (2015–2026). Продуктовый шов, три варианта, ответы субагента
hy4-flash max:

| claim | статус | stability |
|---|---|---:|
| KD did not slow B16-F10 / MyC-CaP | **contested** | 1.0 |
| KD modestly slowed CL-13 | **known** | 1.0 |
| MyC-CaP grew faster on KD | **contested** | 1.0 |

**mean stability = 1.0**; `known 1 / contested 2 / novel 0`. Судья опирается на
даты и направления: «2015-06-08 и 2016-05-13 сообщают замедление, 2018 — нет,
значит спорно».

Квитанция: [results-m4-novelty-2026-11-29.json](../../bench/results-m4-novelty-2026-11-29.json);
прогон: [bench/m4/product_live.py](../../bench/m4/product_live.py).

## 5. Честность замера

- **false-novel по-прежнему не измерим**: ни одного `novel`, а меток «находка
  уже известна» нет. 0/0 — не ноль процентов;
- **n = 3 claim'а**, priors по 5 — это проверка механики, не приёмка M4;
- **кластер вырос на 1**, хотя корпус — на 89: расширение само по себе не
  создаёт сравнимых условий;
- судейство моделью, не человеком.

## 6. Что это меняет

1. **Механика M4 продуктовая и стабильная.** `lise novelty` работает на
   реальных данных, вердикт не зависит от порядка и формулировки.
2. **Узкое место окончательно названо: словарь исходов.** Пока «tumor growth»,
   «tumor weight» и «bioluminescence» — разные условия, кластер не растёт от
   новых статей, а prior art остаётся на 19 claim'ах.
3. **Следующий ход** — контролируемый словарь исходов (закрытый список вроде
   `STUDY_TYPES`, значение фасета выбирается из него, свободный текст остаётся
   рядом), затем переизвлечение и замер: сколько claim'ов попадает в кластер и
   растёт ли `false-novel` до измеримого знаменателя.

## 7. Проверки

```bash
.venv/bin/ruff check src tests bench/m4/product_live.py   # All checks passed
.venv/bin/mypy src                                        # 48 files, no issues
.venv/bin/python -m pytest tests/ -q                      # 1157 passed
PYTHONPATH=src .venv/bin/python bench/m4/product_live.py --db /tmp/lise-real/expanded.db \
  --dir bench/m4/live2 apply --json bench/results-m4-novelty-2026-11-29.json  # stability 1.0
```

## 8. Где смотреть

- [src/lise/novelty.py](../../src/lise/novelty.py) — шов;
- [bench/m4/product_live.py](../../bench/m4/product_live.py) — прогон build/apply;
- [bench/m4/live2/](../../bench/m4/live2/) — ответы судьи;
- [CONTRACT.md](../../CONTRACT.md) — раздел `lise.novelty`.
