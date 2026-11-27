# CONTRACT.md — публичный контракт Lise

Версия контракта: **0.3.0** (совпадает с `lise.__version__`).
Версия схемы БД: **2** (`lise.kernel.SCHEMA_VERSION`).

Lise — независимый open-source пакет: типизированная память исследовательского
корпуса по научной литературе. Корпус хранит статьи, прочитанные из них
утверждения, методы и гипотезы вместе с доказательством каждого утверждения.
Ничто не попадает в корпус без провенанса.

Runtime-зависимостей нет: только стандартная библиотека Python 3.11+.

Сигнатуры ниже стабильны. Изменение сигнатуры, удаление параметра, ослабление
правила провенанса или новая версия схемы БД — отдельное решение с обновлением
этого файла. Добавление параметров со значением по умолчанию, новых модулей и
новых типов сущностей — совместимое расширение.

## lise.models

```python
from typing import Literal

EntityKind = Literal["paper", "claim", "method", "hypothesis"]
MAX_PAYLOAD_BYTES = 4096
MAX_QUOTE_CHARS = 2000
MAX_ABSTRACT_CHARS = 3000
SOURCE_KINDS: frozenset[str]
ALLOWED_USE: frozenset[str]
HYPOTHESIS_STATUSES: frozenset[str]  # open, supported, refuted, blocked
EVIDENCE_RELATIONS: frozenset[str]   # supports, refutes, neutral
IDENTIFIER_SCHEMES: tuple[str, ...]  # pmid, pmcid, doi, openalex_id
LINEAGE_FIELDS: tuple[str, ...]      # agent, model, prompt_version, tool, query, run_id
FACET_KEYS: frozenset[str]           # system, intervention, outcome, direction,
                                     # study_type, sample_size
EFFECT_DIRECTIONS: frozenset[str]    # increase, decrease, no_effect, mixed, unclear
STUDY_TYPES: frozenset[str]          # rct, in_vivo, in_vitro, ex_vivo, observational,
                                     # case_report, meta_analysis, review, modeling
MAX_FACET_CHARS = 200

class ValidationError(ValueError): ...

@dataclass(frozen=True)
class Lineage:
    agent: str = ""
    model: str = ""
    prompt_version: str = ""
    tool: str = ""
    query: str = ""
    run_id: str = ""

@dataclass(frozen=True)
class Paper:
    title: str
    authors: tuple[str, ...]
    year: int
    abstract: str = ""
    pmid: str | None = None
    pmcid: str | None = None
    doi: str | None = None
    openalex_id: str | None = None
    source: str = "manual"
    retrieved_at: str = ""
    published_at: str = ""
    license: str = ""
    allowed_use: str = "unknown"
    is_retracted: bool = False
    retraction_checked_at: str | None = None
    artifact_sha256: str | None = None
    artifact_uri: str = ""
    lineage: Lineage | None = None

@dataclass(frozen=True)
class Claim:
    text: str
    paper_id: str
    locator: str
    quote: str
    quote_offsets: tuple[int, int]
    citation_token: str = ""
    lineage: Lineage | None = None
    facets: dict[str, str] | None = None

@dataclass(frozen=True)
class Method:
    description: str
    paper_id: str
    locator: str
    lineage: Lineage | None = None

@dataclass(frozen=True)
class Hypothesis:
    text: str
    status: str = "open"
    version: int = 1
    note: str | None = None
    blocked_reason: str | None = None
    lineage: Lineage | None = None

@dataclass(frozen=True)
class CorpusEntity:
    id: str
    kind: str
    topic_id: str | None
    session_id: str | None
    created_at: str
    payload: dict[str, Any]

def payload_size(payload: Mapping[str, Any]) -> int: ...
def canonical_payload(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]: ...
def citation_token(paper_id: str, offsets: tuple[int, int], quote: str) -> str: ...
def normalize_identifier(scheme: str, value: str) -> str | None: ...
def canonical_identifiers(payload: Mapping[str, Any]) -> dict[str, str]: ...
def identity_key(kind: str, payload: Mapping[str, Any]) -> str | None: ...
```

`canonical_payload` — единственная точка проверки формы, правил провенанса и
размера payload. Возвращает канонический JSON-совместимый dict; при нарушении
правил или превышении бюджета бросает `ValidationError`.

Правила моделей:

