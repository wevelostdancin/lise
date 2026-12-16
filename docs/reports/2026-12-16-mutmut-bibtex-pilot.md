# 2026-12-16 — mutmut pilot на `src/lise/bibtex.py`

Ручной пилот мутационного тестирования, не CI-гейт.

- Инструмент: `mutmut 3.10.0`, `./scripts/mutation.sh`.
- Область: `src/lise/bibtex.py` (138 мутантов), тесты `tests/test_bibtex.py`.
- Команда: `uv run mutmut run`; результат: `uv run mutmut results`.

## Результат

| исход | мутантов |
|---|---:|
| killed | 109 |
| survived | 29 |
| timeout / error | 0 |

Mutation score: **109 / 138 = 79%**.

## Что показали выжившие

- **13 мутантов — ветка `paper_ids` в `export_bibtex`.** Её не покрывает ни один
  тест из `tests/test_bibtex.py` (и, судя по grep, вообще ни один тест);
  в web она используется (`lise_web/views.py`).
- **8 мутантов — формат и умолчания `render_bibtex`:** закрывающая `}`,
  завершающий `\n`, отсутствующие `title`/`year`. Тесты проверяют поля, но не
  целостность записи.
- **3 мутанта — текст сообщения о scope** (`the run pool`), не проверяется.
- **2 мутанта — `kind="paper"` в `by_topic`**, **2 — граница `limit`**
  (`limit > 0` vs `>= 0` при `limit == 0` дают пустой список — эквивалентные).
- **1 мутант — текст `ValueError`** про отсутствие scope.

Вывод: coverage 100% по файлу не означает силу тестов. Следующий шаг — тесты на
ветку `paper_ids`, проверка полного BibTeX-блока и умолчаний `title`/`year`.
