# CONTRACT.md — публичный контракт Lise

Версия контракта: 0.1.0 (совпадает с `lise.__version__`), версия схемы БД: 2.

Lise — независимый open-source пакет: типизированная память исследовательского
корпуса, в которую ничего не попадает без доказательства. Сервисный слой,
агенты, LLM-клиенты и UI зависят от Lise; Lise не зависит от них и не импортирует
код других продуктов.

Сигнатуры ниже стабильны. Изменение сигнатуры, удаление параметра, ослабление
правила провенанса или новая колонка БД — отдельное решение с обновлением этого
файла (и новой версией схемы). Добавление параметров со значением по умолчанию,
новых модулей и новых типов сущностей — совместимое расширение.

## lise.models

```python
EntityKind = Literal["paper", "claim", "dataset", "method", "algorithm",
                     "hypothesis", "experiment_note"]
MAX_PAYLOAD_BYTES = 4096
ENTITY_MODELS: dict[str, type]
class ValidationError(ValueError): ...
def payload_size(payload: Mapping[str, Any]) -> int
def canonical_payload(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]
```

Замороженные dataclass-сущности (поля с defaults указаны):

- `Paper(title, authors: tuple[str, ...], year: int, abstract, pmid=None, pmcid=None, doi=None, source="")`
- `Claim(text, paper_id, locator, quote)`
- `Dataset(description, accession, source)`
- `Method(description, paper_id=None, dataset_id=None, locator=None)`
- `Algorithm(name, description, session_id, artifact_path, sha256)`
- `Hypothesis(text, status="open", links=(), note=None, blocked_reason=None, statistics=None)`,
  где `status ∈ {open, supported, refuted, blocked}`
- `ExperimentNote(text, run_id=None, artifact_path=None)`
- `CorpusEntity(id, kind, topic_id, session_id, created_at, payload)`

`canonical_payload` — единственная точка проверки размера и типа payload;
возвращает канонический JSON-совместимый dict.

## lise.kernel

```python
SCHEMA_VERSION = 2
class LiseStore(Protocol):
    def locked(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def add_audit(self, actor: str, action: str, session_id: str | None,
                  detail: str) -> None: ...
    def set_fact(self, session_id: str, kind: str,
                 payload: Mapping[str, Any]) -> None: ...

class SqliteKernel:
    def __init__(self, db_path: str | Path) -> None
    schema_version: int                      # read-only property
    def locked(self) -> ContextManager[sqlite3.Connection]
    def write_transaction(self) -> ContextManager[sqlite3.Connection]
    def add_audit(self, actor, action, session_id, detail) -> None
    def set_fact(self, session_id, kind, payload) -> None
    def get_fact(self, session_id, kind) -> dict[str, Any] | None
    def close(self) -> None
    def __enter__(self) -> SqliteKernel
    def __exit__(self, *exc: object) -> None
```

`locked()` — чтение под общим reentrant-локом; `write_transaction()` — одна
транзакция BEGIN IMMEDIATE с вложенными SAVEPOINT. `session_facts` append-only:
`set_fact` добавляет новую ревизию, `get_fact` возвращает последнюю.
`audit` тоже append-only. Инициализация схемы идемпотентна.

## lise.store

```python
class CorpusStore(Protocol):
    def add_entity(self, kind: EntityKind, payload: Mapping[str, Any], *,
                   topic_id: str | None = None, session_id: str | None = None,
                   step_id: str | None = None) -> str: ...
    def link(self, src_id: str, dst_id: str, rel: str) -> None: ...
    def get(self, entity_id: str) -> CorpusEntity | None: ...
    def update_payload(self, entity_id: str,
                       payload: Mapping[str, Any]) -> None: ...
    def search(self, query: str, *, kind: str | None = None,
               topic_id: str | None = None, limit: int = 20) -> list[CorpusEntity]: ...
    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]: ...
    def by_session(self, session_id: str) -> list[CorpusEntity]: ...

class SqliteCorpusStore:
    def __init__(self, store: LiseStore) -> None
```

Поиск: FTS5 (unicode61, bm25), AND с fallback на OR; при отсутствии индекса —
substring-сканирование. Пустой запрос — последние записи.

## lise.service

```python
REL_CLAIM_PAPER = "claim_of"
REL_HYPOTHESIS_EVIDENCE = "hypothesis_evidence"
HYPOTHESIS_STATUSES = frozenset({"open", "supported", "refuted", "blocked"})
EVIDENCE_KINDS = frozenset({"experiment_note", "claim", "algorithm"})
CLOSING_STATUSES = frozenset({"supported", "refuted"})

def attach_entity(store, kind, payload, *, session_id, topic_id=None,
                  step_id=None, audit="") -> str
def attach_claim(store, claim: Claim, *, session_id, topic_id=None,
                 step_id=None, audit="") -> str
def attach_algorithm(store, algorithm: Algorithm, *, session_id, topic_id=None,
                     step_id=None, audit="") -> str
def attach_experiment_note(store, note: ExperimentNote, *, session_id,
                           topic_id=None, step_id=None, audit="") -> str
def attach_notebook_run(store, *, session_id, notebook, artifact_path, sha256,
                        run_id, text, name="", topic_id=None,
                        step_id=None) -> tuple[str, str]
def list_entities(store, *, session_id=None, topic_id=None, kind=None,
                  limit=50) -> list[dict[str, Any]]
def update_hypothesis(store, hypothesis_id, *, status, evidence_ids=(),
                      note=None, statistics=None, blocked_reason=None,
                      session_id, actor="agent", runs=None) -> dict[str, Any]
```

