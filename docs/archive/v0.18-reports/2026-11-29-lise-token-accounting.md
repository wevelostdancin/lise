# LISE — токены за matched (P3 из аудита Cogentic)

**Сессия:** 29.11.2026, продолжение [P1](2026-11-29-lise-falsification-record.md) и
[аудита Cogentic](2026-11-29-cogentic-audit.md), §5 P3.
**Маршрут:** superpowers (TDD → verification).

Цена в деньгах **не считается** — ни в коде, ни в отчётах. Провайдер отдаёт
usage, а не тариф, и придуманный unit cost нельзя проверить по корпусу. Единица
измерения — токен; отчёт — токены на matched claim.

---

## 1. Что сделано

| файл | что |
|---|---|
| [src/lise/eval.py](../../src/lise/eval.py) | `token_usage(store, run_ids)`: суммы из манифестов `corpus_runs`, `missing`/`without_usage`, без цены |
| [src/lise/cli.py](../../src/lise/cli.py) | `lise eval tokens --db DB --run-id R ...` |
| [bench/golden/real/tokens.py](../../bench/golden/real/tokens.py) | читает run_id из батчей каталога, зовёт `token_usage`, делит на `--matched`; расхождение — отказ |
| [bench/SCORECARD.md](../../bench/SCORECARD.md) | строка «токены за matched» и ADR «цена не считается» |
| [CONTRACT.md](../../CONTRACT.md) | `lise.eval` и `lise.cli`: сигнатура, отчёт, семантика missing/without_usage |
| [README.md](../../README.md), [bench/README.md](../../bench/README.md) | команда и правило единицы |

Повтор id в `run_ids` считается один раз: один ран — один вызов. Манифест без
usage попадает в `without_usage`, отсутствующий — в `missing`: ноль читается
как отсутствие, а не как бесплатный вызов.

## 2. Замер

Три конфигурации одного промпта на одних восьми статьях (`contains --no-extra`,
golden 35 claim'ов), манифесты — `/tmp/lise-real/real2.db`:

| конфигурация | батчей | prompt | completion | всего | matched | токенов на matched |
|---|---:|---:|---:|---:|---:|---:|
| budget | 8 | 71 499 | 52 014 | 123 513 | 25 | **4 940.5** |
| v7 | 8 | 72 083 | 46 836 | 118 919 | 25 | **4 756.8** |
| v7b | 8 | 72 083 | 51 035 | 123 118 | 18 | **6 839.9** |

Сводка: [bench/results-tokens-2026-11-29.json](../../bench/results-tokens-2026-11-29.json).

**Что это показывает.** v7 и v7b — один и тот же промпт; вход почти одинаков
(72 083 prompt-токена в обоих), разница — в completion (46 836 против 51 035) и
в matched (25 против 18). То есть токены на matched здесь измеряют **разброс
ответа**, а не стоимость конфигурации: 4 757 и 6 840 при разнице входа в 0.
Это тот же вывод, что в [исследовании разброса](2026-11-29-lise-ws3-prompt-variants.md):
один прогон на n = 35 не различает конфигурации, и отношение токен/результат
тоже требует повторов.

## 3. Проверки

`~bash
.venv/bin/ruff check src tests bench/golden/real/tokens.py   # All checks passed
.venv/bin/ruff format --check src tests                      # 94 files
.venv/bin/mypy src                                           # 48 files, no issues
.venv/bin/python -m pytest tests/ -q                         # 1181 passed
`~

Живой прогон скрипта на трёх каталогах даёт числа таблицы; повторный прогон
даёт тот же JSON (никакого времени и путей, кроме `--runs`, в отчёте нет).

Тесты (поведение):

- `test_token_usage_sums_the_manifests_and_names_the_missing` — суммы,
  `missing`, `cached`, отсутствие ключей `spend_usd`/`price`, дедуп id;
- `test_token_usage_names_a_run_without_usage`;
- `test_the_eval_tokens_command_prints_the_usage`.

## 4. Чего нет и почему

- **Нет `spend_usd`.** Колонка в схеме остаётся нулевой: цена зависит от
  тарифа провайдера и меняется без изменения корпуса, поэтому её нельзя
  перепроверить по данным. Токен — проверяемая единица, деньги — нет.
- **Нет разбивки cached/uncached по токенам.** Манифест хранит только
  `prompt_tokens`/`completion_tokens`; считать скидку за кэш не на чем.
- **Нет автоматического join с матчером.** `--matched` передаёт вызывающий;
  скрипт не угадывает режим (`exact`/`contains`/`overlap`) и не прячет
  знаменатель.
- **Ratio не равен «токены на истинную находку».** 35 — размеченная выборка,
  а не полный набор фактов статьи; метрика сопоставима только между прогонами
  на одном golden set и одном матчере.

## 5. Дальше

1. Каждый отчёт извлечения — четвёркой `(matched, extra, прогоны, токены)`;
   строка SCORECARD уже есть.
2. Записать M5-отчёты через `record_falsification` (P1) и приложить их токены
   тем же `eval tokens` — тогда у отрицательных результатов появится цена.
