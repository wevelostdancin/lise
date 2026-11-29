# LISE — запись фальсификации (P1 из аудита Cogentic)

**Сессия:** 29.11.2026, продолжение
[аудита статьи Cogentic](2026-11-29-cogentic-audit.md), §5 P1.
**Маршрут:** superpowers (TDD → verification); дизайн — mimo (max), инвентаризация
точек касания — hy4 flash (max), оба только читали.

---

## 1. Что сделано

Фальсификация перестала исчезать вместе с терминалом. Отчёт теперь можно
записать: он уходит в `ArtifactStore`, в журнал аудита — одна строка, корпус не
меняется.

| файл | что |
|---|---|
| [src/lise/falsify.py](../../src/lise/falsify.py) | `RECORD_ACTION`, `record_falsification`, `attempts`; модульная строка «запись — единственная opt-in запись» |
| [src/lise/kernel.py](../../src/lise/kernel.py) | `LiseStore.audit_by_action(action, limit=None)` и реализация; схема осталась v7 |
| [src/lise/cli.py](../../src/lise/cli.py) | `falsify --record [--artifacts DIR] [--run-id R]`, команда `attempts --hypothesis H [--artifacts DIR] [--limit N]` |
| [CONTRACT.md](../../CONTRACT.md) | `lise.falsify`, `lise.kernel`, `lise.cli`: сигнатуры, правила, семантика записи |
| [README.md](../../README.md) | две команды в блоке CLI и абзац о том, что именно пишется |
| тесты | [tests/test_falsify.py](../../tests/test_falsify.py): +16; [tests/test_kernel.py](../../tests/test_kernel.py): +1; [tests/test_l1_adversarial.py](../../tests/test_l1_adversarial.py): whitelist протокола |

Формат строки аудита — контракт, а не случайность:

```text
falsification <hypothesis_id> <sha256> counterexamples=<n>
```

Читатель журнала (`lise audit`) видит предложение; парсер `attempts` принимает
только эту форму и строку, которую сам не писал, отбрасывает — переименованное
действие или ручная правка журнала не станут «попыткой».

## 2. Решения

**Audit как индекс, без схемы v8.** Отдельная таблица записей была бы честнее
по модели, но ради десятков строк это лишняя миграция. Замер: 10 000 строк
действия читаются за **12.0 ms** — для CLI приемлемо. Триггер пересмотра —
100k строк или фильтр по гипотезе в SQL: тогда `subject_id`/отдельная таблица и
v8, но не раньше.

**Два ключа идентичности: content address и run_id.** Тот же отчёт, записанный
дважды, даёт `recorded: false` и одну строку; другой ответ без `run_id` —
вторая попытка, а не правка первой. Явный `run_id` закрепляет запись за раном:
второй ответ под ним (для той же гипотезы) — повтор. Один `run_id` может
покрывать разные гипотезы, поэтому дедуп сначала фильтрует строки по гипотезе
и только потом сверяет digest или ран. Сверка и вставка — в одной
`write_transaction`, иначе два процесса могли бы вставить дубль.

**Id — один токен, парсер якорный.** `hypothesis_id` с пробелом или управляющим
символом отвергается при записи, и запись для гипотезы, которой нет в корпусе,
тоже: иначе строка аудита станет нечитаемой и отчёт окажется «сохранённым»,
но недостижимым из гипотезы. `attempts` разбирает строку по якорному шаблону
`falsification <id> <sha256> counterexamples=<n>` и на нечитаемой строке этого
действия падает с `ValidationError`, а не пропускает её: молчаливый пропуск
превращает запись в ложь о сохранности.

**Запись по умолчанию в `<db>.artifacts`, чтение — только по явному
`--artifacts`.** Так уже устроены другие команды: пишущие (`extract-claims`,
`ingest`) имеют дефолтный путь, читающие (`check`, `investigate`) — нет.
`attempts` без хранилища отдаёт digest, дату, run и число контрпримеров; с ним
— отчёт или `problem`, если артефакт пропал.

**Пустой список контрпримеров — валидная запись.** «В корпусе нет
опровержения» — результат, который стоит сохранить; именно его чаще всего
теряли.

## 3. Проверки

```bash
.venv/bin/ruff check src tests          # All checks passed
.venv/bin/ruff format --check src tests # 94 files already formatted
.venv/bin/mypy src                      # 48 files, no issues
.venv/bin/python -m pytest tests/ -q    # 1178 passed in 8.22s
```

Новые тесты (поведение, не реализация):

- `test_record_keeps_the_report_out_of_the_corpus` — артефакт, строка аудита,
  отчёт round-trip, число рёбер и версий гипотезы не изменилось;
