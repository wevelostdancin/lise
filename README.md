# Lise

**Независимый open-source пакет: типизированная память исследовательского
корпуса по научной литературе. Nothing enters the corpus without the evidence
it came from.**

Lise хранит статьи, прочитанные из них утверждения, методы и гипотезы вместе с
доказательством. Через месяц после сессии можно ответить на вопросы «откуда
это взялось?» и «какое доказательство это подтверждает?».

**Северная звезда — Hypothesis- & Question-Driven Delta Engine:** по запросу
(что вы изучаете или что хотите найти) Lise даёт точную общую картину области —
что из гипотез и статей подтвердилось другими работами, что не подтвердилось
(включая отрицательные результаты), какие статьи воспроизводят другие, — и от
каждого вывода ведёт к статье, дословному абзацу и объяснению решения. Обзор
остаётся структурированной картой доказательств, а не связной прозой.

Версия 0.18.0: схема БД v7 (лексический индекс по claim'ам и статьям), поиск
читает сокращения корпуса (длинная форма находит аббревиатуру), сущности
получают онтологический CURIE как второй ключ идентичности, матрица
противоречий сравнивает канонические сущности, а не написания, цитата проверяется по реальному тексту статьи,
корпус наполняется детерминированным сетевым инжестом (L0) и локальным текстом
(статья без DOI получает честный `local:<slug>`), граф получает производителя:
детерминированные `mentions` и батч-контракт экстрактора, а поверх —
детерминированный слой L5 eval: точность цитат, доля ответов без отозванных
источников, temporal leakage и арена прогонов на golden set.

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
- **канонические узлы сущностей и обоснованные рёбра**: `EntityNode` с
  CURIE-идентичностью (`entity:{type}:{curie}`) и нормализованными именами;
  `resolve_entity`/`attach_entity` детерминированно находят узел, а
  `link_mention` пишет ребро `mentions` с `justification` (по умолчанию —
  цитата claim) и `source` из статьи. Каждое новое ребро обязано нести оба
  поля (триггер БД), а изменение обоснования или способа резолва добавляет
  версию; неоднозначность уходит человеку через `EntityConflictError`;
- **производитель графа**: `extract_mentions(store, scope)` ищет
  нормализованные label/алиасы в цитатах claim'ов (границы слов, longest-match,
  минимальная длина 3), пишет только недостающие рёбра `mentions` и никогда не
  версионирует существующее; имя, общее для двух типов, уходит в отчёт как
  human gate. `lise extract --input batch.json` принимает пакет
  `{claims, entities, mentions}`, валидирует его и применяет одной транзакцией;
- **шов фасетного экстрактора**: `lise.extractor` строит детерминированный
  промпт по проверенному тексту статьи (`build_extraction_prompt`), модель
  возвращает только дословную цитату, а смещения lise считает сам и собирает
  валидированный `ExtractBatch` (`compile_extract_batch`); claim без пяти
  сравнимых фасетов (`system`, `intervention`, `outcome`, `direction`,
  `study_type`) шов отвергает — матрица иначе не смогла бы его сравнить.
  Транспорт — отдельный `ExtractorClient`, его stdlib-реализация живёт в
  `lise.llm`, а URL, ключ и заголовки не выходят за пределы этого шва;
- **extractor end-to-end:** `lise extract-claims --paper ID --session SID`
  строит промпт по проверенному тексту статьи, вызывает OpenAI-совместимый
  endpoint через `lise.llm`, кэширует ответ для повтора (`--offline` отказывает
  промах без сети), регистрирует манифест рана с числами токенов **до** записи
  батча и печатает JSON-отчёт; стоимость не вычисляется;
- **темпоральные границы рёбер**: `valid_from` — день публикации статьи
  (`published_at`), утвердившей ребро, `valid_to` — NULL до отзыва/замещения;
  `links_of`/`links_to(..., as_of=...)` выдают срез `[valid_from, valid_to)` и не
  показывают рёбра без `valid_from`; закрытие ребра (`expire_edges_of`) — новая
  версия, а не перезапись;