- paper называет хотя бы один идентификатор: `pmid`, `pmcid`, `doi` или
  `openalex_id`; отозванная статья обязана назвать `retraction_checked_at`;
- идентификаторы нормализуются при сохранении: DOI приводится к нижнему
  регистру и теряет префикс `doi:`/`https://doi.org/`; PMCID получает префикс
  `PMC`; OpenAlex id теряет URL и переводится в верхний регистр;
- claim называет `paper_id`, `locator`, дословную `quote` и её символьные
  `quote_offsets`, причём `end - start == len(quote)`;
- `citation_token` пересчитывается всегда из `paper_id`, offsets и quote —
  переданное в payload значение не сохраняется;
- method называет `paper_id` и `locator`;
- blocked-гипотеза несёт `blocked_reason`; не-blocked гипотеза его не несёт;
- `artifact_sha256` — 64 шестнадцатеричных символа; `artifact_uri` без digest
  — отказ; URI сам по себе не является доказательством;
- `lineage` — отображение полей из `LINEAGE_FIELDS` со строковыми значениями;
  неизвестное поле — отказ; пустые значения не сохраняются, пустой lineage
  превращается в `None`;
- `facets` — закрытые ключи `FACET_KEYS`; `direction` и `study_type` проверяются по
  своим словарям и приводятся к нижнему регистру, остальные значения — свободный
  текст до `MAX_FACET_CHARS`; неизвестный ключ или значение — отказ;
- payload одной сущности не больше `MAX_PAYLOAD_BYTES` (4 KiB, UTF-8), lineage
  входит в этот бюджет.

## lise.artifacts

```python
@dataclass(frozen=True)
class ArtifactRef:
    sha256: str
    uri: str
    chars: int
    bytes: int

class ArtifactStore(Protocol):
    def put(self, text: str) -> ArtifactRef: ...
    def get(self, sha256: str) -> str: ...
    def has(self, sha256: str) -> bool: ...

def normalize_text(text: str) -> str: ...
def sha256_of(text: str) -> str: ...
def check_quote(text: str, offsets: tuple[int, int], quote: str) -> str | None: ...

class InMemoryArtifactStore:
    def put(self, text: str) -> ArtifactRef: ...
    def get(self, sha256: str) -> str: ...  # LookupError when absent
    def has(self, sha256: str) -> bool: ...

class FileArtifactStore:
    def __init__(self, root: str | Path) -> None: ...
    @property
    def root(self) -> Path: ...
    def put(self, text: str) -> ArtifactRef: ...
    def get(self, sha256: str) -> str: ...  # LookupError when absent
    def has(self, sha256: str) -> bool: ...
```

Правила артефактов:

- текст нормализуется один раз, на входе: Unicode NFC и единые переводы строк.
  Все `quote_offsets` считаются по нормализованному тексту, иначе смещение,
  посчитанное по сырому PDF, не совпадёт с сохранённым;
- адресация контентная: `sha256` — digest нормализованного текста UTF-8;
  повторный `put` того же текста не создаёт второго файла;
- `FileArtifactStore` пишет атомарно (временный файл и `os.replace`), поэтому
  сбой не оставляет половины артефакта под digest, который обещает целое;
- `check_quote` возвращает `None`, когда `text[start:end] == quote`, и текст
  проблемы иначе: выход за границы и несовпадение — разные сообщения;
- `get` отсутствующего артефакта бросает `LookupError`, а не возвращает пустую
  строку: пустой текст — валидный артефакт, отсутствие — нет;
- текст перепроверяется на чтении: `sha256(normalize_text(text))` обязан совпасть
  с запрошенным digest, иначе стор врёт или повреждён, и это отказ (в
  `attach_claim`) или проблема (в `citecheck`);
- `FileArtifactStore` читает с `O_NOFOLLOW`: symlink на месте digest не
  становится способом отдать другой файл под валидным digest.

## lise.kernel

