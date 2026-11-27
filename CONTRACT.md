# CONTRACT.md — публичный контракт Lise

Версия контракта: **0.2.0** (совпадает с `lise.__version__`).
Версия схемы БД: **1** (`lise.kernel.SCHEMA_VERSION`).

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

class ValidationError(ValueError): ...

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

@dataclass(frozen=True)
class Claim:
    text: str
    paper_id: str
    locator: str
    quote: str
    quote_offsets: tuple[int, int]
    citation_token: str = ""

@dataclass(frozen=True)
class Method:
    description: str
    paper_id: str
    locator: str

@dataclass(frozen=True)
class Hypothesis:
    text: str
    status: str = "open"
    version: int = 1
    note: str | None = None
    blocked_reason: str | None = None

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
```

`canonical_payload` — единственная точка проверки формы, правил провенанса и
размера payload. Возвращает канонический JSON-совместимый dict; при нарушении
правил или превышении бюджета бросает `ValidationError`.

Правила моделей:

- paper называет хотя бы один идентификатор: `pmid`, `pmcid`, `doi` или
  `openalex_id`; отозванная статья обязана назвать `retraction_checked_at`;
- claim называет `paper_id`, `locator`, дословную `quote` и её символьные
  `quote_offsets`, причём `end - start == len(quote)`;
- `citation_token` пересчитывается всегда из `paper_id`, offsets и quote —
  переданное в payload значение не сохраняется;
- method называет `paper_id` и `locator`;
- blocked-гипотеза несёт `blocked_reason`; не-blocked гипотеза его не несёт;
- payload одной сущности не больше `MAX_PAYLOAD_BYTES` (4 KiB, UTF-8).

## lise.kernel

```python
SCHEMA_VERSION = 1

class SchemaError(RuntimeError): ...

class LiseStore(Protocol):
    def locked(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def add_audit(self, actor: str, action: str, session_id: str | None,
                  detail: str) -> None: ...
    def set_fact(self, session_id: str, kind: str,
                 payload: Mapping[str, Any]) -> None: ...
    def get_fact(self, session_id: str, kind: str) -> dict[str, Any] | None: ...

class SqliteKernel:
    def __init__(self, db_path: str | Path) -> None: ...
    @property
    def schema_version(self) -> int: ...
    def locked(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def add_audit(self, actor: str, action: str, session_id: str | None,
                  detail: str) -> None: ...
    def set_fact(self, session_id: str, kind: str,
                 payload: Mapping[str, Any]) -> None: ...
    def get_fact(self, session_id: str, kind: str) -> dict[str, Any] | None: ...
    def close(self) -> None: ...
    def __enter__(self) -> SqliteKernel: ...
    def __exit__(self, *exc: object) -> None: ...
```

`locked()` — чтение под общим reentrant-локом; `write_transaction()` — одна
транзакция записи с вложенными SAVEPOINT. Факты сессии и аудит — append-only:
`set_fact` добавляет ревизию, `get_fact` возвращает последнюю.

Миграции: БД lise 0.1 (таблица `schema_version`) и БД новее пакета отвергаются
`SchemaError`; всё остальное идемпотентно (новая БД и повторная инициализация
текущей схемы не меняют результат).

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
                   topic_id: str | None = None,
                   session_id: str | None = None) -> str: ...
    def link(self, src_id: str, dst_id: str, rel: str, *,
             confidence: float = 1.0, reviewer_id: str = "agent") -> None: ...
    def get(self, entity_id: str) -> CorpusEntity | None: ...
    def update_payload(self, entity_id: str,
                       payload: Mapping[str, Any]) -> None: ...
    def search(self, query: str, *, kind: str | None = None,
               topic_id: str | None = None, limit: int = 20) -> list[CorpusEntity]: ...
    def by_topic(self, topic_id: str, *,
                 kind: str | None = None) -> list[CorpusEntity]: ...
    def by_session(self, session_id: str) -> list[CorpusEntity]: ...
    def links_of(self, entity_id: str, *,
                 rel: str | None = None) -> list[Link]: ...

class SqliteCorpusStore:
    def __init__(self, store: LiseStore) -> None: ...
```

Поиск: FTS5 с токенизатором `unicode61` и рангом `bm25`; запрос AND с
fallback на OR; при отсутствии индекса — substring-сканирование.

## lise.service

```python
REL_CLAIM_PAPER = "claim_of"
CLOSING_STATUSES = frozenset({"supported", "refuted"})

def attach_paper(store, paper: Paper, *, session_id: str,
                 topic_id: str | None = None, audit: str = "") -> str: ...
def attach_claim(store, claim: Claim, *, session_id: str,
                 topic_id: str | None = None, audit: str = "") -> str: ...
def attach_method(store, method: Method, *, session_id: str,
                  topic_id: str | None = None, audit: str = "") -> str: ...
def create_hypothesis(store, text: str, *, session_id: str,
                      topic_id: str | None = None,
                      note: str | None = None) -> str: ...
def add_evidence(store, hypothesis_id: str, claim_id: str, *,
                 relation: str = "supports", confidence: float = 1.0,
                 reviewer: str = "agent", session_id: str,
                 audit: str = "") -> dict[str, Any]: ...
def update_hypothesis(store, hypothesis_id: str, *, status: str,
                      note: str | None = None, blocked_reason: str | None = None,
                      session_id: str, actor: str = "agent") -> dict[str, Any]: ...
def hypothesis_history(store, hypothesis_id: str) -> list[dict[str, Any]]: ...
def evidence_of(store, hypothesis_id: str) -> list[dict[str, Any]]: ...
def citecheck(store, hypothesis_id: str) -> CiteCheck: ...
def list_entities(store, *, session_id: str | None = None,
                  topic_id: str | None = None, kind: str | None = None,
                  limit: int = 50) -> list[dict[str, Any]]: ...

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
- сущность, связи и аудит фиксируются одной транзакцией.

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
def topic_corpus(corpus: CorpusStore, store,
                 topic_id: str) -> list[CorpusEntity]: ...
```

Топик — durable-нить поверх сессий; привязка сессии хранится append-only фактом
`FACT_TOPIC`. Корпус топика — объединение корпусов его сессий и сущностей топика.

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
`check` печатает JSON-отчёт `citecheck` и возвращает 0 или 1.

Версия пакета: `lise.__version__ == "0.2.0"`. Runtime-зависимостей нет.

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

Каждое правило — отказ операции, а не предупреждение; исключение
недопустимо без явного изменения контракта.

## Вне контракта

Агентский цикл, LLM-клиенты, очередь задач, UI, песочница и внешние сервисы —
вне пакета; их ответственность лежит на хост-приложении, которое строится поверх
Lise. Появление любого из них в этом пакете требует изменения контракта.
