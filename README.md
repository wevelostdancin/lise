# Lise

**Независимый open-source пакет: типизированная память исследовательского
корпуса по научной литературе. Nothing enters the corpus without the evidence
it came from.**

Lise хранит статьи, прочитанные из них утверждения, методы и гипотезы вместе с
доказательством. Через месяц после сессии можно ответить на вопросы «откуда
это взялось?» и «какое доказательство это подтверждает?».

Версия 0.3.0: схема БД v2, цитата проверяется по реальному тексту статьи.

## Чем отличается

Обычная заметка о литературе теряет источник. В Lise утверждение имеет
**проверяемое доказательство**:

- **точные смещения** (`quote_offsets`) связывают дословную цитату с её местом
  в исходном тексте: `end - start == len(quote)`;
- **citation token** детерминированно вычисляется из статьи, смещений и цитаты —
  выдуманный идентификатор не попадёт в отчёт;
- **проверка отзыва статьи**: claim к отозванной статье отклоняется, а при
  закрытии гипотезы отзыв перепроверяется;
- **история гипотезы append-only**: каждая смена статуса — новая версия;
- **артефакты**: полный текст живёт вне БД в sha256-адресуемом сторе
  (`FileArtifactStore`, `InMemoryArtifactStore`); `attach_paper(..., artifact_text=...)`
  связывает статью с текстом, а `attach_claim(..., artifact_store=...)` и
  `citecheck(..., artifact_store=...)` проверяют, что цитата дословно читается
  по своим смещениям — подменённый текст той же длины отклоняется;
- **дедупликация**: повторный `attach_paper` той же статьи по DOI/PMID
  (включая URL и регистр) возвращает тот же `paper_id`; повторная цитата
  распознаётся по детерминированному `citation_token`;
- **lineage/run-манифесты**: `Lineage` (agent, model, prompt_version, tool,
  query, run_id) пишется в payload сущности; `store.add_run()`/`get_run()`
  хранят манифест запуска, а `run_id` попадает в аудит и версии гипотезы;
- **пагинация**: `list_entities(..., limit=, offset=)` и `CorpusStore.page/count`
  читают по одной странице newest-first, не загружая весь корпус.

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
import json
import tempfile
from pathlib import Path

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Lineage, Paper, ValidationError
from lise.service import (
    add_evidence, attach_claim, attach_paper, citecheck,
    create_hypothesis, update_hypothesis,
)

TEXT = "ROCK inhibition raised phagocytosis in RPE cells. The effect was dose dependent."
QUOTE = TEXT[:35]

with tempfile.TemporaryDirectory(prefix="lise-") as tmp:
    artifacts = FileArtifactStore(Path(tmp) / "artifacts")
    with SqliteKernel(Path(tmp) / "research.db") as store:
        store.add_run("run-1", model="m-1", prompt_version="p7")
        lineage = Lineage(agent="scout", run_id="run-1")
        paper = Paper(
            "ROCK inhibition in the retinal pigment epithelium",
            ("Doe J",), 2026, doi="10.1000/rock", lineage=lineage,
        )
        paper_id = attach_paper(
            store, paper, session_id="s1", artifact_store=artifacts,
            artifact_text=TEXT, run_id="run-1",
        )
        # Тот же DOI в другой записи — тот же paper_id.
        assert paper_id == attach_paper(
            store,
            Paper(paper.title, paper.authors, 2026, doi="https://doi.org/10.1000/ROCK"),
            session_id="s2",
        )

        def claim_for(quote: str) -> Claim:
            return Claim(
                "ROCK inhibition raises phagocytosis", paper_id, "p.3:fig2",
                quote, (0, len(quote)), lineage=lineage,
            )

        claim_id = attach_claim(
            store, claim_for(QUOTE), session_id="s1", artifact_store=artifacts,
        )
        forged = "ROCK inhibition RAISED phagocytosis"  # та же длина, другой текст
        try:
            attach_claim(store, claim_for(forged), session_id="s1", artifact_store=artifacts)
        except ValidationError as exc:
            print("rejected:", exc)
        else:
            raise AssertionError("hallucinated citation was accepted")

        hyp = create_hypothesis(
            store, "ROCK inhibition helps RPE", session_id="s1", run_id="run-1",
        )
        add_evidence(store, hyp, claim_id, relation="supports", session_id="s1")
        update_hypothesis(store, hyp, status="supported", session_id="s1", run_id="run-1")
        print(json.dumps(citecheck(store, hyp, artifact_store=artifacts).as_dict(), indent=2))
```

Полный исполняемый вариант: [examples/quickstart.py](examples/quickstart.py).
Запуск: `UV_CACHE_DIR="$PWD/.uv-cache" uv run python examples/quickstart.py`.

## Командная строка

```bash
lise init --db research.db             # создать схему (единственная пишущая команда)
lise topics --db research.db           # исследовательские треды
lise list --db research.db --topic t1 --kind claim --limit 20 --offset 40
lise show --db research.db <entity-id>
lise bibtex --db research.db --topic t1 --out refs.bib
lise audit --db research.db --limit 20
lise check --db research.db <hypothesis-id>      # JSON-отчёт citecheck, код 0/1
lise check --db research.db --artifacts ./artifacts <hypothesis-id>   # + сверка цитат по тексту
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
