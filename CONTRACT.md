# CONTRACT — интерфейсы модулей atlas

Единый контракт для параллельной работы. **Не меняй сигнатуры из этого файла.**
Если сигнатура кажется неверной — пиши в отчёте, но реализуй как здесь.

Пакет: `src/atlas/`. Python 3.11+. Зависимости: pydantic v2, pyyaml. Никаких
импортов из `loom` — atlas самостоятельный.

Источник для переноса: `/Users/vitalypesnev/Projects/loom`. Код переносится
(read-only чтение), а не переписывается с нуля. Сохраняй docstring-ы и
комментарии по смыслу: они объясняют правила.

## atlas/kernel.py — T1

```python
class AtlasStore(Protocol):
    def locked(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def add_audit(self, actor: str, action: str, session_id: str | None, detail: str) -> None: ...
    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None: ...

class SqliteKernel:
    def __init__(self, db_path: str | Path) -> None
    @property
    def schema_version(self) -> int
    def locked(self) -> AbstractContextManager[sqlite3.Connection]
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]
    def add_audit(self, actor: str, action: str, session_id: str | None, detail: str) -> None
    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None
    def get_fact(self, session_id: str, kind: str) -> dict[str, Any] | None
    def close(self) -> None
    def __enter__(self) -> "SqliteKernel"
    def __exit__(self, *exc: object) -> None
```

Требования:
- WAL, `PRAGMA foreign_keys=ON`, `check_same_thread=False`, один `threading.RLock`.
- `write_transaction()` — контекст: BEGIN, отдаёт connection, COMMIT на выходе, ROLLBACK на исключении.
- `locked()` — только чтение под локом.
- Схема создаётся в `__init__` (idempotent), версия в таблице `schema_version`.
- Таблицы: `audit(id, actor, action, session_id, detail, created_at)`,
  `session_facts(id, session_id, kind, revision, payload, created_at)` (append-only:
  новая ревизия на каждый set_fact), `corpus_entities`, `corpus_links`, `corpus_topics`,
  `corpus_promotions`, `atlas_runs`, `schema_version`, и FTS5 `corpus_entities_fts`
  с триггерами.
- DDL копируй из `loom/store/schema.py:533-583` и `716-751`.
- `get_fact` возвращает payload последней ревизии или None.

## atlas/runs.py — T1

```python
@dataclass(frozen=True)
class RunRecord:
    run_id: str
    session_id: str

class RunRegistry(Protocol):
    def find(self, *, run_id: str) -> RunRecord | None: ...

class SqliteRunRegistry:
    def __init__(self, store: AtlasStore) -> None
    def register(self, run_id: str, session_id: str) -> None
    def find(self, *, run_id: str) -> RunRecord | None
```

Заменяет `loom.execution.ledger.RunLedger` в corpus-слое (нужен только `find`).

## atlas/store.py — T2

Копия `loom/corpus/store.py` с заменой `loom.store.SessionStore` → `atlas.kernel.AtlasStore`.

```python
class CorpusStore(Protocol):
    def add_entity(self, kind: EntityKind, payload: Mapping[str, Any], *, topic_id=None, session_id=None, step_id=None) -> str
    def link(self, src_id: str, dst_id: str, rel: str) -> None
    def get(self, entity_id: str) -> CorpusEntity | None
    def update_payload(self, entity_id: str, payload: Mapping[str, Any]) -> None
    def search(self, query: str, *, kind: str | None = None, topic_id: str | None = None, limit: int = 20) -> list[CorpusEntity]
    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]
    def by_session(self, session_id: str) -> list[CorpusEntity]

class SqliteCorpusStore:
    def __init__(self, store: AtlasStore) -> None
```

## atlas/service.py — T2

Копия `loom/corpus/service.py` с двумя заменами:
- `SessionStore` → `AtlasStore`;
- `RunLedger(store).find(run_id=value)` → `runs.find(run_id=value)`, где `runs: RunRegistry`.

Публичный API (сохранить имена и поведение):