Каждая прикреплённая сущность, её связи, аудит и session fact фиксируются в
одной транзакции. Неотменяемые правила:

1. claim без `paper_id` и `locator` — отказ;
2. algorithm без sha256 артефакта — отказ;
3. experiment_note с числами без `run_id`/`artifact_path` — отказ;
4. supported/refuted требует ≥1 реального evidence id и статистики с полями
   `test`, `n > 0`, `effect_size`, `p_value` или `padj`,
   `confounders_checked`, `negative_control`; неизвестный id — отказ;
5. blocked требует `blocked_reason` и не несёт статистики;
6. закрытие гипотезы notebook-доказательством требует markers чистого
   Restart & Run All; повторное закрытие сбрасывает старый critic review.

## lise.topics, lise.runs

```python
FACT_TOPIC = "topic_id"
@dataclass(frozen=True) class Topic: id, title, question, created_at, summary=""
def create_topic(store, title: str, question: str = "") -> Topic
def get_topic(store, topic_id: str) -> Topic | None
def set_topic_summary(store, topic_id: str, summary: str) -> None
def set_session_topic(store, session_id: str, topic_id: str) -> None
def topic_corpus(corpus: CorpusStore, store, topic_id: str) -> list[CorpusEntity]
def list_topics(store) -> list[dict[str, Any]]

class RunRegistry(Protocol):
    def find(self, *, run_id: str) -> RunRecord | None: ...
class SqliteRunRegistry:
    def __init__(self, store: LiseStore) -> None
    def register(self, run_id: str, session_id: str) -> None
    def find(self, *, run_id: str) -> RunRecord | None
```

Топик — durable-нить поверх сессий; привязка сессии хранится append-only фактом.
Корпус топика — объединение корпусов его сессий и сущностей топика.

## lise.promote

```python
PROMOTE_TARGETS: tuple[str, ...]
PIPELINE_SCRIPT = "main.nf"
class PromotionTarget(Protocol):
    name: str
    def target_path(self, slug: str, root: Path) -> Path: ...
    def validate(self, content: str) -> None: ...
class PromotionRegistry:  # alias: PromoteRegistry
    def __init__(self) -> None
    targets: dict[str, PromotionTarget]     # copy
    def register(self, target: PromotionTarget) -> None
    def get(self, name: str) -> PromotionTarget
@dataclass(frozen=True) class Promotion:
    id, algorithm_id, session_id, target, status, slug, created_at,
    approved_at, approved_by, payload
    def as_dict(self) -> dict[str, Any]
def create_proposal(store, algorithm_id, *, target, slug, content, root,
                    session_id=None, registry=None) -> Promotion
def get_proposal(store, proposal_id) -> Promotion | None
def list_proposals(store, *, session_id=None, status=None, limit=50) -> list[Promotion]
def approve_proposal(store, proposal_id, *, actor, roots, registry) -> Promotion
class PromoteError(ValueError)       # status=422
class PromoteNotFound(PromoteError)  # status=404
class PromoteStateError(PromoteError) # status=409
```

`create_proposal` только пишет строку БД. `approve_proposal` перепроверяет
digest, путь и формат, записывает одобренные байты атомарно и не перезаписывает
чужой файл; вызов human-gated по контракту.

## lise.tools

```python
class ToolEffect(StrEnum): READ | WRITE | COMPUTE | NETWORK | SHELL
class ToolArgs(BaseModel):         # strict=True, extra="forbid"
class ToolResult:                  # ok, output, summary, data, artifacts,
                                   # run_id, error_code, error, full_output, images
    observation: str               # property
class ToolSpec:                    # name, description, effect, args_model,
                                   # run, parallel_safe=False
class ToolDispatcher:
    def __init__(self, *, allowed_effects: frozenset[ToolEffect] = ...)
    def run(self, spec, arguments: Mapping[str, Any]) -> ToolResult
class ToolRegistry:
    def register(self, spec: ToolSpec) -> None
    def get(self, name: str) -> ToolSpec
    def effects(self) -> dict[str, ToolEffect]
    def all(self) -> dict[str, ToolSpec]
    def specs(self) -> list[dict[str, Any]]
INVALID_ARGUMENTS = "invalid_arguments"
EFFECT_NOT_ALLOWED = "effect_not_allowed"
TOOL_ERROR = "tool_error"
```

Инструменты: `CorpusTools` (`corpus_add`, `corpus_update_hypothesis`,
`corpus_list`), `CiteTools` (`bibtex_export`, `ArtifactSink.put_bytes`),
`PromoteTools` (`promote`). Обработчики не бросают исключение наружу:
возвращают `ToolResult(ok=False, error_code=...)`.

## CLI

Команда `lise` (entry point `lise.cli:main`): `init`, `topics`, `list`,
`show`, `bibtex`, `audit`; у всех `--db` обязателен. Команды только читают
БД (кроме `init`, создающего схему) и не придумывают цитаты.

## Вне контракта

Агентский цикл, LLM-провайдеры, очередь задач, веб-сервер, UI, песочница и
внешние сервисы — ответственность хост-приложения, которое строится поверх
Lise. Их появление в этом пакете требует изменения контракта.