```python
SCHEMA_VERSION = 2

class SchemaError(RuntimeError): ...

class LiseStore(Protocol):
    def locked(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def add_audit(self, actor: str, action: str, session_id: str | None,
                  detail: str, run_id: str | None = None) -> None: ...
    def audit_page(self, limit: int = 20) -> list[dict[str, Any]]: ...
    def set_fact(self, session_id: str, kind: str,
                 payload: Mapping[str, Any]) -> None: ...
    def get_fact(self, session_id: str, kind: str) -> dict[str, Any] | None: ...
    def corpus(self) -> CorpusStore: ...
    def put_artifact(self, sha256: str, *, uri: str, chars: int, size: int) -> None: ...
    def get_artifact(self, sha256: str) -> dict[str, Any] | None: ...
    def add_run(self, run_id: str, *, model: str = "", prompt_version: str = "",
                knowledge_cutoff: str = "", seed: str = "",
                spend_usd: float = 0.0,
                payload: Mapping[str, Any] | None = None) -> None: ...
    def get_run(self, run_id: str) -> dict[str, Any] | None: ...
    def record_run_spend(self, run_id: str, delta_usd: float) -> float: ...

class SqliteKernel:
    def __init__(self, db_path: str | Path) -> None: ...
    @property
    def schema_version(self) -> int: ...
    # остальные методы — как в LiseStore, плюс close/__enter__/__exit__
```

`locked()` — чтение под общим reentrant-локом; `write_transaction()` — одна
транзакция записи с вложенными SAVEPOINT. Факты сессии и аудит — append-only:
`set_fact` добавляет ревизию, `get_fact` возвращает последнюю.

`corpus()` — единственный способ получить корпусный адаптер: доменный слой не
выполняет SQL и не знает, SQLite под ним или другой бэкенд.

`put_artifact` идемпотентен по digest, `add_run` идемпотентен по id рана
(повторный вызов сохраняет первый манифест), `get_run` возвращает манифест с
раскодированным `payload`.

Миграции: БД lise 0.1 (таблица `schema_version`) отвергается `SchemaError`; БД
новее пакета отвергается `SchemaError`; БД версии 1 мигрирует на месте до версии 2
в одной транзакции, с обратным заполнением `dedupe_key` и `paper_identifiers` и
без удаления строк. Повторная инициализация текущей схемы не меняет результат.

## lise.store

```python
class Link:
    src_id: str
    dst_id: str
    rel: str
    confidence: float
    reviewer_id: str
    created_at: str

class CorpusStore(Protocol):
    def add_entity(self, kind: EntityKind, payload: Mapping[str, Any], *,
                   topic_id: str | None = None, session_id: str | None = None,
                   dedupe_key: str | None = None,
                   run_id: str | None = None) -> str: ...
    def link(self, src_id: str, dst_id: str, rel: str, *,
             confidence: float = 1.0, reviewer_id: str = "agent") -> None: ...
    def get(self, entity_id: str) -> CorpusEntity | None: ...
    def get_many(self, entity_ids: Sequence[str]) -> dict[str, CorpusEntity]: ...
    def update_payload(self, entity_id: str, payload: Mapping[str, Any]) -> None: ...
    def search(self, query: str, *, kind: str | None = None,
               topic_id: str | None = None, limit: int = 20) -> list[CorpusEntity]: ...
    def page(self, *, kind: str | None = None, topic_id: str | None = None,
             session_id: str | None = None, limit: int = 50,
             offset: int = 0) -> list[CorpusEntity]: ...
    def count(self, *, kind: str | None = None, topic_id: str | None = None,
              session_id: str | None = None) -> int: ...
    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]: ...
    def by_session(self, session_id: str) -> list[CorpusEntity]: ...
    def links_of(self, entity_id: str, *, rel: str | None = None) -> list[Link]: ...
    def links_to(self, entity_id: str, *, rel: str | None = None) -> list[Link]: ...
    def find_by_dedupe_key(self, dedupe_key: str) -> CorpusEntity | None: ...
    def index_identifiers(self, paper_id: str, identifiers: Mapping[str, str]) -> None: ...
    def identifiers_of(self, paper_id: str) -> dict[str, str]: ...
    def resolve_paper(self, identifiers: Mapping[str, str]) -> str | None: ...
    def add_hypothesis_version(self, hypothesis_id: str, *, version: int,
                               status: str, note: str | None,
                               evidence_count: int, actor: str,
                               run_id: str | None = None) -> None: ...
    def hypothesis_versions(self, hypothesis_id: str) -> list[dict[str, Any]]: ...
    def add_topic(self, topic_id: str, *, title: str, question: str,
                  created_at: str) -> None: ...
    def get_topic(self, topic_id: str) -> dict[str, Any] | None: ...
    def topic_summaries(self) -> list[dict[str, Any]]: ...
    def latest_facts(self, kind: str) -> list[tuple[str, dict[str, Any]]]: ...

class SqliteCorpusStore:
    def __init__(self, store: LiseStore) -> None: ...
```