- **разрешение противоречий**: `contradiction_matrix(store, hypothesis_id)` и CLI
  `lise contradictions --hypothesis ID` дают детерминированную матрицу по рёбрам
  гипотезы: `agree`, `supersession`, `scope_difference`, `insufficient_scope`,
  `contradiction`; объём, время и направление решают, а недостающий фасет — отказ
  судить, не догадка; матрица только читает корпус;
- **скоринг фасетов**: `lise.score` сверяет батч с золотым набором по дословной
  цитате и считает `correct`/`wrong`/`missed`/`extra` плюс zero-safe
  precision/recall/F1 только по фасетам, заявленным хотя бы одной стороной;
  `lise score-facets --golden PATH --case NAME --batch PATH` печатает отчёт JSON
  без сети и БД;
- **lineage/run-манифесты**: `Lineage` (agent, model, prompt_version, tool,
  query, run_id) пишется в payload сущности; `store.add_run()`/`get_run()`
  хранят манифест запуска, а `run_id` попадает в аудит и версии гипотезы;
- **пагинация**: `list_entities(..., limit=, offset=)` и `CorpusStore.page/count`
  читают по одной странице newest-first, не загружая весь корпус;
- **детерминированный инжест (L0)**: адаптеры OpenAlex, Crossref, PubMed,
  Europe PMC, arXiv, bioRxiv/medRxiv; allow-list хостов, per-host pacing,
  Retry-After, лимит ответа, постоянный per-item кэш, батч-запросы по id;
- **полный текст JATS с картой смещений**: Europe PMC/PMC OA отдают JATS, lise
  нормализует его в канонический UTF-8-текст и сохраняет карту «сырые байты →
  смещения» отдельным артефактом, поэтому цитата проверяется по тексту, а не по
  пересказу;
- **трёхзначный статус отзыва**: `retracted` / `clean` / `unknown`; сбой
  источника даёт `unknown`, а не ложное «не отозвано»; `clean` требует хотя бы
  одного ответившего источника и ни одного сбоя;
- **лицензионный гейт**: CC BY-NC не входит в корпус без явного
  `allow_non_commercial`, `unknown` не считается open.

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
        add_evidence(
            store, hyp, claim_id, relation="supports", session_id="s1",
            justification="ROCK inhibition raised phagocytosis",
        )
        update_hypothesis(store, hyp, status="supported", session_id="s1", run_id="run-1")
        print(json.dumps(citecheck(store, hyp, artifact_store=artifacts).as_dict(), indent=2))
```

Тот же сценарий целиком, с проверками на каждом шаге, — в `tests/test_service.py`
и `tests/test_provenance.py`.

## Инжест литературы (L0)

```bash
lise ingest --db research.db --id doi:10.1038/nature12373 --session s1
lise ingest --db research.db --id pmid:9500320 --id pmcid:PMC13801649 --session s1 --json
lise ingest-pmc --db research.db --session bulk --limit 100
lise ingest-pmc --db research.db --session bulk --inventory inventory.csv.gz
lise ingest-pmc --db research.db --resume pmc-20261128T120000  # continue a killed run
lise ingest-pmc --db research.db --inventory inventory.csv.gz --dry-run  # what is left
lise refresh --db research.db --session s1 --max-age-days 7
lise sources
```

Массовое наполнение идёт из публичного бакета PMC Open Access: `ingest-pmc`
читает S3-инвентарь (или листинг по префиксу), берёт metadata JSON с лицензией
и JATS-тело, и применяет те же правила допуска, что API-путь — отозванные и
некоммерческие версии не входят, записи без авторов уходят в
`skipped_incomplete`. Один воркер даёт ~2 700 статей/час при пейсинге 0.1 с.
Каждый прогон пишет закладку `<db>.bookmark.db`: `--resume RUN` продолжает
её с той пачки, где процесс умер, не запрашивая уже закрытые версии заново, а
`--dry-run` показывает, сколько версий в источнике и сколько ещё осталось.

Полный текст догружается цепочкой: адаптер отдаёт тело, если умеет; иначе
резолвер превращает DOI/PMID в PMCID (NCBI ID Converter), проверяет открытую
лицензию (метаданные источника или Unpaywall) и забирает JATS из PMC. Быстрый
транспорт — NCBI efetch, Europe PMC остаётся резервом. Контакт и ключ задаются
окружением: `LISE_MAILTO` (polite-пул, нужен Unpaywall) и `LISE_NCBI_API_KEY`
(10 запросов/с вместо 3). Неизвестная лицензия не считается открытой.

Статья без DOI/PMID (синтетический кейс, препринт, ручная выгрузка) входит в
корпус локальным текстом: сеть не нужна, но метаданные и идентификатор называет
вызывающий, а текст становится артефактом, по которому потом проверяются цитаты.

```bash
lise ingest --db research.db --session s1 --file paper.txt \
  --id local:my-case --title "Synthetic case" --author "Gemini 4 Argon" --year 2024
