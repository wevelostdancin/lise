# LISE — повторный замер golden set новым промптом

**Сессия:** 29.11.2026. Промпт извлечения менялся дважды (обязательные пять
фасетов, затем «называй систему, а не класс»), а опубликованные числа M2
описывают старый `b16534a10428`. Замер: 8 golden-статей одним прогоном новым
промптом через продуктовый шов. Главное — **шов не потерял ни одного claim'а**:
гейт отверг 0 из 118.

---

## 1. Что мерили

Протокол прежний (`bench/golden/real/README.md`): 8 статей, 35 размеченных
claim'ов, `match_quotes="contains"`, `--no-extra`, квитанция — `arena`.
Отличие одно: ответы дал субагент hy4-flash (reasoning max), потому что ключа
провайдера в среде нет, а разбор шёл через `compile_extract_batch` — тот самый
шов, который теперь отвергает claim без пяти фасетов.

```bash
PYTHONPATH=src .venv/bin/python bench/golden/real/reprompt.py \
  --db /tmp/lise-real/real2.db --dir bench/golden/real/reprompt build
# ответы субагента: bench/golden/real/reprompt/<case>.answer.json
PYTHONPATH=src .venv/bin/python bench/golden/real/reprompt.py \
  --db /tmp/lise-real/real2.db --dir bench/golden/real/reprompt apply \
  --json bench/results-reprompt-2026-11-29.json
```

Промпт `c37be648f30f`, бюджет 20 (прежний), 3 из 8 промптов усечены — как и в
прогонах b20.

## 2. Числа

| прогон | модель | промпт | бюджет | matched | extra | direction F1 | study_type F1 |
|---|---|---|---:|---:|---:|---:|---:|
| b20 | deepseek | старый | 20 | **31** | 102 | 0.83 | 0.77 |
| b20b | deepseek | старый | 20 | 29 | 100 | 0.83 | 0.77 |
| hy4 base | hy4 | старый | 8 | 22 | 42 | 0.72 | 0.74 |
| **reprompt** | hy4 | новый | 20 | **25** | 93 | 0.63 | **0.80** |

Свободные фасеты, token F1 (терпимость к формулировке):

| фасет | hy4 старый | **новый** |
|---|---:|---:|
| intervention | 0.33 | **0.54** |
| outcome | 0.47 | **0.52** |
| system | 0.24 | **0.49** |
| sample_size | 0.44 | **0.58** |

**Гейт:** `rejected_total = 0` на всех 8 статьях. Модель заполнила пять
фасетов у каждого из 118 claim'ов; правило «без фасетов не пишем» не стоило ни
одного доказательства в этом прогоне.

**Цена правила:** точное совпадение `intervention` упало до 0.00. Причина
видна в парах: golden — «multispecies probiotic for 12 weeks», модель —
«multispecies (Lactobacillus, Bifidobacterium) probiotic vs placebo for 12
weeks». Значение стало точнее (назван компаратор), строка — не та же.
Token F1 при этом вырос 0.33 → 0.54, то есть формулировка не потеряна, а
уточнена.

## 3. Честность замера

- **один прогон.** Протокол требует 3–5 на конфигурацию; этот — указатель, а не
  приговор. Разброс одного промпта на 35 метках — ±4–7 claim'ов;
- **модель другая.** b20 мерили deepseek, которого нет среди доступных маршрутов;
  сравнение с b20 некорректно, сравнение с hy4 base (тот же hy4, бюджет 8) —
  корректно только по модели, но не по бюджету;
- **direction F1 0.83 → 0.63** — единственное ухудшение, и его нельзя списать
  на шум без второго прогона. В 4 парах модель назвала `mixed`/`unclear` там,
  где разметка видит одно направление; 17 из 21 произведённых значений верны;
- **M2 не переустановлена.** Критерии M2 (`study_type`/`direction` ≥0.70)
  мерялись на deepseek со старым промптом. Новый промпт на hy4 даёт
  `study_type` 0.80 (критерий взят) и `direction` 0.63 (не взят). Пока нет
  прогона deepseek новым промптом, старые числа M2 описывают не `main` — это
  записано в план.

## 4. Решение

Промпт остаётся: гейт не потерял ни одного claim'а, свободные фасеты стали
заметно ближе к формулировке текста, `study_type` вырос. `intervention` с
компаратором — намеренная цена: матрица сравнивает условия, и «пробиотик vs
плацебо» полезнее, чем «пробиотик». `direction` — открытый вопрос до второго
прогона; если 0.63 повторится, это регрессия промпта, а не модели.

## 5. Проверки

```bash
.venv/bin/ruff check bench/golden/real/reprompt.py   # All checks passed
.venv/bin/ruff format --check bench/golden/real/reprompt.py
PYTHONPATH=src .venv/bin/python bench/golden/real/reprompt.py ... apply
  # matched 25/35, extra 93, rejected_total 0
```

## 6. Где смотреть

- [bench/golden/real/reprompt.py](../../bench/golden/real/reprompt.py) — build/apply;
- [bench/golden/real/reprompt/](../../bench/golden/real/reprompt/) — ответы и манифест;
- [bench/results-reprompt-2026-11-29.json](../../bench/results-reprompt-2026-11-29.json) — квитанция.