Правила стора:

- весь SQL корпуса живёт здесь; `lise.service`, `lise.topics` и `lise.cli`
  вызывают методы и не открывают соединение;
- `page` — страница в порядке убывания вставки (новейшие первыми) через
  LIMIT/OFFSET; `limit <= 0` возвращает пустой список; отрицательный
  `offset` считается нулём; `count` считает ту же область без материализации;
- область топика едина для `page`, `count`, `search` и `by_topic`: сущности с
  `topic_id` плюс сущности сессий, чей последний факт указывает на топик;
  иначе счётчики `list_topics`, выдача `list_entities` и экспорт BibTeX расходятся;
- дубликат идентичности поднимает доменную `DuplicateKeyError`, а не исключение
  драйвера: сервисный слой не знает, SQLite под ним или Postgres;
- `update_payload` допускает только paper и hypothesis: claim и method
  append-only, правка цитаты на месте обошла бы проверку артефакта;
- `dedupe_key` уникален частичным индексом: повторная вставка той же
  идентичности поднимает `sqlite3.IntegrityError`, а не создаёт дубликат;
- `resolve_paper` ищет статью по любому из переданных канонических
  идентификаторов и по `dedupe_key`;
- `topic_summaries` отдаёт все топики с счётчиками по видам одним запросом;
- поиск: FTS5 с токенизатором `unicode61` и рангом `bm25`; запрос AND с
  fallback на OR; при отсутствии индекса — substring-сканирование.

## lise.service

```python
REL_CLAIM_PAPER = "claim_of"
CLOSING_STATUSES = frozenset({"supported", "refuted"})

def attach_paper(store, paper: Paper, *, session_id: str,
                 topic_id: str | None = None, audit: str = "",
                 artifact_store: ArtifactStore | None = None,
                 artifact_text: str | None = None,
                 lineage: Lineage | None = None,
                 run_id: str | None = None) -> str: ...
def attach_claim(store, claim: Claim, *, session_id: str,
                 topic_id: str | None = None, audit: str = "",
                 artifact_store: ArtifactStore | None = None,
                 lineage: Lineage | None = None,
                 run_id: str | None = None) -> str: ...
def attach_method(store, method: Method, *, session_id: str,
                  topic_id: str | None = None, audit: str = "",
                  lineage: Lineage | None = None,
                  run_id: str | None = None) -> str: ...
def create_hypothesis(store, text: str, *, session_id: str,
                      topic_id: str | None = None, note: str | None = None,
                      lineage: Lineage | None = None,
                      run_id: str | None = None) -> str: ...
def add_evidence(store, hypothesis_id: str, claim_id: str, *,
                 relation: str = "supports", confidence: float = 1.0,
                 reviewer: str = "agent", session_id: str,
                 audit: str = "", run_id: str | None = None) -> dict[str, Any]: ...
def update_hypothesis(store, hypothesis_id: str, *, status: str,
                      note: str | None = None, blocked_reason: str | None = None,
                      session_id: str, actor: str = "agent",
                      run_id: str | None = None) -> dict[str, Any]: ...
def hypothesis_history(store, hypothesis_id: str) -> list[dict[str, Any]]: ...
def evidence_of(store, hypothesis_id: str) -> list[dict[str, Any]]: ...
def citecheck(store, hypothesis_id: str, *,
              artifact_store: ArtifactStore | None = None,
              require_artifact: bool = False) -> CiteCheck: ...
def list_entities(store, *, session_id: str | None = None,
                  topic_id: str | None = None, kind: str | None = None,
                  limit: int = 50, offset: int = 0) -> list[dict[str, Any]]: ...

@dataclass(frozen=True)
class CiteCheck:
    hypothesis_id: str
    ok: bool
    problems: tuple[str, ...]
    evidence: tuple[dict[str, Any], ...]
    def as_dict(self) -> dict[str, Any]: ...
```

Правила сервиса:

- claim привязывается к существующей, не отозванной статье (`REL_CLAIM_PAPER`);
- evidence — только claim; `relation` из `EVIDENCE_RELATIONS`;
  `confidence` в диапазоне 0..1; повторный вызов идемпотентен;
- supported требует хотя бы одного ребра `supports`, refuted — хотя бы одного
  `refutes`; при закрытии отзыв статьи перепроверяется;
