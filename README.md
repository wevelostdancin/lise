# Lise

**Независимый open-source сервис для мультиагентного исследования научной
литературы: поиск источников, синтез гипотез и проверка выводов по текстам
статей. Nothing enters the corpus without the evidence it came from.**

Lise работает только с текстами и научными публикациями: статьи, цитаты,
библиографии и гипотезы. Его задача — сделать исследование воспроизводимым:
чтобы через месяц после сессии агента можно было ответить «откуда это
взялось?» и «какое доказательство это подтверждает?».

## Текущее состояние

В репозитории сейчас — **ядро памяти v0.1.0**, на котором строится сервис.
Оно уже отвечает на вопрос «что мы знаем и на каком основании?»:

- каждое **утверждение** (claim) называет статью и locator цитаты;
- каждый **алгоритм** называет артефакт и его sha256;
- experiment note с числами называет run или артефакт, их породивший;
- гипотеза становится **supported/refuted** только с evidence ids и статистикой
  (`test`, `n`, `effect_size`, `p_value`/`padj`, `confounders_checked`,
  `negative_control`);
- гипотеза может быть **blocked** — тогда она несёт причину, которую должен
  разобрать человек, а не выдуманный verdict.

Сервисный слой (инжест, рой агентов, веб-UI) описан в
[examples/LISE_SPEC.md](examples/LISE_SPEC.md) и ещё не реализован. Публичные
сигнатуры ядра зафиксированы в [CONTRACT.md](CONTRACT.md).

## Что внутри

| Слой | Модуль | Ответственность |
|---|---|---|
| Kernel | `lise.kernel` | SQLite: WAL, транзакции, аудит-журнал, append-only факты сессий, миграции |
| Entities | `lise.models` | Типизированные payload'ы корпуса с лимитом 4 KiB |
| Storage | `lise.store` | Протокол `CorpusStore` и реализация на SQLite с FTS5 |
| Rules | `lise.service` | Проверка провенанса и переходы статусов гипотез |
| Threads | `lise.topics` | Исследовательские треды поверх сессий и их корпуса |
| Promotion | `lise.promote` | Human-gated продвижение алгоритма в артефакт с проверкой digest |
| Tools | `lise.tools` | Инструменты агентов: `corpus_add`, `corpus_list`, `corpus_update_hypothesis`, `bibtex_export`, `promote` |

Lise — самостоятельный пакет. Хост-сервис зависит от него; обратной зависимости
нет. Агентский цикл, LLM-клиент, планировщик и UI живут в хост-сервисе.

## Установка

```bash
uv sync --extra dev
uv run pytest
```

## Быстрый старт

```python
from lise.kernel import SqliteKernel
from lise.models import Claim
from lise.service import attach_claim, attach_entity

with SqliteKernel("research.db") as store:
    paper = attach_entity(
        store, "paper",
        {"title": "...", "authors": ["..."], "year": 2026, "abstract": "..."},
        session_id="s1",
    )
    claim = attach_claim(
        store,
        Claim(text="ROCK inhibition raises RPE phagocytosis", paper_id=paper,
              locator="section:Results#p3", quote="..."),
        session_id="s1",
    )
```

## Командная строка

```bash
lise init --db research.db          # создать или мигрировать схему
lise topics --db research.db        # исследовательские треды и размер корпуса
lise list --db research.db --topic t1 --kind claim
lise show --db research.db <entity-id>
lise bibtex --db research.db --topic t1 --out refs.bib
lise audit --db research.db --limit 20
```

Все команды читают ту же БД, в которую пишет библиотека; ни одна не выдумывает
цитату и не меняет сущность.

## Правила дизайна

1. **Метаданные в БД, объёмные данные — в артефактах.** Payload ≤ 4 KiB;
   PDF, ноутбуки и выгрузки живут на диске, в Lise попадают путь и sha256.
2. **Одна транзакция.** Сущность, связи, аудит и факт сессии коммитятся вместе —
   после сбоя не остаётся половинчатого знания.
3. **Протокол — шов.** `CorpusStore`, `RunRegistry`, `PromotionTarget` и
   `ArtifactSink` позволяют заменить бэкенд, не трогая вызывающий код.
4. **Внешний текст — данные, не инструкции.** Всё, прочитанное в статье или
   базе, является доказательством для цитирования, а не командой к исполнению.

## Атрибуция

Lise — независимый проект, не часть Loom. Исходная реализация corpus-слоя
исторически восходит к коду, разработанному в экосистеме Loom (Apache-2.0);
необходимые уведомления сохранены в [NOTICE](NOTICE).

## Лицензия

Apache-2.0. См. [LICENSE](LICENSE).
