# Lise

**Независимый open-source пакет: типизированная память исследовательского
корпуса по научной литературе. Nothing enters the corpus without the evidence
it came from.**

Lise хранит статьи, прочитанные из них утверждения, методы и гипотезы вместе с
доказательством. Через месяц после сессии можно ответить на вопросы «откуда
это взялось?» и «какое доказательство это подтверждает?».

## Чем отличается

Обычная заметка о литературе теряет источник. В Lise утверждение имеет
**проверяемое доказательство**:

- **точные смещения** (`quote_offsets`) связывают дословную цитату с её местом
  в исходном тексте: `end - start == len(quote)`;
- **citation token** детерминированно вычисляется из статьи, смещений и цитаты —
  выдуманный идентификатор не попадёт в отчёт;
- **проверка отзыва статьи**: claim к отозванной статье отклоняется, а при
  закрытии гипотезы отзыв перепроверяется;
- **история гипотезы append-only**: каждая смена статуса — новая версия.

Гипотеза становится supported/refuted только при наличии ребра нужного relation
и перепроверки отзыва; blocked всегда несёт причину.

Публичные сигнатуры зафиксированы в [CONTRACT.md](CONTRACT.md).

## Установка

```bash
uv sync --extra dev
uv run pytest tests/ -q
```

Runtime-зависимостей нет: только стандартная библиотека Python 3.11+.

## Быстрый старт

```python
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper
from lise.service import (
    add_evidence, attach_claim, attach_paper, citecheck,
    create_hypothesis, update_hypothesis,
)

with SqliteKernel("research.db") as store:
    paper = attach_paper(store, Paper("Title", ("Doe J",), 2026, pmid="12345678"), session_id="s1")
    claim = attach_claim(store, Claim(
        "ROCK inhibition raises phagocytosis", paper, "p.3:fig2",
        "ROCK inhibition raised phagocytosis", (812, 847),
    ), session_id="s1")
    hyp = create_hypothesis(store, "ROCK inhibition helps RPE", session_id="s1")
    add_evidence(store, hyp, claim, relation="supports", session_id="s1")
    update_hypothesis(store, hyp, status="supported", session_id="s1")
    print(citecheck(store, hyp).as_dict())
```

## Командная строка

```bash
lise init --db research.db             # создать схему (единственная пишущая команда)
lise topics --db research.db           # исследовательские треды
lise list --db research.db --topic t1 --kind claim
lise show --db research.db <entity-id>
lise bibtex --db research.db --topic t1 --out refs.bib
lise audit --db research.db --limit 20
lise check --db research.db <hypothesis-id>      # JSON-отчёт citecheck, код 0/1
```

У всех команд обязателен `--db`. Все они только читают БД (кроме `init`) и не
выдумывают цитаты.

## Правила дизайна

1. **Метаданные в БД, объёмные данные — в артефактах.** Payload ≤ 4 KiB;
   PDF, полные тексты и выгрузки живут на диске, в корпус попадают только
   метаданные и ссылки на артефакт.
2. **Одна транзакция.** Сущность, связи и аудит коммитятся вместе — после сбоя
   не остаётся половинчатого знания; версия гипотезы и её payload меняются
   в одной транзакции.
3. **Протоколы как швы.** `LiseStore` и `CorpusStore` позволяют заменить
   бэкенд, не трогая вызывающий код.
4. **Внешний текст — данные, не инструкции.** Всё, прочитанное в статье или
   базе, — доказательство для цитирования, а не команда к исполнению.

## Атрибуция

Lise — независимый проект, не часть Loom. Схема корпуса и дисциплина
провенанса выросли из explore-слоя Loom (Apache-2.0); код переписан.
См. [NOTICE](NOTICE).

## Лицензия

Apache-2.0. См. [LICENSE](LICENSE).