```

`local:<slug>` — честная ручная идентичность, а не замаскированный DOI:
дедупликация идёт по slug'у, повторный импорт того же slug'а с другим текстом
отказывает (текст не подменяется молча), а проверка отзыва для такой статьи не
выполняется — она остаётся `unchecked`, а не «чистой».

Из Python:

```python
from lise.artifacts import FileArtifactStore
from lise.ingest.cache import HttpCache
from lise.ingest.http import HttpClient
from lise.ingest.pipeline import Ingestor, IngestPolicy
from lise.kernel import SqliteKernel

with SqliteKernel("research.db") as store, HttpCache("research.db.http-cache.db") as cache:
    report = Ingestor(
        store, FileArtifactStore("research.db.artifacts"),
        client=HttpClient(contact="you@example.org"), cache=cache,
    ).ingest(["doi:10.1038/nature12373"], session_id="s1", policy=IngestPolicy())
    print(report.counts())
```

Run маршрутизирует идентификатор по схеме с фолбэком (DOI → OpenAlex → Crossref,
PMID → PubMed → Europe PMC), вычитает известное из per-item кэша, батчит запросы,
применяет лицензионный гейт, прикрепляет метаданные и JATS одной транзакцией,
проверяет отзыв и пишет freshness-манифест плюс append-only audit. Один сбойный
item не отменяет остальные; повторный инжест не фетчит уже известную статью.

**Ограничения L0.** Полный текст берётся только из JATS (Europe PMC/PMC OA);
детерминированного PDF/HTML-парсера с картой смещений пока нет. Препринты
bioRxiv/medRxiv в вебе закрыты Cloudflare: их массовый путь — S3
`biorxiv-src-monthly` (requester-pays, `.meca` с PDF и JATS), а не поштучный
запрос; PMC-копию резолвер подхватит, если она есть. arXiv и
bioRxiv/medRxiv дают метаданные (JATS bioRxiv закрыт Cloudflare). Semantic
Scholar не подключён: его API под CC BY-NC. Извлечение claim/method и фасетов —
следующий слой, не L0.

## Командная строка

```bash
lise init --db research.db             # создать схему
lise topics --db research.db           # исследовательские треды
lise list --db research.db --topic t1 --kind claim --limit 20 --offset 40
lise show --db research.db <entity-id> [--artifacts ./artifacts]  # + evidence_status у гипотезы
lise find --db research.db --query "platelet clearance" --limit 10   # лексический индекс, без модели
lise bibtex --db research.db --topic t1 --out refs.bib
lise audit --db research.db --limit 20
lise check --db research.db <hypothesis-id>      # JSON-отчёт citecheck, код 0/1
lise check --db research.db --artifacts ./artifacts <hypothesis-id>   # + сверка цитат по тексту
lise score-facets --golden bench/golden/facets.json --case rat-rock-phagocytosis --batch batch.json  # без БД и сети
lise score-facets --golden bench/golden/facets.json --case rat-rock-phagocytosis --batch batch.json --coverage  # + штраф за непроизведённые claim'ы
lise eval corpus --db research.db --session s1 --cutoff 2024-01-01  # JSON: цитаты, отзывы, утечка
lise eval arena --golden bench/golden/facets.json --a runs/model-a --b runs/model-b  # JSON: попарное сравнение
lise eval tokens --db research.db --run-id live2-pmc13656753  # токены рана; цена не считается
lise extract --db research.db --input batch.json          # claims+entities+mentions одной транзакцией
lise extract --db research.db --input batch.json --artifacts ./artifacts  # + сверка цитат по тексту
lise mentions --db research.db --session s1              # детерминированные рёбра mentions
lise extract-claims --db research.db --paper p1 --session s1 --model gpt-4o-mini  # LLM: claims + фасеты
lise verify-claims --db research.db --paper p1 --model gpt-4o-mini  # LLM: следует ли claim из своей цитаты; read-only
lise falsify --db research.db --hypothesis h1 --model gpt-4o-mini  # LLM: контрпример, граница, тест; read-only
lise falsify --db research.db --hypothesis h1 --record --artifacts ./artifacts  # + запись попытки: артефакт и строка аудита, не ребро
lise attempts --db research.db --hypothesis h1 --artifacts ./artifacts  # записанные попытки, новые сверху
lise investigate --db research.db --hypothesis h1 --falsification f.json --out report.md  # Markdown-отчёт, 0/1 по citecheck
lise novelty --db research.db --claim c1 --model gpt-4o-mini  # LLM: known/contested/novel против раннего кластера
lise ingest --db research.db --id doi:10.1038/nature12373 --session s1   # сеть → корпус
lise refresh --db research.db --session s1 --max-age-days 7              # перепроверка отзывов
lise cache --db research.db --purge-expired                              # кэш ответов
lise sources                                                             # источники и политики
```

У всех команд, кроме `sources`, `score-facets` и `eval arena`, обязателен `--db`
(у `cache` допустим `--cache` вместо `--db`). Читают БД `topics`, `list`, `show`,
`bibtex`, `audit`, `check`, `contradictions`, `falsify` (без `--record`),
`investigate`, `novelty`, `attempts`, `verify-claims`, `find`, `eval corpus`; пишут
`init` (схема),
`extract` (батч claim/entity/mention), `extract-claims` (модель + батч),
`falsify --record` (артефакт отчёта + строка аудита; корпус не меняет),
`mentions` (детерминированные рёбра), `ingest` и `refresh` (сеть/файл + корпус),
`cache` (своя база кэша). Ни одна команда не выдумывает цитаты.

`falsify --record` — единственная запись фальсификации: отчёт уходит в
артефакт, в аудит — одна строка
`falsification <hypothesis> <sha256> counterexamples=<n>`. Идентичность записи —
content address: тот же ответ, записанный дважды, даёт `recorded: false` и одну
строку, другой ответ — вторую попытку; явный `run_id` закрепляет запись за
раном, и второй ответ под ним — повтор, а не новая попытка. `attempts` читает
эти строки; без
`--artifacts` остаются digest, дата, run и число контрпримеров, с ним — сам
отчёт. Корпус, рёбра и версии гипотезы запись не трогает.

## Оценка качества (L5)

Три слоя, все детерминированные и без сети:

1. `lise score-facets` — извлечение фасетов против golden set: precision/recall/F1
   по каждому из шести фасетов, плюс раздельные `silence_rate`,
   `hallucination_rate` и `answered_accuracy` — молчание и выдумка считаются
   разными отказами, а не одним смешанным F1. `--coverage` добавляет штраф за claim'ы, которые
   модель не произвела, и за фасеты выдуманных claim'ов; `--no-extra` оставляет
   штраф за пропуски, но не за лишние claim'ы (нужно для выборочного golden set на
   длинных реальных статьях); `--match-quotes contains` принимает более длинный
   или короткий спанон, содержащий размеченную цитату.
2. `lise eval corpus` — качество уже собранного корпуса: `citation_fidelity`
   (каждая цитата проходит тот же вердикт, что `lise check`), доля ответов без
   отозванных источников (с честным `unchecked` вместо «чисто») и temporal
   leakage по `--cutoff`.
3. `lise eval arena` — попарное сравнение прогонов на golden set: micro-F1 по
   фасетам, победы по кейсам, `delta`. Арена считается в coverage-режиме, поэтому
   прогон, вернувший один идеальный claim из двадцати, не выигрывает.

Golden-наборов два: синтетический [bench/golden/facets.json](bench/golden/facets.json)
(8 коротких статей, исчерпывающая разметка) и реальный
[bench/golden/real/facets.json](bench/golden/real/facets.json) — 8 статей CC BY из
Europe PMC, 35 claim'ов, модельная разметка Gemini 4 Argon, цитаты проверяются
по артефакту корпуса. Первый live-прогон (`deepseek-v4.1-flash`) и разбор чисел — в
[bench/golden/real/README.md](bench/golden/real/README.md): closed-фасеты 0.59–0.64
F1, свободный текст почти нулевой, 3 из 8 батчей отклонены за недословную цитату.

Честные границы: калибровка (ECE/Brier) не измеряется — у `Claim` нет поля
уверенности, а `confidence` рёбер evidence участвует в формировании вердикта
гипотезы, так что калибровать его против этого вердикта — тавтология. Свободные
фасеты (`system`, `intervention`, `outcome`, `sample_size`) сравниваются точно,
символ в символ: `exact` измеряет каноничность формулировки, а не только смысл.
Golden set (`bench/golden/facets.json`) размечен моделью, это регрессионная база
и эталон формата, а не человеческая истина.

**Человеческой разметки нет и не планируется** (решение 29.11): числа про 35
claim'ов — согласие с модельной разметкой и между моделями, а не точность против
эксперта. Семантику claim'а проверяет вторая модель (`lise verify-claims`),
покрытие считается union'ом моделей (`bench/golden/real/coverage.py`), новизна —
`combine_novelty` с `unstable` при расхождении; единственная истина остаётся за
детерминированными гейтами — цитата, смещения, токен, отзыв.

## Производительность

Замеры, методика и разбор узких мест — в [bench/RESULTS.md](bench/RESULTS.md).
Коротко на 50k статей / 200 тем: запись ~600 µs на сущность (из них ~300 µs —
COMMIT), глубокая OFFSET-страница 20 ms против 0.02 ms у keyset, list_topics
76 ms, FTS по всему корпусу 56 ms, JATS 2 MiB — 65 ms. Воспроизведение:

    uv run python bench/run.py --quick
    uv run python bench/run.py --full --json bench/results-final.json

Бенчмарки stdlib-only и network-free; в pytest/CI они не входят, потому что
тайминги на общем раннере — флейки.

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
5. **Детерминизм важнее удобства.** Инжест не использует LLM: те же байты дают
   те же строки корпуса, тот же digest и тот же freshness-манифест.
6. **Сеть — только по allow-list.** Хост проверяется до запроса и на каждом
   redirect; ответ читается с лимитом; JSON/XML разбираются строго.
7. **Отзыв не угадывается.** Нет успешной проверки — нет «не отозвано»:
   `unknown` честнее, чем ложный `clean`.

## Атрибуция

Lise — независимый проект, не часть Loom. Схема корпуса и дисциплина
провенанса выросли из explore-слоя Loom (Apache-2.0); код переписан.
См. [NOTICE](NOTICE).

## Лицензия

Apache-2.0. См. [LICENSE](LICENSE).