- blocked требует `blocked_reason`;
- каждая смена статуса добавляет версию в append-only историю (`version + 1`),
  payload обновляется в той же транзакции;
- сущность, связи и аудит фиксируются одной транзакцией;
- `attach_paper` с `artifact_text` кладёт текст в хранилище, регистрирует
  артефакт в кернеле и привязывает digest и URI к статье;
- статья, объявившая `artifact_sha256`, требует `artifact_store` при
  прикреплении claim: без него цитату проверить нельзя, и это отказ, а не
  предупреждение; несовпадение среза — тоже отказ;
- `attach_paper` возвращает существующий id, если статья уже известна по любому
  каноническому идентификатору; гонка двух вставок разрешается уникальным
  индексом, проигравший получает id победителя;
- при переиспользовании статья **дозаполняется**: недостающие идентификаторы,
  `artifact_sha256`/`artifact_uri`, `license`, `published_at`, `abstract` и признак отзыва
  переносятся в существующую запись, а ключ идентичности пересчитывается.
  Уже заполненное значение не перезаписывается: обогащение — не переписывание;
- если идентификатор уже принадлежит другой записи той же статьи (идентичность
  разошлась раньше), он не отбирается: `attach_paper` дозаполняет остальное,
  пишет конфликт в аудит и оставляет слияние человеку;
- `attach_claim` возвращает существующий id, если тот же span той же статьи уже
  прикреплён (`citation_token` совпал);
- `citecheck` с `artifact_store` проверяет, что цитата читается ровно по своим
  смещениям; без хранилища статья с артефактом даёт проблему
  «artifact was not checked», отсутствующий, подменённый или не совпавший по
  digest артефакт — тоже проблема, а не молчаливый пропуск;
- `citecheck(..., require_artifact=True)` — строгий режим: статья без артефакта
  тоже проблема, потому что её цитата не сверялась с текстом; по умолчанию
  режим мягкий, чтобы не ломать корпуса, собранные вручную;
- `list_entities` отдаёт страницу новейших сущностей (порядок убывания
  вставки) и не выгружает область целиком;
- `add_evidence` к закрытой гипотезе — отказ: вердикт не переписывается молча;
- `citecheck` пересчитывает `citation_token` из статьи, смещений и цитаты:
  подменённый в обход записи токен — проблема, а не совпадение;
- `update_payload` держит идентичность в согласии с payload: пересчитывает
  `dedupe_key`, удаляет исчезнувшие идентификаторы и отказывает, если новый
  идентификатор уже принадлежит другой статье.

## lise.topics

```python
FACT_TOPIC = "topic_id"
COUNTER_KINDS: dict[str, str]  # entity kind -> counter name

@dataclass(frozen=True)
class Topic:
    id: str
    title: str
    question: str
    created_at: str

def create_topic(store, title: str, question: str = "") -> Topic: ...
def get_topic(store, topic_id: str) -> Topic | None: ...
def list_topics(store) -> list[dict[str, Any]]: ...  # + papers/claims/methods/hypotheses
def set_session_topic(store, session_id: str, topic_id: str) -> None: ...
def topic_corpus(corpus: CorpusStore, store, topic_id: str) -> list[CorpusEntity]: ...
```

Топик — durable-нить поверх сессий; привязка сессии хранится append-only фактом
`FACT_TOPIC`. Корпус топика — объединение корпусов его сессий и сущностей топика.
`list_topics` получает счётчики одним запросом стора.

## lise.bibtex

```python
def render_bibtex(papers: Sequence[Mapping[str, Any]]) -> str: ...
def export_bibtex(corpus: CorpusStore, *, topic_id: str | None = None,
                  session_id: str | None = None,
                  limit: int | None = None) -> str: ...
```

## lise.cli

Команда `lise` (entry point `lise.cli:main`): `init`, `topics`, `list`,
`show`, `bibtex`, `audit`, `check`; у всех обязательный `--db`. Команды
только читают БД (кроме `init`, создающего схему) и не придумывают цитаты.
`list` принимает `--topic`, `--session`, `--kind`, `--limit`, `--offset`.
`check` печатает JSON-отчёт `citecheck` и возвращает 0 или 1; с `--artifacts DIR`
цитаты проверяются по файловому хранилищу артефактов, а `--require-artifacts`
включает строгий режим.