- `test_recording_the_same_report_twice_keeps_one_attempt`;
- `test_a_different_answer_is_recorded_as_a_second_attempt`;
- `test_attempts_lists_only_this_hypothesis_newest_first`;
- `test_attempts_without_a_store_keeps_metadata_only`;
- `test_attempts_names_a_missing_artifact`;
- `test_the_falsify_command_records_when_asked`,
  `test_recording_defaults_to_the_database_artifacts`,
  `test_the_attempts_command_prints_recorded_attempts`,
  `test_attempts_refuses_an_unknown_hypothesis`;
- `test_the_same_run_id_keeps_one_record_even_when_the_answer_changes`,
  `test_one_run_id_can_span_two_hypotheses`;
- `test_record_refuses_a_hypothesis_id_with_whitespace`,
  `test_record_refuses_an_unknown_hypothesis`,
  `test_attempts_refuses_an_unreadable_record_row`;
- `test_attempts_with_a_zero_limit_lists_nothing`;
- `test_audit_by_action_filters_and_keeps_newest_first`.

Живой смоук (не тест, ручная проверка вывода):

```text
hyp 44200650… first True second False
attempts --artifacts: count=1, report.test="repeat", problem=null
attempts без --artifacts: report=null, artifact=53cd0af7…, run_id="r1"
audit --limit 2: record_falsification falsification 44200650… 53cd0af7…
```

## 4. Что осознанно не сделано

- **Никакого ребра `refutes` и смены статуса.** M5 показал, что все три
  контрпримера — claim'ы, уже лежавшие в evidence; запись фиксирует формулировку,
  а не открытие. Автопромоушен записал бы мнение модели как факт.
- **Нет манифеста рана на каждый вызов falsify.** Токены `RawExtraction` в отчёт
  не попадают; это отдельный инкремент (P3 аудита — цена за единицу).
- **Нет пагинации `attempts` глубже `--limit`.** Десятки записей на гипотезу —
  текущая реальность; курсор понадобится вместе с SQL-фильтром.
- **Нет шифрования/редакции отчёта.** Пишется то, что вернула модель; это
  доказательный текст, а не секрет. Правило «внешний текст — данные» соблюдено:
  отчёт не исполняется, а читается.

## 5. Риски

| риск | что делает | когда проявится |
|---|---|---|
| формат строки аудита — контракт | якорный парсер + отказ на нечитаемой строке: смена формата ломает `attempts` громко, а не молча | при смене формата: нужен bump `RECORD_ACTION` или миграция чтения |
| неограниченный скан журнала | 12 ms/10k строк; 100k — ~120 ms на вызов | при росте журнала; лечится индексом/колонкой в v8 |
| потеря артефакта | метаданные остаются, отчёт — нет; `problem` называет причину | при чистке диска; `attempts` не падает |
| размер отчёта | не ограничен: модель может вернуть длинные строки, они уйдут в артефакт | при аномальном ответе; артефакт это выдержит, но лимит стоит добавить вместе с P3 |

Гонка дедупа закрыта: сверка и вставка идут в одной `write_transaction`. Дубль
возможен только при разных `run_id` и разном ответе — это и есть две попытки.

## 6. Дальше

1. Записать существующие отчёты M5 ([bench/m5/live](../../bench/m5/live)) через
   `record_falsification` и проверить, что `attempts` отдаёт три попытки — это
   первый реальный корпус записей, а не тестовая фикстура.
2. P3 аудита: `tokens / matched` в отчётах бенча и заполнение `spend_usd`, чтобы
   «O(100) вызовов» в чужих статьях и «8 вызовов на конфигурацию» у lise
   измерялись одной линейкой.

## 7. Ревью

Две итерации mimo (max), обе — только чтение и советы:

1. **GO** с обязательной правкой: идемпотентность только по content address
   нарушала приёмку «повтор с тем же `run_id`» — второй ответ под тем же раном
   создавал бы вторую строку. Внесено: сверка по `run_id` для той же гипотезы
   и одна транзакция на сверку+вставку.
2. **NO-GO** на контракт `detail`: он читался обратно разбором строки, а
   `hypothesis_id` проверялся лишь на непустоту — id с пробелом давал
   записанную, но нечитаемую строку. Внесено: id — один токен без пробелов и
   управляющих символов, гипотеза обязана существовать, парсер якорный,
   нечитаемая строка — отказ.

Nice-to-have ревью отклонены сознательно: JSON в `detail` сделал бы журнал
нечитаемым (строчный формат уже задокументирован как контракт), лимит размера
отчёта отложен до P3.