```python
REL_CLAIM_PAPER = "claim_of"
REL_HYPOTHESIS_EVIDENCE = "hypothesis_evidence"
HYPOTHESIS_STATUSES: frozenset[str]
EVIDENCE_KINDS: frozenset[str]
CLOSING_STATUSES: frozenset[str]

def attach_entity(store, kind, payload, *, session_id, topic_id=None, step_id=None, audit="") -> str
def attach_claim(store, claim: Claim, *, session_id, topic_id=None, step_id=None, audit="") -> str
def attach_algorithm(store, algorithm: Algorithm, *, session_id, topic_id=None, step_id=None, audit="") -> str
def attach_experiment_note(store, note: ExperimentNote, *, session_id, topic_id=None, step_id=None, audit="") -> str
def attach_notebook_run(...)  # если есть в loom — перенести как есть
def list_entities(store, *, session_id=None, topic_id=None, kind=None, limit=50) -> list[dict[str, Any]]
def update_hypothesis(store, hypothesis_id, *, status, evidence_ids=(), note=None, statistics=None, blocked_reason=None, runs: RunRegistry | None = None, session_id: str | None = None) -> dict[str, Any]
```

ВАЖНО: в loom `update_hypothesis` берёт session_id из сущности гипотезы.
Если в loom он параметр — сохрани как в loom и добавь `runs` рядом.

## atlas/topics.py — T3

Копия `loom/corpus/topics.py` с `SessionStore` → `AtlasStore`.
API: `FACT_TOPIC`, `COUNTER_KINDS`, `Topic`, `create_topic`, `get_topic`,
`list_topics`, `set_topic_summary`, `set_session_topic`, `topic_corpus`.

## atlas/promote.py — T3

Переработка `loom/corpus/promote.py`: убрать импорты `loom.agent.skills` и
`loom.registry.loader` — они заменяются плагинами.

```python
class PromotionTarget(Protocol):
    name: str
    def target_path(self, slug: str, root: Path) -> Path: ...
    def validate(self, content: str) -> None: ...   # raises ValueError

class PromotionRegistry:
    def register(self, target: PromotionTarget) -> None
    def get(self, name: str) -> PromotionTarget      # KeyError → PromoteError

PROMOTE_TARGETS: tuple[str, ...] = ()   # имена зарегистрированных целей

@dataclass(frozen=True)
class Promotion: ...   # как в loom

def create_proposal(store, algorithm_id, *, target, slug, content, root, session_id=None) -> Promotion
def approve_proposal(store, proposal_id, *, actor, roots, registry: PromotionRegistry) -> Promotion
def get_proposal(store, proposal_id) -> Promotion | None
def list_proposals(store, *, status=None) -> list[Promotion]
class PromoteError(ValueError): status = 422
class PromoteNotFound(PromoteError): status = 404
class PromoteStateError(PromoteError): status = 409
```

Сохранить из loom: проверку sha256 артефакта, отказ при расхождении digest,
atomic write (tempfile + os.replace), audit-событие `promote.approve`,
запрет писать вне `roots`, лимит размера 1 MB.

## atlas/tools/ — T4

- `base.py` — копия `loom/agent/tools/base.py` без изменений (он generic).
- `corpus.py` — копия `loom/agent/tools/corpus.py`; `CorpusTools(store, session_id, topic_id=...)`;
  `update_hypothesis` получает `runs` из конструктора (атрибут `self._runs`), по умолчанию None.
- `cite.py` — копия `loom/agent/tools/cite.py`; вместо `ArtifactStore` —
  протокол `ArtifactSink` с методом `put_bytes(session_id: str, name: str, data: bytes) -> str`.
- `promote.py` — копия `loom/agent/tools/promote.py`, но `create_proposal` получает
  `registry: PromotionRegistry` и `root: Path` из конструктора.

## Тесты

- conftest.py (T1): фикстуры `kernel(tmp_path)` → SqliteKernel, `store(kernel)` → SqliteCorpusStore,
  `runs(kernel)` → SqliteRunRegistry.
- Переноси из loom: `tests/test_corpus_store.py`, `test_corpus_service.py`,
  `test_corpus_topics.py`, `test_corpus_statistics.py`, `test_corpus_hypothesis.py`,
  `test_corpus_search.py`, `test_promote_pipeline*.py` (адаптировать под плагины).
- Заменяй в тестах `SessionStore(...)` на фикстуру `kernel`.

## Правила работы

1. Пиши только свои файлы из списка владения. Чужие не трогай.
2. `python3 -m pytest tests/ -q` из `atlas-staging` — точечная проверка своих тестов.
3. Отчёт: что сделано, что не удалось, `STATUS: ok|partial|failed`.