Версия пакета: `lise.__version__ == "0.3.0"`. Runtime-зависимостей нет.

## Правила провенанса (не ослабляются)

1. Claim без `paper_id`, `locator` и `quote_offsets` — отказ.
2. Paper без идентификатора (`pmid`, `pmcid`, `doi`, `openalex_id`) — отказ.
3. Claim, указывающий на отозванную статью, — отказ.
4. Evidence принимает только claim; неизвестный id или неизвестный relation — отказ.
5. Supported/refuted требуют ребра нужного relation и перепроверки отзыва статьи
   при закрытии: supported без `supports`, refuted без `refutes` — отказ.
6. Blocked требует `blocked_reason`; не-blocked его не несёт.
7. Версии гипотезы append-only: смена статуса создаёт новую версию, старая
   запись истории не перезаписывается.
8. Payload сущности не больше 4 KiB; объёмные данные живут в артефактах.
9. Статья, объявившая артефакт, проверяет цитаты по тексту: срез
   `artifact[start:end]` обязан совпасть с `quote` символ в символ.
10. `artifact_uri` без `artifact_sha256` — отказ; неизвестное поле lineage — отказ.
11. `attach_paper` не создаёт вторую строку для статьи с тем же каноническим
    идентификатором: уникальный индекс базы, а не соглашение вызывающего.
12. Claim и method неизменяемы: `update_payload` для них — отказ. Исправленная
    цитата — новая claim, связанная с прежней, а не перезапись старой.
13. Гипотеза в `supported` или `refuted` не принимает новых рёбер
    доказательства: сначала `update_hypothesis(status="open")` создаёт новую
    версию, иначе вердикт и `evidence_count` версии расходятся.

Каждое правило — отказ операции, а не предупреждение; исключение
недопустимо без явного изменения контракта.

## Идентичность и дедупликация

- Канонические идентификаторы: `doi` в нижнем регистре без URL-префиксов,
  `pmid` без префикса `PMID:`, `pmcid` с префиксом `PMC`,
  `openalex_id` без URL в верхнем регистре.
- Ключ идентичности статьи — первый доступный идентификатор в порядке
  `pmid`, `pmcid`, `doi`, `openalex_id`.
- Ключ идентичности claim — `citation_token` плюс отпечаток утверждения
  (`claim.text`, нормализованный регистр и пробелы). Один спан может нести два
  разных факта, и это две claim, а не одна: спан адресует цитату, отпечаток
  адресует утверждение. Method и hypothesis естественного ключа не имеют и не
  дедуплицируются.
- `paper_identifiers` хранит все идентификаторы статьи: статья находится по
  любому из них, даже если ключом стала другая схема.
- Строки, созданные до схемы v2, получают ключи при миграции; при дубликатах
  ключ достаётся первой строке, остальные остаются без ключа до ручного
  слияния — ничего не удаляется автоматически.

## Lineage и run manifests

- `Lineage` отвечает на вопрос «кто это произвёл и из чего»: агент, модель,
  версия промпта, инструмент, запрос, run.
- `run_id` доходит до `audit` и до версий гипотезы, поэтому вердикт можно
  воспроизвести, зная манифест рана.
- Манифест рана (`add_run`) фиксирует модель, версию промпта,
  `knowledge_cutoff`, seed и потраченный бюджет; всё, кроме бюджета, неизменяемо.
- `record_run_spend(run_id, delta_usd)` атомарно увеличивает расход и
  возвращает новый итог; отрицательные, `NaN` и бесконечные суммы — отказ
  (`NaN` попал бы в SQLite как `NULL` и сломал чтение).

## Миграция схемы

- `SCHEMA_VERSION = 2`; версия хранится в `schema_meta`.
- База версии 1 открывается и мигрирует на месте: добавляются `dedupe_key`,
  `run_id`, `paper_identifiers`, `corpus_artifacts`, `corpus_runs` и колонки
  `run_id` в `audit` и `corpus_hypothesis_versions`.
- Миграция идемпотентна и транзакционна: сбой откатывает её целиком.
- База новее пакета и база 0.1 отвергаются `SchemaError`.

## Вне контракта

Агентский цикл, LLM-клиенты, очередь задач, UI, песочница, сетевой инжест и
внешние сервисы — вне пакета; их ответственность лежит на хост-приложении,
которое строится поверх Lise. Появление любого из них в этом пакете требует
изменения контракта.
