# CONTRACT.md — публичный контракт Lise

Версия контракта: **0.21.0** (совпадает с `lise.__version__`).
Версия схемы БД: **13** (`lise.kernel.SCHEMA_VERSION`).

Lise — независимый open-source пакет: типизированная память исследовательского
корпуса по научной литературе. Корпус хранит статьи, прочитанные из них
утверждения, методы, гипотезы и канонические сущности вместе с доказательством
каждого утверждения.
Ничто не попадает в корпус без провенанса.

Runtime-зависимостей нет: только стандартная библиотека Python 3.11+.

Сигнатуры ниже стабильны. Изменение сигнатуры, удаление параметра, ослабление
правила провенанса или новая версия схемы БД — отдельное решение с обновлением
этого файла. Добавление параметров со значением по умолчанию, новых модулей и
новых типов сущностей — совместимое расширение.

## Северная звезда

**Hypothesis- & Question-Driven Delta Engine.** Lise существует, чтобы быстро
давать исследователю точную общую картину его области интереса: по запросу
(что он изучает или что хочет найти) показать, что из его гипотез и из
прочитанных статей подтвердилось другими статьями, что не подтвердилось
(включая отрицательные результаты), какие статьи повторяют другие
(воспроизведение или иные причины), и где остаются пробелы. Обзор —
структурированная карта доказательств, а не связная проза: от каждого вывода
он ведёт к статье, дословному абзацу источника и объяснению, почему система
приняла именно это решение.

Польза измеряется **сжатием внимания без потери доверия**: сколько страниц
исследователь не прочитал сам, при гарантии, что ни одна прочитанная за него
строка не выдумана и не опирается на отозванный источник.

**Правило отбора:** изменение входит в контракт, только если усиливает этот
движок — его субстрат (проверяемые claim'ы, темпоральные рёбра, гипотезы,
матрица противоречий, дедупликация, отзывы) или его измеримость. Функция, не
приближающая ответ «что это меняет для моей гипотезы или области?», не входит,
какой бы красивой ни была.

**Полнота — двух видов, и их нельзя путать.** Lise гарантирует *полноту
входа*: модель читает весь релевантный текст статьи, а обрезка входа допустима
только явная (флаг `truncated`, запись в отчёт рана) и не может молча выбрасывать
results, discussion и таблицы. Lise гарантирует и *полноту покрытия относительно
вопроса*: для заданной гипотезы или области извлекаются все релевантные
результаты, включая отрицательные, — пропуск результата делает вердикт
«не подтвердилось» ложным, поэтому неполнота покрытия измеряется и считается
дефектом, а не предупреждением. При этом Lise не превращает каждое предложение
статьи в claim: утверждение без результата и без отношения к вопросу — шум, и
его отсутствие дефектом не является.

**Анти-цели:** не генератор обзоров и не RAG-чатбот; не максимизирует число
claim'ов ценой шума; не пишет свой PDF/HTML-парсер; не тащит
runtime-зависимости и векторные БД; не ослабляет правила отказа ради удобства.

Текущий экстрактор режет вход по позиции и отклоняет батч целиком; это
известный разрыв с требованием полноты, закрываемый в ближайшей фазе, а не
разрешённое поведение.

Контракт гарантирует **субстрат** движка; оркестрация, LLM-шаги и триаж
остаются на хосте (см. «Вне контракта»).

## lise.models

```python
from typing import Literal

EntityKind = Literal["paper", "claim", "method", "hypothesis", "entity"]
MAX_PAYLOAD_BYTES = 4096
MAX_QUOTE_CHARS = 2000
MAX_ABSTRACT_CHARS = 3000
SOURCE_KINDS: frozenset[str]   # pubmed, europepmc, pmc, openalex, crossref,
                               # biorxiv, medrxiv, unpaywall, arxiv, manual,
                               # local_file
ALLOWED_USE: frozenset[str]
HYPOTHESIS_STATUSES: frozenset[str]  # open, supported, refuted, blocked
EVIDENCE_RELATIONS: frozenset[str]   # supports, refutes, neutral
IDENTIFIER_SCHEMES: tuple[str, ...]  # pmid, pmcid, doi, openalex_id, arxiv, local
IDENTIFIER_FIELDS: dict[str, str]   # scheme -> payload field; arxiv -> arxiv_id,
                                    # local -> local_id
LOCAL_ID_PATTERN: re.Pattern[str]   # [a-z0-9][a-z0-9._-]{0,63}
LINEAGE_FIELDS: tuple[str, ...]      # agent, model, prompt_version, tool, query, run_id
FACET_KEYS: frozenset[str]           # system, intervention, outcome, outcome_class,
                                     # direction, study_type, sample_size,
                                     # analysis_scope, timepoint
ANALYSIS_SCOPES: frozenset[str]      # primary, subgroup, sensitivity, secondary,
                                     # unspecified; analysis_scope is lowercased
OUTCOME_POLARITY: dict[str, str]     # outcome class -> higher_better | higher_worse | axis
def effect_of(facets: Mapping[str, Any]) -> str | None  # better | worse | none | None
REQUIRED_FACETS: frozenset[str]      # system, intervention, outcome, direction,
                                     # study_type — the set the matrix compares
EXTRACTION_FACETS: frozenset[str]    # REQUIRED_FACETS + outcome_class — the set the
                                     # extraction seam refuses a claim without
EFFECT_DIRECTIONS: frozenset[str]    # increase, decrease, no_effect, mixed, unclear
STUDY_TYPES: frozenset[str]          # rct, in_vivo, in_vitro, ex_vivo, observational,
                                     # case_report, meta_analysis, review, modeling
OUTCOME_CLASSES: frozenset[str]      # tumor_burden, tumor_initiation, cell_growth,
                                     # survival, body_weight, glucose, ketones,
                                     # tumor_metabolism, lipids,
                                     # insulin_sensitivity, insulin_resistance,
                                     # insulin_level, insulin_homeostasis (legacy),
                                     # immune_response, gene_expression,
                                     # protein_activity, histology, microbiome,
                                     # cognition, symptom_severity,
                                     # treatment_response, clinical_outcome (legacy),
                                     # adverse_event,
                                     # coagulation, drug_level, imaging_quality,
                                     # meta_summary, other
MAX_FACET_CHARS = 200
ENTITY_TYPES: frozenset[str]         # gene, protein, chemical, disease, phenotype,
                                     # pathway, cell_type, anatomy, organism, dataset, concept
RESOLVE_METHODS: frozenset[str]       # curie, label, alias, manual
MAX_ENTITY_NAME_CHARS = 200
MAX_ENTITY_ALIASES = 16
MAX_CURIE_CHARS = 128
MAX_ENTITY_SOURCE_CHARS = 200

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
    arxiv_id: str | None = None
    local_id: str | None = None
    artifact_map_sha256: str | None = None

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
class EntityNode:
    type: str
    label: str
    curie: str | None = None
    aliases: tuple[str, ...] = ()
    source: str = "manual"
    license: str = ""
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
def published_day(body: Mapping[str, Any]) -> str | None: ...
def citation_token(paper_id: str, offsets: tuple[int, int], quote: str) -> str: ...
def normalize_identifier(scheme: str, value: str) -> str | None: ...
def canonical_identifiers(payload: Mapping[str, Any]) -> dict[str, str]: ...
def identity_key(kind: str, payload: Mapping[str, Any]) -> str | None: ...
def normalize_entity_name(value: str) -> str: ...
def normalize_curie(value: str) -> str: ...
def canonical_entity_names(payload: Mapping[str, Any]) -> tuple[str, ...]: ...
```

`canonical_payload` — единственная точка проверки формы, правил провенанса и
размера payload. Возвращает канонический JSON-совместимый dict; при нарушении
правил или превышении бюджета бросает `ValidationError`. Псевдо-вид "decision"
проверяет только канонический бюджет 4 KiB (у решения нет формы сущности).

`published_day(body)` возвращает день из `published_at` payload в форме
`YYYY-MM-DD` (время суток отбрасывается) или `None`, если даты нет или она не
является календарной; сегодняшняя дата не подставляется.

Правила моделей:

- paper называет хотя бы один идентификатор: `pmid`, `pmcid`, `doi`,
  `openalex_id`, `arxiv_id` или `local_id`; отозванная статья обязана назвать
  `retraction_checked_at`;
- `local_id` — ручной идентификатор статьи без DOI/PMID: короткий slug по
  `LOCAL_ID_PATTERN`, приводится к нижнему регистру, префикс `local:` снимается.
  Локальная статья, у которой нет внешнего идентификатора, обязана объявить
  `artifact_sha256`: текст — единственное доказательство, что она существует;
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
- `artifact_map_sha256` — digest карты смещений (JATS/PDF): 64 hex, требует
  `artifact_sha256`, потому что карта описывает именно этот текст;
- `arxiv_id` — последний фолбэк идентичности: `arXiv:2101.00001v2` нормализуется
  до `2101.00001`; статья с одним arXiv id допустима, пока у неё нет DOI;
- локальная статья без внешнего идентификатора обязана объявить
  `artifact_sha256`; `attach_paper` выводит его из `artifact_text`, так что
  вызывающему не нужно считать digest самому;
- `lineage` — отображение полей из `LINEAGE_FIELDS` со строковыми значениями;
  неизвестное поле — отказ; пустые значения не сохраняются, пустой lineage
  превращается в `None`;
- `facets` — закрытые ключи `FACET_KEYS`; `direction`, `study_type` и
  `outcome_class` проверяются по своим словарям и приводятся к нижнему регистру,
  остальные значения — свободный текст до `MAX_FACET_CHARS`; неизвестный ключ или
  значение — отказ. У уже сохранённого claim фасеты остаются необязательными:
  исторический корпус не переписывается. Шов извлечения (`lise.extractor`) требует
  `EXTRACTION_FACETS` — пять фасетов матрицы и `outcome_class`, — потому что без
  первых матрица не может сравнить claim, а без класса `lise.novelty` не может
  собрать кластер; `sample_size` в набор не входит — он меняет мощность, а не
  условия эффекта. `outcome_class` — грубый закрытый класс исхода (как
  `study_type` для дизайна): он говорит, что именно измерено, а свободный `outcome`
  рядом сохраняет формулировку авторов. Матрица противоречий сравнивает класс,
  когда его называют оба claim'а (`basis: "outcome_class"`), и свободный
  `outcome` иначе: «tumor incidence» и «tumor growth» — разные классы, и
  склейка дала бы ложное противоречие;
- `outcome_class` `clinical_outcome` — legacy-ось: новые claim'ы используют
  `symptom_severity` (`higher_worse`) и `treatment_response`
  (`higher_better`), потому что тяжесть симптома и доля ответивших — разные
  концы одной темы;
- `outcome_class` `insulin_homeostasis` — legacy-ось, только объявляется:
  новые claim'ы используют `insulin_sensitivity` (`higher_better`),
  `insulin_resistance` и `insulin_level` (`higher_worse`), потому что уровень
  инсулина и чувствительность к нему — разные исходы;
- `analysis_scope` — закрытый словарь `ANALYSIS_SCOPES` (`primary`, `subgroup`,
  `sensitivity`, `secondary`, `unspecified`), нижний регистр; `timepoint` —
  свободная строка до `MAX_FACET_CHARS` с сохранением регистра. Оба необязательны
  и не входят в `EXTRACTION_FACETS`; промпт называет закрытый список
  `ANALYSIS_SCOPES` и свободный `timepoint` с примерами, иначе модель выдумывает
  значение вроде `single case`, и шов отвергает весь батч статьи (измерено
  30.11: одна статья из восьми потеряла все 10 claim'ов). Полярность живёт в коде:
  `OUTCOME_POLARITY` и `effect_of` дают `better | worse | none` или `None` для
  `axis`/`mixed`/`unclear`.
- entity называет `type` из закрытого словаря `ENTITY_TYPES` (регистр не важен),
  непустой `label` до `MAX_ENTITY_NAME_CHARS`, до `MAX_ENTITY_ALIASES` алиасов,
  канонический `curie` и непустой `source` до `MAX_ENTITY_SOURCE_CHARS`;
  `EntityNode.source` по умолчанию `"manual"`, но в сохранённом payload поле
  обязательно; `license` — строка до 200 символов;
- сохранённые `label` и `aliases` держат исходное написание (пробелы по краям
  обрезаются); для сопоставления имена нормализуются: NFKC, сжатие пробелов,
  casefold; внутренняя пунктуация сохраняется, поэтому `IL-6` и `IL6` — разные
  имена. `canonical_entity_names` возвращает нормализованные label и алиасы
  в этом порядке без дубликатов; алиас, совпавший с label после нормализации,
  отбрасывается;
- CURIE нормализуется как `PREFIX:REF`: префикс в верхний регистр, ссылка
  сохраняется как есть; `https://identifiers.org/` и повторённый префикс
  отбрасываются; длина не больше `MAX_CURIE_CHARS`, пустой `PREFIX` или `REF` —
  отказ `ValidationError`;
- payload одной сущности не больше `MAX_PAYLOAD_BYTES` (4 KiB, UTF-8), lineage
  входит в этот бюджет.

## lise.matching

Форма имени для сопоставления с текстом — отдельно от идентичности.
`normalize_entity_name` остаётся точной: «IL-6» и «IL6» — разные ключи, а
сохранённое имя не переписывается. `match_form` отвечает на другой вопрос:
значение фасета «ketogenic diets» и сущность «ketogenic diet» называют одно
условие.

```python
MIN_MENTION_NAME_CHARS = 3

def match_form(value: str) -> str: ...

class NameIndex:
    def __init__(self, names: Iterable[tuple[str, str, str]],
                 *, min_chars: int = 0) -> None: ...
    def matches(self, text: str)
        -> list[tuple[int, int, str, tuple[tuple[str, str], ...]]]: ...
    def names_in(self, text: str) -> dict[str, frozenset[str]]: ...
    def owners_of(self, name: str) -> frozenset[str]: ...

@dataclass(frozen=True)
class CorpusNames:
    epoch: int
    names: tuple[tuple[str, str, str], ...]
    synonyms: Mapping[str, frozenset[str]]

    @classmethod
    def from_names(cls, epoch: int,
                   names: Iterable[tuple[str, str, str]]) -> CorpusNames: ...
    def index(self, min_chars: int = 0) -> NameIndex: ...
```

- NFKC, регистр и пробелы сворачиваются как в `normalize_entity_name`, затем
  **число**: `ies` → `y`, конечная `s` отбрасывается;
- неоднозначные окончания не трогаются: `ss`, `us`, `is`, `ses`, `ous`,
  `ics`, а также `species`/`series`; `analyses` и `doses` остаются собой —
  неверное единственное число хуже пропущенного;
- дефисы и короткие слова не меняются: `SD-UR` и `KD` остаются собой и
  разрешаются только алиасом сущности;
- форма применяется к обеим сторонам матчинга — к именам корпуса при
  построении индекса и к тексту фасета — и никогда не пишется в payload;
- `NameIndex` — один trie на все имена корпуса; два вопроса к нему остаются
  разными: `matches` — правило mentions (leftmost-longest, один спан на
  позицию, `min_chars` отсекает короткие имена), `names_in` — правило
  сравнения (все имена, которые называет значение, включая вложенные);
  `owners_of` — точное имя, не скан;
- граница слова — буква/цифра/`_`: «il-6» не матчится внутри «il-6b», но
  матчится в «il-6 levels» и «il-6-receptor»;
- `NameIndex` читают `lise.extract` (mentions), `lise.resolve` и
  `lise.novelty` (сравнение), поэтому правила границы и числа не расходятся
  между матчером и резолвером;
- `CorpusNames` — неизменяемый снимок имен на один `entity_names_epoch`;
  `index()` мемоизирован по `min_chars`. Любая запись имени увеличивает epoch,
  поэтому следующий вызов получает новые имена, синонимы и индексы.

## lise.vocabulary

Курируемый словарь условий: компараторы (`standard diet`, `vehicle`,
`placebo`) и формы диеты. Артефакт — `src/lise/data/conditions.json` в
пакете, читается `importlib.resources`; загрузка в корпус идёт тем же швом
`service.attach_entity`, поэтому существующий узел получает алиасы, а не
дубль.

```python
@dataclass(frozen=True)
class ConditionEntry: label, entity_type, aliases, note
def condition_vocabulary() -> tuple[ConditionEntry, ...]: ...
def seed_conditions(store, *, session_id: str,
                    run_id: str | None = None) -> dict[str, Any]: ...
```

- артефакт валидируется при чтении: версия, непустые `label`/`type`/
  `aliases`, заметка о причине;
- `seed_conditions` идемпотентен: повторный прогон даёт `new_entities = 0` и
  не меняет payload существующих узлов;
- словарь — не догадка: алиасы собраны из написаний корпуса (конфликтный
  кластер `bench/conflict` и тема omega-3/placebo), а `vehicle`/`placebo`
  остаются общим словарём, даже если конкретный кластер их не использует;
  неверное слияние — неверная идентичность во всех будущих вердиктах,
  поэтому список короткий и ревьюится как артефакт;
- `entity_type` обязан входить в `ENTITY_TYPES`; при совпадении label или
  алиаса узел обогащается, а при чужом типе слияния нет.

## lise.artifacts

```python
@dataclass(frozen=True)
class ArtifactRef:
    sha256: str
    uri: str
    chars: int
    bytes: int

MAX_TEXT_CHARS = 64 * 1024 * 1024

class ArtifactStore(Protocol):
    def put(self, text: str) -> ArtifactRef: ...
    def get(self, sha256: str) -> str: ...
    def has(self, sha256: str) -> bool: ...
    def put_bytes(self, data: bytes) -> ArtifactRef: ...
    def get_bytes(self, sha256: str) -> bytes: ...

def normalize_text(text: str) -> str: ...
def sha256_of(text: str) -> str: ...
def check_quote(text: str, offsets: tuple[int, int], quote: str) -> str | None: ...

class InMemoryArtifactStore:
    def put(self, text: str) -> ArtifactRef: ...
    def get(self, sha256: str) -> str: ...  # LookupError when absent
    def has(self, sha256: str) -> bool: ...
    def put_bytes(self, data: bytes) -> ArtifactRef: ...
    def get_bytes(self, sha256: str) -> bytes: ...

class FileArtifactStore:
    def __init__(self, root: str | Path, *, compresslevel: int = 6) -> None: ...
    @property
    def root(self) -> Path: ...
    def put(self, text: str) -> ArtifactRef: ...
    def get(self, sha256: str) -> str: ...  # LookupError when absent
    def has(self, sha256: str) -> bool: ...
    def put_bytes(self, data: bytes) -> ArtifactRef: ...
    def get_bytes(self, sha256: str) -> bytes: ...  # LookupError when absent or swapped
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
  становится способом отдать другой файл под валидным digest; каталог-шард
  (первые два символа) проверяется отдельно — symlink на него открывал бы чужой
  каталог;
- текст лежит сжатым (`<digest>.txt.gz`, gzip с `mtime=0` и пустым FNAME —
  байты воспроизводимы), но digest и все проверки считаются от несжатого
  текста: сжатие — деталь хранения, а не адресации. На реальных статьях это
  78.7% экономии (523 КБ → 111 КБ на четырёх текстах) при ~0.9 мс на сжатие и
  ~1.0 мс на распаковку одного артефакта; несжатый `<digest>.txt` старого стора
  читается по-прежнему, битый .gz — `LookupError`, а не пустой текст;
- текстовые и бинарные полезные нагрузки делят digest, но не форму хранения:
  `put` пишет и проверяет только текстовые файлы, `put_bytes` — только `.bin`.
  Иначе одинаковые байты, положенные однажды как файл, делали текст
  «присутствующим», а `get` отдавал `LookupError`: статья получала висящий
  `artifact_uri`, и цитаты переставали проверяться;
- `get_bytes` сверяет digest прочитанного: для бинарной нагрузки ниже нет
  проверяющего слоя, и подмена `.bin` иначе прошла бы молча. Текст проверяет
  сервис (там различаются `digest_mismatch` и `artifact_missing`), поэтому
  `get` намеренно отдаёт текст как есть;
- распаковка ограничена `MAX_TEXT_CHARS` (64 Ми символов): gzip-бомба не должна
  решать, сколько памяти потратить; превышение — `LookupError`;
- `compresslevel` обязан быть целым 0–9; временный файл удаляется и при ошибке
  записи, а не только при проигранной гонке.

## lise.kernel

```python
SCHEMA_VERSION = 13

class SchemaError(RuntimeError): ...

class LiseStore(Protocol):
    def locked(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...
    def add_audit(self, actor: str, action: str, session_id: str | None,
                  detail: str, run_id: str | None = None) -> None: ...
    def audit_page(self, limit: int = 20) -> list[dict[str, Any]]: ...
    def audit_by_action(self, action: str,
                        limit: int | None = None) -> list[dict[str, Any]]: ...
    def set_fact(self, session_id: str, kind: str,
                 payload: Mapping[str, Any]) -> None: ...
    def corpus(self) -> CorpusStore: ...
    def names_snapshot(self) -> CorpusNames: ...
    def put_artifact(self, sha256: str, *, uri: str, chars: int, size: int) -> None: ...
    def get_artifact(self, sha256: str) -> dict[str, Any] | None: ...
    def add_run(self, run_id: str, *, model: str = "", prompt_version: str = "",
                knowledge_cutoff: str = "", seed: str = "",
                spend_usd: float = 0.0,
                payload: Mapping[str, Any] | None = None) -> None: ...
    def get_run(self, run_id: str) -> dict[str, Any] | None: ...

class SqliteKernel:
    def __init__(self, db_path: str | Path) -> None: ...
    @property
    def schema_version(self) -> int: ...
    # остальные методы — как в LiseStore, плюс close/__enter__/__exit__
```

`locked()` — чтение под общим reentrant-локом; `write_transaction()` — одна
транзакция записи с вложенными SAVEPOINT. Факты сессии и аудит — append-only:
`set_fact` добавляет ревизию.

`corpus()` — единственный способ получить корпусный адаптер: доменный слой не
выполняет SQL и не знает, SQLite под ним или другой бэкенд.

`put_artifact` идемпотентен по digest, `add_run` идемпотентен по id рана
(повторный вызов сохраняет первый манифест), `get_run` возвращает манифест с
раскодированным `payload`.

`audit_by_action(action, limit=None)` отдаёт строки одного действия, новые
сверху; `limit=None` — все строки. Читатель, который хочет не добавить дубль,
обязан увидеть всю историю действия, поэтому ограничение — параметр, а не
дефолт: журнал append-only, и запись фальсификации сверяется с ним целиком.

Миграции: БД lise 0.1 (таблица `schema_version`) отвергается `SchemaError`; БД
новее пакета отвергается `SchemaError`; БД версии 1 мигрирует на месте до версии 2
в одной транзакции, с обратным заполнением `dedupe_key` и `paper_identifiers` и
без удаления строк. Версия 3 пересобирает `corpus_links` в append-only таблицу,
где старые рёбра становятся версией 1, и добавляет `corpus_entities.published_at`
с обратным заполнением из payload. Версия 4 добавляет sidecar-таблицу
`corpus_entity_names(type, name, node_id, created_at)` с первичным ключом
`(type, name)` и индексом по `node_id`, три колонки `corpus_links` —
`justification`, `source`, `resolve_method` — и BEFORE INSERT-триггер
`corpus_links_require_provenance`: ребро без непустых `justification` и `source`
отвергается. Строки v3 остаются с NULL-провенансом: миграция метаданная, без
пересборки таблицы и без бэкфилла. Версия 5 даёт рёбрам дневную границу
(`valid_from`/`valid_to`) с обратным заполнением из даты статьи. Версия 6
добавляет `paper_supplements(paper_id, filename, source_url, media_type,
license, allowed_use, status, artifact_sha256, bytes, retrieved_at, run_id,
problem)` — с CHECK на `allowed_use` и `status` — и индекс по `status`;
существующие статьи и рёбра не трогаются. Версия 7 добавляет лексические
индексы `corpus_claims_fts` и `corpus_papers_fts` (FTS5, самостоятельные
таблицы) с триггерами на `corpus_entities` и заполняет их из уже лежащих
claim'ов и статей. Повторная инициализация текущей схемы не меняет результат.

## lise.store

```python
class Link:
    src_id: str
    dst_id: str
    rel: str
    confidence: float
    reviewer_id: str
    created_at: str
    version: int = 1
    run_id: str | None = None
    justification: str | None = None
    source: str | None = None
    resolve_method: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None

@dataclass(frozen=True)
class SearchHit:
    id: str
    kind: str  # 'claim' или 'paper', единственное число
    title: str
    snippet: str
    score: float

@dataclass(frozen=True)
class SearchPage:
    hits: tuple[SearchHit, ...]
    next_cursor: str | None

class CorpusStore(Protocol):
    def add_entity(self, kind: EntityKind, payload: Mapping[str, Any], *,
                   topic_id: str | None = None, session_id: str | None = None,
                   dedupe_key: str | None = None,
                   run_id: str | None = None) -> str: ...
    def link(self, src_id: str, dst_id: str, rel: str, *,
             justification: str, source: str,
             confidence: float = 1.0, reviewer_id: str = "agent",
             run_id: str | None = None,
             resolve_method: str | None = None,
             valid_from: str | None = None,
             valid_to: str | None = None) -> None: ...
    def get(self, entity_id: str) -> CorpusEntity | None: ...
    def get_many(self, entity_ids: Sequence[str]) -> dict[str, CorpusEntity]: ...
    def update_payload(self, entity_id: str, payload: Mapping[str, Any]) -> None: ...
    def search(self, query: str, *, kind: str | None = None,
               topic_id: str | None = None, limit: int = 20,
               published_before: str | None = None) -> list[CorpusEntity]: ...
    def find_claims(self, query: str, *, paper_id: str | None = None,
                    limit: int = 10) -> list[CorpusEntity]: ...
    def find_papers(self, query: str, *, limit: int = 10) -> list[CorpusEntity]: ...
    def search_page(self, query: str, *, kind: str, limit: int = 20,
                    cursor: str | None = None) -> SearchPage: ...
    def page(self, *, kind: str | None = None, topic_id: str | None = None,
             session_id: str | None = None, limit: int = 50,
             offset: int = 0, before_id: str | None = None,
             published_before: str | None = None) -> list[CorpusEntity]: ...
    def count(self, *, kind: str | None = None, topic_id: str | None = None,
              session_id: str | None = None,
              published_before: str | None = None) -> int: ...
    def overview(self) -> dict[str, Any]: ...
    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]: ...
    def by_session(self, session_id: str) -> list[CorpusEntity]: ...
    def links_of(self, entity_id: str, *, rel: str | None = None,
                 as_of: str | None = None) -> list[Link]: ...
    def links_to(self, entity_id: str, *, rel: str | None = None,
                 as_of: str | None = None) -> list[Link]: ...
    def link_versions(self, src_id: str, dst_id: str, rel: str) -> list[Link]: ...
    def find_by_dedupe_key(self, dedupe_key: str) -> CorpusEntity | None: ...
    def index_identifiers(self, paper_id: str, identifiers: Mapping[str, str]) -> None: ...
    def identifiers_of(self, paper_id: str) -> dict[str, str]: ...
    def resolve_paper(self, identifiers: Mapping[str, str]) -> str | None: ...
    def find_entities_by_names(self, entity_type: str,
                               names: Sequence[str]) -> dict[str, str]: ...
    def names_of_entity(self, node_id: str) -> list[str]: ...
    def all_entity_names(self) -> list[tuple[str, str, str]]: ...
    def names_snapshot(self) -> CorpusNames: ...
    def add_hypothesis_version(self, hypothesis_id: str, *, version: int,
                               status: str, note: str | None,
                               evidence_count: int, actor: str,
                               run_id: str | None = None) -> None: ...
    def hypothesis_versions(self, hypothesis_id: str) -> list[dict[str, Any]]: ...
    def add_topic(self, topic_id: str, *, title: str, question: str,
                  created_at: str) -> None: ...
    def get_topic(self, topic_id: str) -> dict[str, Any] | None: ...
    def topic_summaries(self) -> list[dict[str, Any]]: ...
    def add_supplement(self, paper_id: str, *, filename: str, source_url: str,
                       media_type: str = "", license: str = "",
                       allowed_use: str = "unknown") -> None: ...
    def supplements_of(self, paper_id: str) -> list[dict[str, Any]]: ...
    def pending_supplements(self, *, limit: int = 100) -> list[dict[str, Any]]: ...
    def mark_supplement(self, paper_id: str, filename: str, *, status: str,
                        artifact_sha256: str | None = None,
                        bytes: int | None = None,
                        retrieved_at: str | None = None,
                        run_id: str | None = None, problem: str = "") -> None: ...

class SqliteCorpusStore:
    def __init__(self, store: LiseStore) -> None: ...
```

Правила стора:

- весь SQL корпуса живёт здесь; `lise.service`, `lise.topics` и `lise.cli`
  вызывают методы и не открывают соединение;
- `add_supplement` идемпотентен по паре (paper_id, filename): повторное
  обнаружение обновляет URL, тип и лицензию, но не сбрасывает уже полученный
  статус; `mark_supplement` — единственный способ сменить статус, а CHECK схемы
  не даёт записать статус вне `discovered|fetched|skipped_license|error`;
- `page` — страница в порядке убывания вставки (новейшие первыми) через
  LIMIT/OFFSET; `limit <= 0` возвращает пустой список; отрицательный
  `offset` считается нулём; `count` считает ту же область без материализации;
- `published_before` — отсечка по дате публикации: строгое `<` по
  `corpus_entities.published_at`, статьи с неизвестной датой в выборку не
  попадают, не-ISO дата — отказ `ValueError`, а не пустая страница; колонка
  хранит только дату `YYYY-MM-DD` (время суток из payload отбрасывается,
  невалидная календарная дата считается неизвестной), заполняется при каждой
  записи и бэкфиллится миграцией v3;
- `page(before_id=...)` — keyset-продолжение: страница начинается строго ниже
  сущности с этим id по `rowid`, без `OFFSET`, поэтому глубокая страница стоит
  столько же, сколько первая; фильтры области применяются как обычно; `offset`
  и `before_id` вместе — отказ, неизвестный `before_id` — отказ, а не пустая
  страница;
- область топика едина для `page`, `count`, `search` и `by_topic`: сущности с
  `topic_id` плюс сущности сессий, чей последний факт указывает на топик;
  иначе счётчики `list_topics`, выдача `list_entities` и экспорт BibTeX расходятся;
- дубликат идентичности поднимает доменную `DuplicateKeyError`, а не исключение
  драйвера: сервисный слой не знает, SQLite под ним или Postgres;
- `update_payload` допускает paper, hypothesis и entity: claim и method
  append-only, правка цитаты на месте обошла бы проверку артефакта; для entity
  пересчитывается `dedupe_key` (в том числе сброс в NULL, если CURIE исчез),
  а индекс имён перестраивается заново;
- ребро append-only и версионируется: повторный `link` с тем же состоянием —
  `confidence`/`reviewer_id`/`run_id`/`justification`/`source`/
  `resolve_method`/`valid_from`/`valid_to` — ничего не пишет, любое другое
  состояние добавляет версию + 1; `links_of`/`links_to` отдают только последнюю
  версию каждого ребра, `link_versions` — всю историю; `UPDATE`/`DELETE` по
  `corpus_links` отвергаются триггерами БД, а не соглашением;
- `valid_from` и `valid_to` у `Link` и в `link` — даты `YYYY-MM-DD`, каждая может
  быть `NULL` (неизвестное начало или открытое ребро). `_day` пропускает только
  `None` и настоящую календарную дату длиной ровно 10 символов; `2026-13-01`,
  `2026-1-1` и `valid_to < valid_from` — отказ `ValidationError`. Обе границы
  входят в сравнение состояния, поэтому изменение любой из них добавляет версию;
- `as_of` в `links_of`/`links_to` проходит ту же проверку `_day` и оставляет
  только рёбра с `valid_from IS NOT NULL AND valid_from <= as_of AND
  (valid_to IS NULL OR valid_to > as_of)` — полуоткрытый интервал
  `[valid_from, valid_to)`: в день закрытия ребро уже не видно. Ребро без
  `valid_from` не входит ни в один исторический срез, но остаётся в выдаче без
  `as_of`;
- `justification` и `source` в `link` обязательны (keyword-only): оба
  обрезаются и должны быть непустыми, иначе `ValidationError`; лимиты — 2000 и
  200 символов соответственно. Пустое ребро не может попасть в БД даже
  в обход стора: триггер `corpus_links_require_provenance` отвергает вставку;
- `add_entity` для `entity` индексирует нормализованные label и алиасы в
  `corpus_entity_names`; имя, уже принадлежащее другому узлу того же `type`,
  поднимает `DuplicateKeyError` с id владельца. При `update_payload` тот же
  конфликт превращается в `ValidationError`, тоже называющую владельца;
- `find_entities_by_names(entity_type, names)` ищет по уже нормализованным
  именам и возвращает только найденные пары `name -> node_id` (имя без
  нормализации не совпадёт); `names_of_entity(node_id)` отдаёт нормализованные
  имена узла в отсортированном порядке; `all_entity_names()` отдаёт весь
  индекс как `(type, name, node_id)`, отсортированный по `(type, name)` —
  это вход детерминированного экстрактора. `names_snapshot()` отдаёт один
  `CorpusNames` на процесс, пока `entity_names_epoch` не изменился; после
  записи имени снимок и все его индексы пересоздаются.
- `dedupe_key` уникален частичным индексом: повторная вставка той же
  идентичности поднимает `sqlite3.IntegrityError`, а не создаёт дубликат;
- `resolve_paper` ищет статью по любому из переданных канонических
  идентификаторов и по `dedupe_key`;
- `topic_summaries` отдаёт все топики с счётчиками по видам одним запросом;
- `overview()` — read-only ориентировка по `claim_index`: один вызов
  отдаёт `{papers, claims, topics, groups}`, где `papers` — сущности
  `kind='paper'`, `claims` — строки `claim_index`, `topics` — строки
  `corpus_topics`, а `groups` — группировка claim'ов по
  `(domain, outcome_class, study_type)` с полем `claims` и порядком по
  трем ключам возрастания. SQL-NULL остаётся NULL и отдаётся как JSON
  `null`: пустая группа не выдумывается. Пустой корпус — нули и `[]`.
- поиск: FTS5 с токенизатором `unicode61` и рангом `bm25`; запрос AND с
  fallback на OR; при отсутствии индекса — substring-сканирование.
- `find_claims` и `find_papers` — отдельный лексический вход, а не общий
  `search` по payload: claim индексируется по `text` + `quote`, статья — по
  `title` + `abstract`. Обе таблицы FTS5 самостоятельные (хранят свои колонки,
  а не внешний контент), ключ — `rowid` сущности; триггеры на
  `corpus_entities` держат их в актуальном состоянии, поэтому прочитать claim
  можно сразу после записи, без переиндексации. Токенизатор
  `porter unicode61 remove_diacritics 2`: вопрос «probiotic» находит
  «Probiotics», число и регистр не важны. Запрос — те же слова, что у
  `search`: AND, при пустом результате OR; пустой запрос и запрос без слов
  возвращают `[]`, а не весь корпус. Ранг — `bm25`; `find_papers` весит
  заголовок вчетверо против аннотации, `find_claims` — текст и цитату поровну
  (пересказ и дословная фраза одинаково правомерны). `paper_id` в
  `find_claims` — фильтр по статье, а не по топику: шаг выбора читает одну
  статью. Возвращаются `CorpusEntity`, а не score: число — метаданные
  ранжирования, а релевантность остаётся ребром доказательства. Запрос
  расширяется именами сущностей корпуса и греческими/латинскими парами
  (`lise.lexicon`) — только во ярусе OR; длинная форма из запроса находит
  claim, который говорит только аббревиатурой.
- `search_page` — единый ранжированный вход для UI и eval: `kind` — `claim`
  или `paper` (единственное число), `limit` — целое 1..200 (иначе
  `ValidationError`), `cursor` непрозрачен (≤512 символов) и хранит ярус,
  score, id, вид и дайджест точного запроса. Ярус 0 — AND слов запроса,
  ярус 1 — OR слов плюс синонимы; первую страницу берёт первый ярус со
  строкой, продолжение остаётся в своём ярусе. Порядок — `bm25 ASC, id ASC`
  (детерминированный tie-break), keyset-фильтр по `(score, id)` без OFFSET;
  `next_cursor` только когда есть лишняя строка. Битый FTS — пустая
  страница; неверный/повреждённый курсор или несовпадение запроса, вида либо
  эпохи записи — `ValidationError`, а не первая страница. Поле `d` — контрольная
  сумма для обнаружения повреждения, а не аутентификатор. Курсор привязан к
  `corpus_write_epoch`: запись в корпус между страницами отвергает старый
  курсор, вместо того чтобы молча обрезать результат. `find_claims`/`find_papers`
  сохраняют свой вывод.

## lise.service

```python
REL_CLAIM_PAPER = "claim_of"
REL_CLAIM_ENTITY = "mentions"
CLOSING_STATUSES = frozenset({"supported", "refuted"})

class EntityConflictError(ValidationError):
    candidates: tuple[str, ...]
    def __init__(self, message: str, candidates: tuple[str, ...]) -> None: ...

@dataclass(frozen=True)
class EntityResolution:
    entity_id: str | None
    method: str | None
    candidates: tuple[str, ...]

def attach_paper(store, paper: Paper, *, session_id: str,
                 topic_id: str | None = None, audit: str = "",
                 artifact_store: ArtifactStore | None = None,
                 artifact_text: str | None = None,
                 artifact_map: Mapping[str, Any] | None = None,
                 lineage: Lineage | None = None,
                 run_id: str | None = None) -> str: ...
def ground_entity(store, entity_id: str, curie: str, *, session_id: str,
                  run_id: str | None = None,
                  source: str = "ontology") -> dict[str, Any]: ...
def paper_text(store, paper: CorpusEntity, *,
                artifact_store: ArtifactStore | None) -> str | None: ...
def evidence_tier(paper: CorpusEntity) -> str     # "full_text" | "metadata_only"
def attach_claim(store, claim: Claim, *, session_id: str,
                 topic_id: str | None = None, audit: str = "",
                 artifact_store: ArtifactStore | None = None,
                 lineage: Lineage | None = None,
                 run_id: str | None = None,
                 require_artifact: bool = True) -> str: ...
def attach_method(store, method: Method, *, session_id: str,
                  topic_id: str | None = None, audit: str = "",
                  lineage: Lineage | None = None,
                  run_id: str | None = None) -> str: ...
def create_hypothesis(store, text: str, *, session_id: str,
                      topic_id: str | None = None, note: str | None = None,
                      lineage: Lineage | None = None, run_id: str | None = None,
                      dedupe_key: str | None = None) -> str: ...
def add_evidence(store, hypothesis_id: str, claim_id: str, *,
                 relation: str = "supports", confidence: float = 1.0,
                 reviewer: str = "agent", justification: str,
                 session_id: str,
                 audit: str = "", run_id: str | None = None) -> dict[str, Any]: ...
def expire_edges_of(store, paper_id: str, *, day: str, session_id: str,
                    run_id: str | None = None, audit: str = "") -> int: ...
def resolve_entity(store, *, entity_type: str, label: str,
                   curie: str | None = None,
                   aliases: Sequence[str] = ()) -> EntityResolution: ...
def attach_entity(store, entity: EntityNode, *, session_id: str,
                  topic_id: str | None = None, audit: str = "",
                  lineage: Lineage | None = None,
                  run_id: str | None = None) -> tuple[str, str]: ...
def link_mention(store, claim_id: str, entity_id: str, *,
                 resolve_method: str, justification: str | None = None,
                 confidence: float = 1.0, reviewer: str = "agent",
                 session_id: str, audit: str = "",
                 run_id: str | None = None) -> dict[str, Any]: ...
def update_hypothesis(store, hypothesis_id: str, *, status: str,
                      note: str | None = None, blocked_reason: str | None = None,
                      session_id: str, actor: str = "agent",
                      run_id: str | None = None) -> dict[str, Any]: ...
def hypothesis_history(store, hypothesis_id: str) -> list[dict[str, Any]]: ...
def evidence_of(store, hypothesis_id: str) -> list[dict[str, Any]]: ...
def citecheck(store, hypothesis_id: str, *,
              artifact_store: ArtifactStore | None = None,
              require_artifact: bool = True,
              require_edge_provenance: bool = False) -> CiteCheck: ...
CITATION_OUTCOMES: tuple[str, ...]  # verified, unknown_paper, retracted_paper,
                                    # token_mismatch, offset_mismatch,
                                    # no_artifact_declared, artifact_unchecked,
                                    # artifact_missing, artifact_digest_mismatch
def citation_outcome(claim: CorpusEntity, paper: CorpusEntity | None, *,
                     label: str = "claim",
                     artifact_store: ArtifactStore | None = None,
                     require_artifact: bool = True,
                     text_cache: MutableMapping[str, tuple[str, str] | None] | None = None,
                     ) -> tuple[str, tuple[str, ...]]: ...
def list_entities(store, *, session_id: str | None = None,
                  topic_id: str | None = None, kind: str | None = None,
                  limit: int = 50, offset: int = 0,
                  before_id: str | None = None,
                  published_before: str | None = None) -> list[dict[str, Any]]: ...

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
- локальная статья (только `local_id`, без внешнего идентификатора) не меняет
  текст: digest выводится из `artifact_text`, если вызывающий его не назвал;
  повторный `attach_paper` с другим текстом **или** с другим объявленным
  `artifact_sha256` — отказ до записи артефакта, а не тихая подмена; новая
  локальная статья без текста в переданном хранилище — тоже отказ (её текст и
  есть доказательство существования). У внешней статьи по-прежнему побеждает
  первый артефакт;
- `attach_paper(..., artifact_map=...)` требует `artifact_text` и хранилище:
  карта сериализуется канонически (sort_keys, компактный JSON), кладётся
  отдельным артефактом и её digest пишется в `artifact_map_sha256`; карта без
  текста — отказ, потому что описывать нечего;
- статья, объявившая `artifact_sha256`, требует `artifact_store` при
  прикреплении claim: без него цитату проверить нельзя, и это отказ, а не
  предупреждение; несовпадение среза — тоже отказ;
- `paper_text(store, paper, *, artifact_store)` — публичная функция (прежнее
  внутреннее имя `_artifact_text`): нормализованный текст артефакта статьи или
  `None`, если статья артефакта не объявила. Статья с digest без стора,
  отсутствующий артефакт и несовпадение digest — отказ. Этот же текст видят
  `_verify_claim`, `citecheck` и построитель промпта в `lise.extractor`;
- `citation_outcome` — один вердикт на одну цитату: (код исхода, все причины).
  Код — первый отказ в порядке `unknown_paper`, `retracted_paper`,
  `token_mismatch`, `offset_mismatch`, `no_artifact_declared`,
  `artifact_unchecked`, `artifact_missing`, `artifact_digest_mismatch`; причины
  копятся в том же порядке. Им пользуются и `citecheck` (`label="evidence"`), и
  `lise.eval.citation_fidelity`, поэтому проверка гипотезы и проверка eval не
  расходятся; `text_cache` читает и хеширует артефакт один раз на прогон;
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
- `evidence_tier(paper)` делит статьи надвое: `full_text` — объявлен
  `artifact_sha256`, значит цитату можно проверить; `metadata_only` — текста
  нет, и такая статья годится для поиска, дедупликации и отзыва, но не как
  источник evidence. Ярус выводится из payload, а не хранится второй раз;
- `require_artifact=True` — режим по умолчанию у `attach_claim`,
  `apply_extract_batch`, `citecheck`, `citation_outcome` и
  `citation_fidelity`: claim на `metadata_only` статье и без хранилища — отказ,
  потому что арифметическая проверка спана одна доказательством не является.
  `require_artifact=False` — читательский режим унаследованного корпуса: он
  разрешает прочитать старые записи, но не разрешает писать новые;
- `list_entities` отдаёт страницу новейших сущностей (порядок убывания
  вставки) и не выгружает область целиком; `before_id` продолжает выдачу с
  последнего id предыдущей страницы, поэтому клиент листает корпус без OFFSET;
- `evidence_of` отдаёт по строке на текущую версию ребра, включая `version` и
  `run_id`; порядок — по времени записи текущей версии, при совпадении
  стабилизируется по id, поэтому переоценка ребра переносит его в конец выдачи;
- `add_evidence` к закрытой гипотезе — отказ: вердикт не переписывается молча;
- `citecheck` пересчитывает `citation_token` из статьи, смещений и цитаты:
  подменённый в обход записи токен — проблема, а не совпадение;
- `update_payload` держит идентичность в согласии с payload: пересчитывает
  `dedupe_key`, удаляет исчезнувшие идентификаторы и отказывает, если новый
  идентификатор уже принадлежит другой статье;
- `resolve_entity` ничего не пишет и даёт один детерминированный ответ. Тип
  нормализуется регистром, имена — `normalize_entity_name`, CURIE —
  `normalize_curie`; неизвестный `entity_type` — `ValidationError`. Семь
  случаев:

  | CURIE | имена | `EntityResolution` |
  |---|---|---|
  | известен | имена не указывают на другие узлы (совпадений может не быть) | `(узел, "curie", ())` |
  | известен | хотя бы одно имя указывает на другой узел | `(None, None, sorted(все владельцы))` — конфликт |
  | новый | имя уже принадлежит узлу | `(None, None, sorted(владельцы))` — конфликт: новый CURIE не захватывает узел, известный только по имени |
  | новый | совпадений по именам нет | `(None, None, ())` — новый узел |
  | отсутствует | ровно один владелец | `(узел, "label", ())`, если нормализованный label совпадает с сохранённым, иначе `(узел, "alias", ())` |
  | отсутствует | совпадений нет | `(None, None, ())` — новый узел |
  | отсутствует | владельцев несколько | `(None, None, sorted(владельцы))` — конфликт |

  Конфликт — `EntityConflictError` с `candidates`; решение принимает человек,
  а не эвристика;
- `attach_entity` переиспользует найденный узел и возвращает `(entity_id,
  method)` (`curie`, `label` или `alias`). При совпадении только по алиасу,
  но с новым label, он поднимает `EntityConflictError((node_id,))`: чужой
  алиас не может молча переименовать узел. Гейт снимается человеком через
  `update_payload`, который переиндексирует имена и сбрасывает устаревший
  `dedupe_key`. Дозаполнение узла не перезаписывает уже заполненные `source`,
  `license` и `lineage`;
- `link_mention` принимает `resolve_method` только из `RESOLVE_METHODS`,
  цель обязана быть entity, источник — claim. `justification` по умолчанию —
  дословная `quote` claim, `source` выводится из `paper_id` claim и не
  принимается от вызывающего: упоминание не может сослаться на чужую статью.
  Повтор того же ребра — no-op, изменение обоснования или способа резолва
  добавляет версию. Связь пишется с relation `mentions`;
- `add_evidence(..., justification=...)` обязателен и не может быть пустым;
  `source` ребра выводится из статьи, на которую ссылается claim. `evidence_of`
  отдаёт по строке на текущую версию ребра, включая `justification`, `source`,
  `resolve_method`, `version` и `run_id`;
- `link_mention`, `attach_claim` и `add_evidence` датируют своё ребро днём
  публикации статьи (`published_day(paper.payload)` → `valid_from`); статья без
  пригодной даты даёт `NULL`, а не сегодняшний день;
- `expire_edges_of(store, paper_id, *, day, session_id, run_id=None, audit="")`
  закрывает все актуальные рёбра, которые статья утвердила: её `claim_of`,
  исходящие рёбра её claim'ов и evidence-рёбра (`hypothesis → claim`), у которых
  `source` — эта статья; ребро, сославшееся на claim из другой статьи, остаётся
  открытым. Каждое закрытие — новая версия с `valid_to=day`,
  прежний провенанс, confidence, reviewer и resolve_method сохраняются; уже
  закрытые рёбра пропускаются, повтор вызова идемпотентен. Рёбра без
  `justification`/`source` не замалчиваются: они перечисляются в detail аудита.
  Возвращает число закрытых рёбер; `day` проверяется как ISO-дата;
- `citecheck(..., require_edge_provenance=True)` дополнительно помечает рёбра
  без `justification` или `source`; несовпадение `source` ребра и статьи claim
  — проблема и в мягком режиме. По умолчанию проверка остаётся читаемой на
  мигрированных корпусах, где старые рёбра несут NULL-провенанс.

## lise.resolve

```python
def contradiction_matrix(store, hypothesis_id: str) -> dict[str, Any]: ...
def corpus_conflicts(store, *, topic_id: str | None = None,
                     limit: int | None = None) -> dict[str, Any]: ...
def split_condition(value: str) -> tuple[str, str | None]: ...
def classify_outcome(text: str) -> str | None: ...
```

`classify_outcome` достраивает закрытый класс исхода для claim'а, написанного до
словаря: возвращает класс, только если формулировка называет **ровно один**
класс; два класса или ни одного — `None`, и claim остаётся на сущностном пути.
Голое `tumor` ключевым словом не считается, иначе `tumor incidence` стал бы
`tumor_burden`; объявленный `outcome_class` (включая `other`) не
переспрашивается.

`corpus_conflicts` — тот же вердикт, но без гипотезы: claim'ы группируются по
плечу, системе, исходу и типу исследования, пары внутри одной статьи
пропускаются, а возвращаются только `contradiction` и
`conditional_divergence`. Claim'ы без обязательного фасета считаются в
`skipped`, а не сравниваются. Ключ группы для `system` включает и сущности, и
отличительные слова: иначе «patients with epilepsy» и «patients with glioma»
слились бы через общую сущность. `lise deltas --db … [--topic …]
[--format json|table]` печатает этот отчёт.

`contradiction_matrix` — читаемая модель противоречий гипотезы: по её evidence-рёбрам
и фасетам claim'ов она для каждой пары называет причину разногласия. Возвращаемый dict:

```python
{
    "hypothesis_id": str,
    "claims": [  # сортируются по claim_id
        {"claim_id": str, "paper_id": str | None, "relation": str, "confidence": float,
         "valid_from": str | None, "valid_to": str | None,
         "facets": dict[str, str], "missing_facets": list[str],
         "mentions": list[str]},  # id сущностей, на которые ссылается claim
    ],
    "pairs": [  # сортируются по (a, b), по одной записи на неупорядоченную пару
        {"a": str, "b": str, "verdict": str, "basis": str,
         "differs": list[str], "axes": list[str], "reason": str},
    ],
    "summary": {"contradiction": int, "conditional_divergence": int,
                "scope_difference": int, "supersession": int,
                "insufficient_scope": int, "agree": int},  # все шесть ключей всегда
}
```

Вердикты применяются по порядку, побеждает первое правило. `relation` остаётся
в паре как провенанс, но вердикт от него не зависит: спорят фасеты, а не ярлыки
рёбер; не противоположные доказательства при совпавших условиях дают `agree`.

1. `supersession` — ровно одно ребро закрыто (`valid_to` не NULL), у обоих
   известен `valid_from`, и у закрытого он раньше, чем у открытого: старое
   утверждение замещено, а не опровергнуто;
2. `scope_difference` — сравнимый фасет есть в обоих claim'ах и различается:
   `intervention`, `outcome`, `study_type`; `differs` — эти ключи. Система
   различием не считается: другая модель или популяция — классическое
   объяснение расхождения, и она уходит в ось `population` (см. ниже).
   `outcome` сравнивается **по классу**, когда оба claim'а его называют:
   объявленный `outcome_class` или класс, достроенный `classify_outcome` по
   свободному тексту. Один класс в разных словах («tumor volume» и «tumour
   growth») — это тот же исход; разные классы — `scope_difference` с
   `differs: ["outcome"]` и причиной `outcome class differs: …`. Объявленный
   `other` и текст, из которого классификатор не выводит ровно один класс,
   остаются на свободном сравнении: `other` — не класс, который два claim'а
   могут разделить. Поле `basis` пары называет, чем сравнивался `outcome`:
   `outcome_class` (оба называют класс) или `outcome` (свободное написание).
   Значение, называющее сравнение («KD versus Western diet», «compared with»),
   делится на **плечо и компаратор** (`split_condition`). Плечо сравнивается
   множествами сущностей. Компаратор: два названных должны совпасть, два разных
   названных — разные эксперименты (`scope_difference`), а названный против
   отсутствующего — **не различие**: компаратор мог остаться в Methods, и
   объявлять из-за этого другой эксперимент значит терять пары.
   Значение фасета разрешается в **множество сущностей**: имена корпуса ищутся
   в строке целыми словами, неоднозначное имя решается только `mentions` claim'а.
   Непустые множества равны, только если совпадают целиком; «KD» и «ketogenic
   diet» одной сущности равны, «KD» и «KD plus rapamycin» — нет. Если множество
   пусто, работает прежний путь: канонический узел, иначе нормализованное
   написание (NFKC, свернутые пробелы, casefold) — матрица не угадывает
   сущность по строке.
   Для классов с полярностью `axis` (`lipids`, `clinical_outcome`,
   `cell_growth` и др.) один класс слишком груб: пока `_same_entities` не
   подтвердил тот же `outcome`, сырой `direction` не сравнивается — разный
   исход даёт `differs: ["outcome"]`; совпавший исход через сущность спор не
   прячет;
3. `insufficient_scope` — в любом claim'е нет `system`, `intervention`, `outcome`,
   `direction` или `study_type` (тот же `REQUIRED_FACETS`, который требует шов
   извлечения); `sample_size` сообщается в `missing_facets`, но никогда не служит
   причиной отказа судить;
4. `contradiction` — те же условия, противоположные доказательства без
   объясняющей оси; `reason` называет оба значения `direction`, а при
   одинаковом `direction` — оба значения эффекта;
5. `conditional_divergence` — те же условия, противоположные доказательства,
   но с осью, которая это объясняет. Поле `axes` есть у каждой пары (пустой
   список, если осей нет) и отсортировано; оси: `timepoint` — фасет есть у
   обоих и нормализованные значения различаются; `analysis_scope` — фасет
   есть у обоих, ни один не `unspecified`, значения различаются;
   `population` — системы не совпали по отличительным словам (совпадение
   множеств сущностей обязательно); другая модель или когорта объясняет
   расхождение и не делает пары несравнимыми. `co_intervention` — остатки
   плеч после вычитания имён сущностей различаются: `EPA + DHA` и `EPA and DHA`
   дают пустой остаток с обеих сторон, `KD + rapamycin` и `KD + bevacizumab` —
   разные остатки. Если второго препарата нет в словаре, множества плеч
   совпадают, и пара получает эту ось, а не `scope_difference`: покрытие
   словаря влияет на объяснение, а не на равенство.
   Противоположность считается по `effect_of(facets)` с разрешённым классом
   исхода: `better`/`worse`/`none` против `better`/`worse`/`none`; если хотя
   бы один эффект неизвестен (`axis`-класс), используется сырой `direction`:
   противоположны `increase`/`decrease` и `no_effect` против любого из них.
   `mixed` и `unclear` против ясного направления дают `insufficient_scope`, а не
   `agree`. Без осей те же доказательства — `contradiction`, а не
   противоположные — `agree`; при одинаковом эффекте и разных системах
   вердикт `agree`, но `reason` называет разные популяции.

Функция только читает корпус: не пишет сущности, рёбра, версии и аудит, не меняет
схему. Вердикт — read model, сохранять его — отдельное решение. Пустая матрица не
выдаётся: неизвестный id и id не-hypothesis дают `ValidationError`.

## lise.hypotheses

Структурные кандидаты — детерминированные линзы на проверенный корпус, без
модели и сети. Новизна не качество: каждый кандидат несёт проверяемое сравнение,
порядок стоимости эксперимента, правдоподобие по поддержке и все компоненты
оценки, чтобы ранг можно было пересчитать вручную.

```python
CANDIDATE_KINDS = ("contradiction", "empty_cell", "negative_result")
CANDIDATE_ALGORITHM = "lise.hypotheses/1"

def generate_candidates(store, *, domain="biomed", topic_id=None,
                        claim_limit=None, min_support=2, top_k_per_cell=3,
                        max_candidates=100) -> dict: ...
def dedupe_key(candidate: Mapping[str, Any]) -> str: ...
def ensure_candidate(store, candidate, *, session_id: str,
                     topic_id: str | None = None, run_id: str | None = None) -> dict: ...
def materialize_candidates(store, candidates, *, session_id: str,
                           topic_id: str | None = None,
                           run_id: str | None = None) -> list[dict]: ...
```

- конверт: `{candidates, counts, scan}`; `counts` — сколько кандидатов каждого
  вида сгенерировано и сколько выпущено, `scan` — область и параметры;
- противоречия — группы пар `resolve.corpus_conflicts` (одна гипотеза на
  кластер, не на пару), пустые клетки — решётка `arm × outcome × study_type`
  по `claim_index` с отсечкой `min_support` и `top_k_per_cell`, отрицательные
  результаты — группы `facets.direction == "no_effect"`;
- ранг: `0.45·testability + 0.25·cost + 0.30·plausibility`, где cost =
  `1 - (ordinal - 1) / 5` по фиксированной таблице дизайнов, а plausibility —
  доля от максимума поддержки внутри вида; порядок `(-score, kind, dedupe_key)`
  детерминирован, `max_candidates` берёт лучших после сортировки;
- `dedupe_key` = `"hypothesis:" + sha256(canonical_json({algorithm, kind,
  subject without axes}))[:32]`: только алгоритм, вид и стабильная часть Subject
  без поддержки, оценок, порядка и осей расхождения. Оси остаются в payload для
  показа, но рост осей не клонирует гипотезу; повторная генерация после роста
  поддержки даёт тот же ключ;
  `identity_key` по-прежнему не даёт гипотезам естественной идентичности —
  этот ключ существует только для материализации кандидатов;
- `ensure_candidate` возвращает `{hypothesis_id, dedupe_key, created}` и не
  создаёт вторую версию; `materialize_candidates` сохраняет порядок входа;
- ограничения наследуются честно: скан конфликтов — скрининг с ограниченным
  полнотой (нужна ручная проверка, не эталон), имена нормализованы текстом, а
  не резолвом сущностей, публикационное смещение названного эффекта не
  отменяет.

## lise.extract

```python
EXTRACT_VERSION = 1
MIN_MENTION_NAME_CHARS = 3

@dataclass(frozen=True)
class MentionScope:
    session_id: str | None = None
    topic_id: str | None = None
    paper_id: str | None = None

@dataclass(frozen=True)
class MentionReport:
    session_id: str | None
    run_id: str | None
    claims_scanned: int
    mentions_written: int
    mentions_existing: int
    skipped: tuple[dict[str, str], ...]
    ambiguous: tuple[dict[str, Any], ...]
    mentions: tuple[dict[str, Any], ...]
    def as_dict(self) -> dict[str, Any]: ...

@dataclass(frozen=True)
class MentionRequest:
    claim_index: int
    entity_index: int
    resolve_method: str = "alias"
    confidence: float = 1.0

@dataclass(frozen=True)
class RejectedClaim:
    index: int      # индекс claim'а в ответе модели, до отбраковки
    reason: str     # почему claim отвергнут

@dataclass(frozen=True)
class ExtractBatch:
    session_id: str
    claims: tuple[Mapping[str, Any], ...]
    entities: tuple[Mapping[str, Any], ...]
    mentions: tuple[MentionRequest, ...]
    topic_id: str | None = None
    run_id: str | None = None
    lineage: Lineage | None = None
    rejected: tuple[RejectedClaim, ...] = ()  # заполняет только salvage-прогон
    normalized_facets: int = 0                # flat-ключи, перенесённые в facets
    def as_dict(self) -> dict[str, Any]: ...  # батч версии 1, читается parse_extract_batch

@dataclass(frozen=True)
class BatchReport:
    session_id: str
    run_id: str | None
    claims: tuple[str, ...]
    entities: tuple[str, ...]
    mentions: tuple[dict[str, Any], ...]
    mentions_written: int
    mentions_existing: int
    def as_dict(self) -> dict[str, Any]: ...

def extract_mentions(store, scope: MentionScope, *,
                     run_id: str | None = None) -> MentionReport: ...
def parse_extract_batch(data: object) -> ExtractBatch: ...
def load_extract_batch(path: Path) -> ExtractBatch: ...
def apply_extract_batch(store, batch: ExtractBatch, *,
                        artifact_store: ArtifactStore | None = None,
                        require_artifact: bool = True) -> BatchReport: ...
```

Правила экстрактора:

- `apply_extract_batch` пишет evidence, а не метаданные: claim батча
  проверяется по артефакту статьи (`require_artifact=True`), поэтому батч на
  `metadata_only` статье — отказ, и весь батч откатывается целиком;
- `MentionScope` принимает не более одного из `session_id`, `topic_id`,
  `paper_id`; пустая строка — отказ. Без области Python API сканирует весь
  корпус, CLI требует ровно один флаг области.
- Имена берутся из `corpus_entity_names` и уже нормализованы
  (`normalize_entity_name`: NFKC, схлопнутые пробелы, casefold). Для матчинга
  индексируются имена длиной не меньше `MIN_MENTION_NAME_CHARS = 3`.
- Совпадение ограничено словом: соседний символ не должен быть буквой, цифрой
  или `_`; в одной позиции побеждает самое длинное допустимое имя; совпадения
  не перекрываются и идут слева направо. Регистр и пробелы цитаты нормализуются
  тем же `normalize_entity_name`, смещения в ребро не пишутся: `justification`
  ребра — вся цитата claim.
- Имя, принадлежащее двум типам сущностей, — человеческий гейт: ребро не
  пишется, имя и `candidates` попадают в `MentionReport.ambiguous`.
- Производитель монотонен: если у пары claim/entity уже есть ребро `mentions`,
  оно не переписывается и не версионируется, а считается в
  `mentions_existing`. Поэтому повторный запуск с другим `run_id` не создаёт
  версию. Явное изменение ребра остаётся за `link_mention`.
- Claim отозванной или неизвестной статьи не получает упоминаний: он попадает
  в `skipped` с причиной `retracted paper` / `unknown paper`, а не обрывает
  весь прогон.
- `extract_mentions` пишет все новые рёбра и одну итоговую запись аудита
  `extract_mentions` в одной транзакции.

Батч-контракт (версия 1) — один JSON-объект:

```json
{
  "version": 1,
  "session_id": "s1",
  "topic_id": null,
  "run_id": "run-1",
  "lineage": {"agent": "extractor", "model": "hy4-flash", "prompt_version": "v1"},
  "claims": [{"text": "...", "paper_id": "paper-1", "locator": "p.3",
              "quote": "...", "quote_offsets": [0, 3], "facets": {}}],
  "entities": [{"type": "gene", "label": "TP53", "source": "extractor"}],
  "mentions": [{"claim": 0, "entity": 0, "resolve_method": "alias", "confidence": 1.0}]
}
```

- `version` — ровно 1; `session_id` — непустая строка; `topic_id`, `run_id`,
  `lineage` необязательны; `claims`, `entities`, `mentions` — списки (пустые
  допустимы); неизвестный ключ — отказ.
- Claim и entity валидируются через `canonical_payload`; mention ссылается на
  них целыми индексами с нуля, `resolve_method` — из `RESOLVE_METHODS`,
  `confidence` — число 0..1. Выход индекса за границу и повтор пары
  `(claim, entity)` — отказ.
- Верхнеуровневый `lineage` — значение по умолчанию; поля lineage из payload
  побеждают поле в поле, `run_id` дописывается в lineage, рёбра и аудит.
- Весь батч применяется одной транзакцией: claim, entity, рёбра и аудит либо
  фиксируются вместе, либо не фиксируются вовсе.
- `artifact_store` необязателен, но если статья объявила артефакт, батч без
  него отказывает так же, как `attach_claim`: цитату нельзя проверить, значит
  нельзя и записать. С хранилищем срез цитаты сверяется с текстом до коммита;
  CLI-флаг — `lise extract --artifacts DIR`.
- Батч тоже монотонен: существующее ребро `mentions` не версионируется, а
  считается в `mentions_existing`. Повтор с тем же содержимым и другим
  `run_id` не создаёт дубликатов claim/entity и новых версий рёбер.

## lise.extractor

Трёхфазный шов между проверенным текстом статьи и валидированным батчем.
Ни одного сетевого вызова в этом модуле нет: транспорт поставляет вызывающий.

```python
PROMPT_VERSION: str                # 12 hex, sha256 фиксированного материала промпта
SCHEMA_SHA256: str                 # 12 hex, sha256 закрытых словарей фасетов
MAX_PROMPT_CHARS = 40_000
PROMPT_CLAIM_BUDGET = 20
EXTRACTION_SYSTEM_PROMPT: str
EXTRACTION_USER_TEMPLATE: str       # {title}/{year}, входит в PROMPT_VERSION
RESPONSE_FORMAT: Mapping[str, str]  # {"type": "json_object"}

@dataclass(frozen=True)
class ExtractionPrompt:
    paper_id: str
    artifact_sha256: str
    prompt_version: str
    schema_sha256: str
    text: str                  # точный отрывок, который увидела модель
    messages: tuple[Mapping[str, str], ...]
    response_format: Mapping[str, Any]
    truncated: bool = False
    segments: tuple[tuple[int, int, int], ...] = ()  # (excerpt_start, source_start, length)
    omitted: tuple[str, ...] = ()                    # локаторы выброшенных блоков
    abbreviations: tuple[tuple[str, str], ...] = ()
    domain: str = "biomed"          # пакет, из которого собран промпт
    include_contexts: bool = False  # спросил ли промпт массив рукавов
    def source_offsets(self, start: int, end: int) -> tuple[int, int]: ...

@dataclass(frozen=True)
class RawExtraction:
    raw_json: str
    model: str = ""
    system_fingerprint: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached: bool = False
    response_sha256: str = ""

class ExtractorClient(Protocol):
    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...

def build_extraction_prompt(store, paper_id: str, *,
                            artifact_store: ArtifactStore | None,
                            max_chars: int = MAX_PROMPT_CHARS,
                            domain: str = "biomed",
                            include_contexts: bool = False) -> ExtractionPrompt: ...
def resolve_quote_offsets(text: str, quote: str) -> tuple[int, int]: ...
def compile_extract_batch(prompt: ExtractionPrompt, raw: RawExtraction, *,
                          session_id: str, topic_id: str | None = None,
                          run_id: str | None = None,
                          lineage: Lineage | None = None,
                          salvage: bool = True,
                          context_ids: Mapping[str, str] | None = None) -> ExtractBatch: ...
normalize_flat_facets(item: object) -> tuple[object, bool]
```

Правила шва:

- до `_compile_claim` плоские ключи ответа переносятся в `facets` **только**
  при отсутствии вложенного `facets`; перенесённый батч считает
  `ExtractBatch.normalized_facets`. Значения и цитата не меняются. При
  наличии `facets` дубли с равными значениями игнорируются, а расхождение —
  `RejectedClaim("facet value conflict")`; не-FACET ключи по-прежнему отказ.
  `_CLAIM_KEYS`/`_RESPONSE_KEYS`, `canonical_payload` и промпт не меняются;
- три фазы: `build_extraction_prompt` — чистая детерминированная сборка,
  `ExtractorClient.complete` — протокол транспорта (реализация — `lise.llm`),
  `compile_extract_batch` — детерминированное
  разрешение цитат и валидация через `canonical_payload`. Результат —
  `ExtractBatch`, который применяет существующий `apply_extract_batch`: нового
  пути записи и миграции схемы нет, `SCHEMA_VERSION` остаётся 5;
- модель никогда не возвращает смещения: она отдаёт дословную цитату, а lise
  вычисляет `quote_offsets` сам по тому тексту, который она видела. Поля
  `RawExtraction` (model, fingerprint, токены, cached, digest ответа) — только
  сопровождение ответа, в домен они не попадают;
- `PROMPT_VERSION` и `SCHEMA_SHA256` — по 12 шестнадцатеричных символов.
  Первый — sha256 от системного промпта, преамбулы пользовательского сообщения
  и `response_format` (преамбула версионирована вместе с остальным материалом);
  второй — sha256 от отсортированных закрытых словарей `FACET_KEYS`,
  `EFFECT_DIRECTIONS`, `STUDY_TYPES`. Заголовок и текст статьи — данные вызова,
  а не шаблон, и в хеш не входят. `ExtractionPrompt` несёт оба хеша, поэтому
  ответ привязан к точной версии промпта и словарей;
- `build_extraction_prompt` отказывает неизвестную запись, запись не-paper,
  отозванную статью и статью без артефакта. Текст берётся из
  `service.paper_text`, значит digest уже проверен, а текст нормализован;
- `MAX_PROMPT_CHARS = 40_000`: если карта смещений
  (`artifact_map_sha256`) доступна, длинный текст режется по блокам в порядке
  приоритета: заголовок и abstract; затем подписи и проза секции, чьё имя
  говорит, что она несёт ответ; затем остальная проза; затем ячейки таблиц.
  Секцию узнают по слагу локатора (`sec:results`), а если издатель нумерует
  секции (`sec:4`) — по блоку заголовка этой секции: номер в локаторе не
  называет ничего, и без этого отбор молча выбрасывал прозу, оставляя таблицы.
  Ячейка таблицы — не предложение, поэтому она уступает прозе: широкая таблица
  иначе съедает бюджет до того, как начинается аргумент статьи. В промпт
  попадают только блоки, целиком влезающие в бюджет. `segments` переводит смещения отрывка в смещения
  артефакта, поэтому цитата из середины статьи остаётся проверяемой, а цитата
  через разрыв между блоками отвергается. `omitted` перечисляет локаторы
  выброшенных блоков: потеря секции видна, а не молчит. Без карты — прежний
  префиксный срез с откатом до новой строки при ≥80% бюджета.
  `truncated=True` означает, что модель видела не весь текст;
- **бюджет claim'ов — инструкция модели, а не срез в компиляторе.**
  Системный промпт просит не больше `PROMPT_CLAIM_BUDGET` (20) claim'ов на
  статью и определяет, что такое один claim: **одна различная эмпирическая
  находка** — количественное измерение, частота, механизм или качественная
  находка, включая `no_effect`, — а не сводка нескольких. Панель измерений
  одного предложения — один claim; тот же факт, повторённый в аннотации,
  результатах и обсуждении, — тоже один claim («никогда как два claim'а»), а
  авторское суммирующее предложение одного анализа («taken together, these
  findings confirm…») claim'ом быть не перестаёт. Запрещено добивать список до
  бюджета; фон, механика методов и статистическая процедура в claim'ы не идут.
  Значение фасета промпт просит брать словами текста, `study_type` и `system` —
  повторять на каждом claim'е, к которому они относятся, а у закрытого
  `STUDY_TYPES` промпт называет смысл каждого значения: без него обзорную
  статью экстрактор называл `review` там, где разметка видела `ex_vivo`.
  Пять фасетов `REQUIRED_FACETS` промпт объявляет обязательными, `sample_size` —
  необязательным, и просит не выдумывать значение: находку, которую нельзя
  положить во все пять, модель оставляет вовне, потому что матрица её не сравнит.
  Он же требует называть **систему, а не её класс**: значение, которое подошло бы
  другому claim'у статьи, слишком общее. Это не вкус, а измерение: с общим
  `system` = «tumor-implanted mouse models» та же статья и гипотеза дали **8
  противоречий** (ложных — модели разные), с названной моделью — **0** и 117
  `scope_difference`. Присутствие фасета без различающей силы хуже его
  отсутствия: матрица верит равенству значений.
  Почему 20, а не 8 (измерено живьём 29.11.2026, восемь реальных статей): в
  статье 12–18 настоящих находок, и потолок 8 при чтении **без вопроса** —
  лотерея «угадай 8 из 14»: тот же промпт давал 27/35 и 23/35 в двух прогонах.
  Бюджет 20 с разрешёнными качественными находками даёт 31/35 и 29/35 (разброс
  2 вместо 4) при 0 дублей спанов; «лишние» ~100 claim'ов — это находки вне
  35-меточной выборки (53 в Results, 0 в Methods), а не мусор. Сжатие пула до 8
  без вопроса измерено отдельно и стоит −5 matched (26/35), поэтому отбор
  принадлежит вопросу, а не инжесту. Прежний потолок 8 жив (historical
  `atomic`/8-claim runs) и остаётся в бенчмарке для сравнения. `token_f1` свободных фасетов от
  дословной формулировки не вырос (0.46 при цели 0.55): разметка фасета —
  нормализованная формулировка разметчика, и копия текста от неё уходит.
  `compile_extract_batch` сохраняет каждый claim, прошедший дословную сверку, но
  claim без пяти сравнимых фасетов доказательством не становится: он отвергается
  на шве (`salvage=True` пишет его в `ExtractBatch.rejected`), потому что корпус
  не может его сравнить, а приписанный фасет — это шум. Цена названа числом: на
  корпусе 29.11.2026 полный набор был у 70 из 163 claim'ов, но ни одна пара в трёх
  матрицах не упиралась в `insufficient_scope` — отказ не отнимает ни одного уже
  возможного сравнения и не даёт появиться новому claim'у без контекста.
  Ограничение на стороне потребителя (сколько claim'ов показать, сколько взять в
  гипотезу) — отдельное решение вызывающего;
- `resolve_quote_offsets` обрезает цитату по краям и ищет её первое точное
  вхождение в текст (повтор цитаты всегда даёт одинаковые смещения), а пустую
  или отсутствующую цитату отвергает, называя её префикс;
- `compile_extract_batch` принимает строго один JSON-объект, у которого
  допустим только ключ `claims`; у claim — только `text`, `quote`, `locator`,
  `facets`. Не-JSON, не-объект, неизвестный ключ (включая `entities`),
  не-список, пропущенное обязательное поле, цитата не из текста, невалидный
  фасет или отсутствие обязательного фасета — отказ. Каждый отказ называет индекс `claim[i]`, чтобы плохой ответ
  можно было починить или аудировать. Смещения считаются здесь и нигде больше.
  Дефолт — частичная фиксация (`salvage=True`): валидные claim'ы сохраняются,
  а каждый отказ попадает в `ExtractBatch.rejected` (`index`, `reason`).
  Причина: на первом реальном прогоне строгий дефолт стёр три статьи из восьми
  из-за одной перефразированной цитаты, хотя остальные claim'ы были дословны.
  Строгий режим (`salvage=False`, CLI `--no-salvage`) отвергает батч целиком,
  и теперь его надо попросить явно: режим, теряющий статью, — не дефолт.
  Частичная фиксация не ослабляет проверку: в корпус идут только claim'ы,
  прошедшие дословную сверку, а отказ виден в отчёте (`rejected`) и в
  `extract-claims --json`.
  Сущности от модели не принимаются: свободное тело сущности могло бы протащить
  `lineage` мимо манифеста рана, поэтому LLM-проход по сущностям — отдельное
  решение;
- `mentions` в собранном батче всегда пусты: рёбра `mentions` принадлежат
  детерминированному производителю из `lise.extract`, модель их не задаёт;
- **граница слоя.** URL, ключи, HTTP-заголовки и форматы конкретного провайдера
  остаются внутри транспортного шва и никогда не достигают `lise.models`,
  `lise.store`, `lise.service` и `lise.resolve`. Домен видит только
  `ExtractionPrompt` (текст, версии и сообщения), `RawExtraction` (строку JSON
  и учётные поля) и проверенный `ExtractBatch`.

## lise.llm

Единственный сетевой путь Lise: POST к OpenAI-совместимому chat-endpoint.
Модуль не знает о корпусе: на входе `ExtractionPrompt` или `ChatRequest`, на
выходе `RawExtraction` или `ChatResponse`. GET-слой `lise.ingest.http` со своим
allow-list здесь не используется — у LLM-вызова отдельный POST-путь.

```python
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MAX_ATTEMPTS = 3

@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

@dataclass(frozen=True)
class ChatRequest:
    messages: tuple[Mapping[str, Any], ...]
    tools: tuple[Mapping[str, Any], ...] = ()
    tool_choice: str = ""
    max_tokens: int | None = None
    response_format: Mapping[str, Any] | None = None

@dataclass(frozen=True)
class ChatResponse:
    content: str
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str
    model: str
    system_fingerprint: str
    prompt_tokens: int
    completion_tokens: int
    cached: bool
    response_sha256: str
    request_digest: str

def chat_digest(config: LlmConfig, request: ChatRequest) -> str: ...

@dataclass(frozen=True)
class LlmConfig:
    model: str
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""          # исключён из repr
    timeout: float = 60.0
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    temperature: float = 0.0
    seed: int | None = None
    reasoning_effort: str = ""     # бюджет рассуждения провайдера; "" = дефолт

class HttpTransport(Protocol):
    def post(self, url: str, *, headers: Mapping[str, str], body: bytes,
             timeout: float) -> tuple[int, Mapping[str, str], bytes]: ...

class UrllibTransport: ...     # реализация по умолчанию, stdlib

@dataclass(frozen=True)
class LlmCacheRow:
    raw_json: str
    model: str
    system_fingerprint: str
    prompt_tokens: int
    completion_tokens: int
    response_sha256: str

def call_digest(config: LlmConfig, prompt: ExtractionPrompt) -> str: ...

class LlmCache:  # потокобезопасен: lock вокруг get/put/close
    def __init__(self, path: Path) -> None: ...
    def get(self, key: str) -> LlmCacheRow | None: ...
    def put(self, key: str, row: LlmCacheRow) -> None: ...
    def close(self) -> None: ...

class OpenAiCompatibleClient:
    def __init__(self, config: LlmConfig, *, transport: HttpTransport | None = None,
                 cache: LlmCache | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 offline: bool = False) -> None: ...
    @property
    def config(self) -> LlmConfig: ...
    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...
    def complete_chat(self, request: ChatRequest) -> ChatResponse: ...
```

- `LlmConfig` отвергает пустую модель, base_url вне http/https, `max_attempts`
  вне 1..10, `temperature` вне 0..2, неположительный timeout и
  `reasoning_effort` не в форме короткого строчного слова (`off`/`low`/
  `high`/`max`): опечатка иначе молча оставила бы дефолт провайдера.
- `reasoning_effort` — бюджет рассуждения провайдера, а не вкус: на
  36k-символьном промпте hy4-flash при дефолте потратил все 65 536 токенов
  completion на reasoning и вернул **ноль символов** контента
  (`finish_reason=length`); с `low` тот же промпт даёт ответ. Поле уходит в
  тело запроса только когда задано.
- `complete` шлёт POST на `<base_url>/chat/completions` с JSON
  `{model, messages, temperature, seed?, response_format}` и заголовком
  `Authorization: Bearer <key>`, если ключ задан; из ответа берутся
  `choices[0].message.content`, `usage.prompt_tokens/completion_tokens`,
  `model` и `system_fingerprint`. Транспорт подставляется в конструктор,
  поэтому ответы можно проиграть в тесте без сети.
- Редиректы не принимаются: urllib-хендлер не возвращает redirect request,
  поэтому 30x никогда не посылает `Authorization` на другой хост и считается
  ошибкой.
- Ретраи — на 429, 5xx (500/502/503/504) и сетевые таймауты (`OSError`,
  включая read timeout), пока `attempt < max_attempts`; `Retry-After`
  соблюдается, иначе используется ограниченный экспоненциальный backoff.
  Остальные 4xx — отказ сразу с `TransportError` (url, attempts, reason).
- Ключ кэша — sha256 канонического JSON (сортированные ключи, без пробелов) из
  `base_url`, `model`, `prompt_version`, `schema_sha256`, sha256 от
  `prompt.text`, `seed`, `temperature` и `reasoning_effort`: ответ,
  снятый при другом бюджете рассуждения, — чужой ответ, а не попадание. Кэш —
  SQLite WAL-таблица
  `llm_cache(key, raw_json, model, system_fingerprint, prompt_tokens,
  completion_tokens, response_sha256, created_at)`; попадание не делает запрос
  и помечает результат `cached=True`.
- `offline=True` отдаёт попадание и отказывает промах `TransportError` с
  сообщением «answer is not cached» до всякого сетевого вызова.
- Ключ API никогда не попадает в `repr(LlmConfig)`, сообщения об ошибках,
  логи или строки кэша: ошибка называет статус, число попыток и короткую
  выдержку тела с вырезанным ключом; не-JSON отвечает своим sha256, а не телом.
- Token counts пишутся в `RawExtraction` и в манифест рана. Тарифов нет:
  стоимость нигде не считается, поля `cost_usd` не существует.
- `complete_chat` идёт тем же POST-путём, что `complete`: те же заголовки,
  ретраи на 429/5xx (500/502/503/504) и сетевые `OSError`, `Retry-After`,
  offline-отказ и вырезание ключа из ошибок. В тело добавляются `tools`,
  `tool_choice`, `max_tokens` и `response_format` только когда они заданы;
  `seed` и `reasoning_effort` уходят по тем же правилам, что и в `complete`.
- Ответ chat берётся из `choices[0].message`: `content` (`null` → `""`),
  `tool_calls[]` в виде `ToolCall(id, function.name, function.arguments)`,
  где `arguments` — строка, и `finish_reason`. Пустой content без tool_calls —
  валидный ответ (`finish_reason=length`), а не ошибка; отсутствующие или
  битые `choices` — `TransportError`.
- Ключ кэша chat — `chat_digest` по `base_url`, `model`, `temperature`, `seed`,
  `reasoning_effort`, `messages`, `tools`, `tool_choice`, `max_tokens` и
  `response_format`: другой набор инструментов — чужой ответ, даже при
  совпадающих сообщениях. В `llm_cache.raw_json` лежит канонический JSON
  assistant-сообщения `{role, content, tool_calls, finish_reason}`, а
  `response_sha256 = sha256(raw_json)`. Попадание кэша восстанавливает
  `tool_calls` и помечает `cached=True`; `request_digest` равен `chat_digest`
  и у свежего, и у кэшированного ответа.
- `ChatRequest` отвергает пустые `messages`, не-mapping сообщения и
  инструменты, а также `max_tokens <= 0`; `ToolCall`, `ChatRequest` и
  `ChatResponse` — frozen. Ключ API не попадает в тело запроса, сообщения
  об ошибках и repr конфигурации.

## lise.score

Чистый модуль измерения извлечения фасетов по golden set (эталонному набору).
Сеть, корпус и БД не используются: на входе — JSON-файл золотого набора и
список телес claim'ов из уже собранного `ExtractBatch`; на выходе —
детерминированный JSON-совместимый отчёт.

```python
GOLDEN_VERSION = 1
QUOTE_MATCH_MODES: tuple[str, ...] = ("exact", "contains", "overlap")

@dataclass(frozen=True)
class GoldenClaim:
    quote: str
    facets: Mapping[str, str]

@dataclass(frozen=True)
class GoldenCase:
    name: str
    paper: str
    claims: tuple[GoldenClaim, ...]

def load_golden(path: Path) -> tuple[GoldenCase, ...]: ...
def golden_matches(case: GoldenCase, produced: Sequence[Mapping[str, Any]],
                   *, match_quotes: str = "exact") -> tuple[bool, ...]: ...
def score_case(case: GoldenCase, produced: Sequence[Mapping[str, Any]],
               *, include_unmatched: bool = False, include_extra: bool = True,
               match_quotes: str = "exact") -> dict[str, Any]: ...
def score_report(cases: Sequence[GoldenCase],
                 produced: Mapping[str, Sequence[Mapping[str, Any]]],
                 *, include_unmatched: bool = False, include_extra: bool = True,
                 match_quotes: str = "exact") -> dict[str, Any]: ...
```

Формат golden — JSON-объект `{"version": 1, "cases": [...]}`; версия ровно 1,
`cases` непустой, у каждого кейса непустое `name`, строка `paper` и непустой
список `claims`. У каждого claim непустая `quote` и `facets` из закрытых ключей
`FACET_KEYS`, проверенные правилами `lise.models._facets`: неизвестный ключ,
неизвестное значение `direction`/`study_type`/`outcome_class` или слишком
длинное значение — отказ `ValidationError`. Пустой список кейсов тоже отказ: отчёт по нулю — не
измерение.

Реальный набор (`bench/golden/real/`) держит тексты в артефактах, а не в git:
поле `paper` пустое, а провенанс кейса (`artifact_sha256`, `text_chars`,
`prompt_chars`, `prompt_truncated`) лежит в `papers.json`. Ворота набора —
`bench/golden/real/verify.py` с кодом 0: каждая цитата обязана читаться дословно
в артефакте корпуса и лежать внутри `ExtractionPrompt.text`, иначе отказ. Набор,
описывающий текст, которого больше нет, красный навсегда, поэтому изменение
`normalize_text`, JATS-парсера или бюджета промпта включает перештамповку
(`restamp.py --db … --write`) и канонизацию цитат тем же коммитом.
`restamp.py` не пишет ничего, пока хоть одна цитата не сошлась: набор можно
перештамповать, но нельзя тихо урезать.

Сопоставление идёт по цитате с обрезанными пробелами: ожидаемому claim'у берётся
первый ещё не использованный произведённый claim; каждый произведённый claim
расходуется не более одного раза. Режим `match_quotes="exact"` (по умолчанию,
поведение v0.11) требует совпадения символ в символ; `match_quotes="contains"`
принимает более длинный или более короткий спанон, содержащий цитату: модель
часто цитирует предложение целиком и всё равно цитирует размеченный факт.
`match_quotes="overlap"` идёт дальше: он принимает другой **спанон того же
доказательства** — общий дословный кусок не короче 40 символов и не менее 60 %
короткой цитаты. Живая статья повторяет результат в abstract, results и
discussion, и разметка называет одно предложение, а модель цитирует другое
(или берёт окно S2+S3 вместо S1+S2): это то же доказательство, и режим
отвечает на вопрос «нашла ли модель факт», оставляя строгие числа рядом.
Неизвестный режим — `ValidationError`.

`golden_matches` отвечает на другой вопрос — «какой ожидаемый claim нашла эта
модель»: по одному `bool` на ожидание, **без расхода** произведённых claim'ов,
поэтому один длинный спанон может покрыть два ожидания. Это инструмент покрытия
(union нескольких моделей), а не замена `score_case`; тот остаётся
один-к-одному.

Не найденный
claim попадает в `claims.missed` и не меняет счётчики фасетов: сравнивать не с
чем. Произведённый claim без пары попадает в `claims.extra`, и его фасеты никогда
не считаются правильными.

Счётчики claim'ов — `expected`, `matched`, `missed`, `extra`, `shared`.
`shared` — не исход отдельного claim'а: это произведённые claim'ы, чья цитата
совпадает с цитатой уже сопоставленного (одно предложение с тремя
биомаркерами, раздробленное на три строки, или один и тот же факт, извлечённый
дважды). Они остаются `extra` для батча, но не являются лишними находками,
поэтому число отчитывается рядом, а не вливается в `extra`; эффективные
лишние — `extra - shared`. Для каждого из шести
`FACET_KEYS` отчёт всегда держит все четыре счётчика: `correct`, `wrong`,
`missed`, `extra`. Измеряется только фасет, который заявлен хотя бы одной стороной:
оба отсутствуют — фасет не учитывается вовсе (счётчик «правильно» здесь вознаграждал
бы модель, которая ничего не пишет); только в golden — `missed`; только в
произведённом — `extra`; в обоих и различаются — `wrong` (одновременно ложное
срабатывание и пропуск, но не `missed`); в обоих и равны — `correct`.

`score_report` складывает счётчики кейсов и считает на каждом фасете
`precision = correct / (correct + wrong + extra)`,
`recall = correct / (correct + wrong + missed)`,
`f1 = 2 * precision * recall / (precision + recall)`.
Молчание и выдумка — разные отказы, поэтому рядом лежат ещё три метрики:
`answered_accuracy = correct / (correct + wrong)` (точность среди тех фасетов,
на которые модель ответила), `silence_rate = missed / (correct + wrong + missed)`
и `hallucination_rate = (wrong + extra) / (correct + wrong + extra)`. Смешанный
F1 вознаграждал бы угадывание; раздельные метрики делают видимым, чего у прогона
больше — пробелов или выдумки.
`wrong` смешивает два разных отказа: «сказал иначе» и «придумал другое».
Поэтому рядом стоит `token_f1` — F1 по пересечению casefold-токенов
(`[^0-9a-z]+` как разделитель, мультимножество, так что повтор слова считается
дважды) для свободных фасетов (`FREE_FACETS` = все `FACET_KEYS` кроме
`direction` и `study_type`: у закрытых словарей токенного сходства нет).
Он считается только на тех парах, где обе стороны ответили и значения
различаются, — то есть ровно там, где `exact` говорит `wrong`; рядом лежит
`token_pairs` (сколько таких пар). Высокий `token_f1` при большом `wrong`
означает перефразирование, низкий — выдумку. Порог `TOKEN_F1_THRESHOLD = 0.5`
есть в модуле как справочная точка, но приговор по нему не выносится.
Рядом лежит `token_all_f1` и `token_all_pairs`: то же пересечение по **всем**
отвеченным парам, где `correct` считается как 1.0. Метрика только по `wrong`
не видит, что модель согласилась с разметкой: на трёх живых прогонах 29.11
`token_f1` свободных фасетов 0.37–0.50, а `token_all_f1` — 0.47–0.56, то есть
цель 0.55 бралась по знаменателю, из которого согласие выброшено.
Если знаменатель нулевой, соответствующая метрика — `0.0`, а не ошибка; значения
округляются до четырёх знаков. Один и тот же вход даёт равный отчёт: порядок
ключей в `facets` отсортирован, порядок кейсов — как в файле.

Сравнение значений фасетов — точное: `direction`, `study_type` и `outcome_class`
проверяются по закрытым словарям, а свободные (`system`, `intervention`,
`outcome`, `sample_size`) сравниваются символ в символ. Значит `exact` измеряет
каноничность формулировки, а не только смысл: «24 rats» и «24 adult albino rats» —
разные значения. Семантическое сглаживание (opt-in token-F1) сознательно не
включено: пока нет двух реальных прогонов, которые надо ранжировать, любой порог
был бы подгонкой.

По умолчанию измеряются только claim'ы, которые произвели обе стороны: пропущенный
ожидаемый claim не двигает счётчики фасетов, и лишний произведённый тоже. Режим
`include_unmatched=True` (CLI: `score-facets --coverage`) включает их в счёт:
фасеты ожидаемого claim'а, который никто не произвёл, идут в `missed`, а фасеты
произведённого claim'а без пары — в `extra` (последнее отключается
`include_extra=False`, CLI: `--no-extra`). Без этого режима прогон, вернувший
один идеальный claim из двадцати, получает F1 = 1.0; арена и любые сравнения
прогонов обязаны считать с ним.

`--no-extra` нужен для **выборочного** golden set (реальная статья длиной 40k
символов, где размечено 4–5 claim'ов): пропущенные ожидаемые claim'ы по-прежнему
стоят recall'у, но лишние произведённые не считаются ошибкой, потому что их
просто не размечали. Для исчерпывающего набора (синтетика) остаётся дефолт
`include_extra=True`.

## lise.claimcheck

Семантическая проверка одного claim'а по его собственной цитате. Механический
гейт уже доказал, что цитата читается по смещениям; этот слой спрашивает, то ли
самое утверждает claim. Модель видит **только claim и цитату** — не статью и не
фасеты; в поштучном режиме — и не другие claim'ы, в батче — только пары
claim/quote той же статьи: фасеты могут приходить из другого предложения, а
сводное предложение авторов разрешено экстрактору, поэтому судить по ним значило
бы мерить расхождение с промптом, а не качество claim'а. Слой только читает:
вердикт — вопрос исследователю, не ребро, не статус и не переписанный claim.

```python
CLAIM_CHECK_PROMPT_VERSION: str
CLAIM_CHECK_SYSTEM_PROMPT: str
CLAIM_CHECK_USER_TEMPLATE: str        # {claim}, {quote}
CLAIM_CHECK_BATCH_PROMPT_VERSION: str
CLAIM_CHECK_BATCH_SYSTEM_PROMPT: str
CLAIM_CHECK_BATCH_USER_TEMPLATE: str  # {index}, {claim}, {quote}
VERDICTS: tuple[str, ...] = ("follows", "overstates", "unsupported", "summary")
@dataclass(frozen=True)
class ClaimCheck: verdict, reason
@dataclass(frozen=True)
class ClaimCheckCall: claim_id, claim, prompt
class ClaimCheckerClient(Protocol):
    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...
def build_claim_check_prompt(claim) -> ExtractionPrompt: ...
def build_claim_batch_prompt(claims) -> ExtractionPrompt: ...
def parse_claim_check(raw_json) -> ClaimCheck: ...
def parse_claim_batch(raw_json, count) -> list[ClaimCheck]: ...
def prepare_claim_check(store, claim_id) -> ClaimCheckCall: ...
def check_claim(store, claim_id, client) -> dict: ...
def check_paper(store, paper_id, client, *, limit=200) -> dict: ...
def check_paper_batch(store, paper_id, client, *, limit=200) -> dict: ...
```

Правила:

- **закрытый словарь**: `follows` — цитата утверждает результат в условиях
  claim'а, не усиливая; `overstates` — цитата слабее, уже или менее уверена
  (направление, величина, подгруппа); `unsupported` — цитата вообще не
  сообщает результат (фон, метод, другой исход); `summary` — claim это сводное
  заключение авторов, а цитата — одна из его частей, и это **не дефект**;
- **reason обязателен для всех вердиктов, кроме `follows`**; неизвестный ключ,
  неизвестный вердикт, пустая причина — `ValidationError`;
- **rejected** в отчёте — только `overstates + unsupported`; `summary` считается
  отдельно и не отклоняет claim;
- `check_paper` обходит claim'ы статьи через `claims_of`; пустая статья — отчёт
  с нулями, а не ошибка; неизвестная статья или не-claim — `ValidationError`;
- **батч — один вызов на статью:** пары нумеруются с 1, ответ обязан содержать
  ровно один вердикт на каждый индекс; пропуск, дубль, индекс вне диапазона,
  лишний ключ или причина, отсутствующая у не-`follows`, — `ValidationError`,
  а не частичный отчёт: молча пропущенный вердикт читался бы как чистый. Пустая
  статья — нули без вызова модели. Цена батча — потеря изоляции: одна битая пара
  валит всю статью, поэтому поштучный режим остаётся эталоном для сверки;
- **ничего не пишется**: ни рёбер, ни статусов, ни версий; отчёт несёт
  `citation_token` claim'а и версию промпта.

## lise.select

Выбор claim'ов одной статьи, отвечающих вопросу. Модель не пишет claim'ов: она
выбирает среди уже проверенных дословных утверждений и добавляет только ребро
`hypothesis → claim` с relation и обоснованием. Релевантность — это ребро
доказательства, а не score: claim, не отвечающий на вопрос, не связывается, а
противоречащий — связывается как `refutes`, а не прячется в ранжировании.

```python
PROMPT_VERSION: str                # 12 hex, sha256 фиксированного материала промпта
SELECTION_SYSTEM_PROMPT: str
SELECTION_USER_TEMPLATE: str       # {question}/{paper_id}, входит в PROMPT_VERSION
@dataclass(frozen=True)
class Selection: claim_id, relation, justification
class SelectionClient(Protocol):
    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...
def build_selection_prompt(paper_id, question, claims) -> ExtractionPrompt: ...
def parse_selection(raw_json, claims) -> tuple[Selection, ...]: ...
def select_for_paper(client, paper_id, question, claims) -> tuple[Selection, ...]: ...
def apply_selection(store, hypothesis_id, selections, *, session_id,
                    run_id=None) -> list[str]: ...
```

Правила:

- **на вход идут только claim'ы одной статьи** (10–20 штук), текст статьи не
  отправляется: выбор дешевле чтения и не может выдумать цитату;
- **индекс ответа разрешается обратно в id из показанного списка**: выдуманный
  индекс, дубль, чужой relation, пустое обоснование — отказ, а не предупреждение
  (`parse_selection` получает тот же список claim'ов, что видел модель);
- **relation — из `EVIDENCE_RELATIONS`** (`supports`/`refutes`/`neutral`);
  промпт требует искать и опровергающее, иначе получится машина подтверждения;
- **пустой список — валидный ответ**: «ни один claim статьи не отвечает на
  вопрос»; это не ошибка модели и не повод выдумывать связь;
- **`apply_selection` пишет только `add_evidence`** (relation, обоснование,
  `run_id`); новых claim'ов не создаёт и провенанс не меняет: цитата и оффсеты
  остаются теми, что прошли проверку при извлечении;
- **`claims_of(paper_id)`** в `lise.store` отдаёт claim'ы статьи в порядке
  вставки, чтобы шаг выбора не листал весь корпус.

## lise.falsify

Попытка опровергнуть гипотезу по корпусу. В отличие от `lise.select`, который
выбирает claim'ы одной статьи, этот слой собирает пул из всех доказательств
гипотезы плюс лексических кандидатов и просит модель назвать контрпример,
границу и одно наблюдение, которое решило бы вопрос. **Команда только читает
корпус**: фальсификация — вопрос исследователю, а не новое ребро.

```python
FALSIFICATION_PROMPT_VERSION: str
FALSIFIER_SYSTEM_PROMPT: str
FALSIFIER_USER_TEMPLATE: str       # {hypothesis}
RECORD_ACTION = "record_falsification"
@dataclass(frozen=True)
class Counterexample: claim_id, justification
@dataclass(frozen=True)
class Falsification: counterexamples, limitation, test
class FalsifierClient(Protocol):
    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...
def build_falsifier_prompt(hypothesis, claims) -> ExtractionPrompt: ...
def parse_falsification(raw_json, claims) -> Falsification: ...
@dataclass(frozen=True)
class FalsificationCall: hypothesis_id, hypothesis, claims, prompt
def prepare_falsification(store, hypothesis_id, *, candidates=20,
                          paper_ids: Sequence[str] | None = None) -> FalsificationCall: ...
def report_falsification(call, raw) -> dict: ...
def falsify(store, hypothesis_id, client, *, candidates=20,
            paper_ids: Sequence[str] | None = None) -> dict: ...
def record_falsification(store, artifacts, report, *, session_id=None,
                         run_id=None) -> dict: ...
def attempts(store, hypothesis_id, *, artifacts=None, limit=50) -> dict: ...
```

Правила:

- **пул**: текущие evidence-claim'ы гипотезы + до `candidates` claim'ов из
  `find_claims(hypothesis)`; порядок — по id claim'а, поэтому промпт
  воспроизводим; `relation` в промпт не печатается — модель судит по тексту и
  фасетам, а не по уже стоящей метке; `paper_ids` сужает пул до статей одного
  рана (без него вопрос в многотопиковой БД получает контрпример из чужой темы);
- **ответ строгий**: `counterexamples[].index` из показанного списка, без
  дублей, обоснование непустое; `test` обязателен, `limitation` — строка или
  null; неизвестный ключ, пустой тест, выдуманный индекс — `ValidationError`;
- **`counterexamples` может быть пустым**: «опровержения в корпусе нет» —
  валидный ответ, а не повод выдумать claim;
- **корпус не меняется**: ни claim'ов, ни рёбер, ни версий; отчёт несёт
  `citation_token` каждого контрпримера и `prompt_version`, чтобы ответ был
  привязан к версии промпта;
- **запись — отдельная опция**: `record_falsification` кладёт отчёт в
  `ArtifactStore` и добавляет одну строку аудита
  `falsification <hypothesis> <sha256> counterexamples=<n>` (действие
  `record_falsification`). Идентичность записи — content address: тот же ответ,
  записанный дважды, даёт `recorded=False` и одну строку; другой ответ —
  вторая попытка, а не правка первой. Явный `run_id` закрепляет запись за
  раном: второй ответ под тем же `run_id` для той же гипотезы — повтор
  (`recorded=False`), а не новая попытка; один `run_id` может покрывать разные
  гипотезы. Сверка и вставка идут в одной транзакции, поэтому два параллельных
  процесса не создают дубль. Отсутствие контрпримеров — валидная запись;
- **id — один токен, парсер якорный**: `hypothesis_id` с пробелом или
  управляющим символом отвергается при записи, как и id, которого нет в
  корпусе: строка, которую нельзя прочитать обратно, не должна попасть в
  журнал. `attempts` разбирает строку по якорному шаблону
  `falsification <id> <sha256> counterexamples=<n>` и на нечитаемой строке
  этого действия даёт `ValidationError`, а не молчаливый пропуск: журнал,
  который врёт о записанном, хуже пустого;
- **`attempts` только читает**: строки этого действия, для данной гипотезы,
  новые сверху; без `--artifacts` остаются digest, дата, run и число
  контрпримеров, с ним — сам отчёт или причина, по которой артефакт не
  читается. Неизвестная гипотеза — `ValidationError`, а не пустой список;
- `prepare_falsification` отделён от `falsify`, чтобы прогон без провайдера мог
  отдать промпт субагенту, а разбор — тому же `parse_falsification`, что и в
  CLI (`lise falsify --hypothesis ...`).

## lise.report

Отчёт по одной гипотезе: доказательства, противоречия, фальсификация и цитаты.
Только читает и **никогда не вызывает модель**: блок фальсификации передаёт
вызывающий (вывод `lise.falsify`), блок цитат — вердикт `lise.check`, поэтому
отчёт не может утверждать больше, чем его входы.

```python
def evidence_status(store, hypothesis_id, *, artifact_store=None,
                    require_artifact=True) -> dict: ...
def investigate(store, hypothesis_id, *, falsification=None,
                artifact_store=None, require_artifact=True) -> dict: ...
def render_markdown(report) -> str: ...
```

Правила:

- evidence, matrix и contradictions берутся из `contradiction_matrix`; отчёт не
  пересчитывает вердикты и не добавляет своих;
- scope_differences — count и до трёх примеров с наименьшим числом
  различающихся фасетов: сначала однозначная причина («intervention differs:
  …»), потом общее «facets differ»;
- falsification принимается только в форме вывода `lise.falsify`: непустой
  `test`, `limitation` — строка или null, `counterexamples[]` с `claim_id` и
  обоснованием; иначе `ValidationError`;
- citations — `citecheck` (с артефактами по умолчанию: цитата обязана читаться
  в тексте); `ok=False` печатается в отчёте, а CLI возвращает 1;
- **evidence_status — исторический статус рядом с живым вердиктом**:
  `recorded` (что записано в гипотезе), `live` (`verified` / `failed` /
  `unchecked`), `edges`, `problems`, `artifacts_checked`. Статус здесь не
  переписывается: `supported` остаётся `supported`, даже если цитата больше не
  читается, — расхождение видно, а не затирается. Без `artifact_store` живой
  вердикт `unchecked`, а не `verified`: цитату, не прочитанную по тексту,
  нельзя называть проверенной;
- Markdown — формат рендера; строка `Status:` несёт `live` рядом с записанным
  статусом; `--json` отдаёт тот же dict машине.

## lise.novelty

Проверка новизны claim'а по более ранним claim'ам того же кластера условий.
Кластер — это плечо intervention и то, что claim измеряет: закрытый
`outcome_class`, если он объявлен, иначе исход, имя которого встречается в
свободном `outcome` как фраза и однозначно принадлежит одной сущности корпуса.
Плечо обязано резолвиться всегда; исход — только на свободном пути. Prior art
ищется на трёх уровнях специфичности (точная комбинация и конечная точка →
плечо и точка → широкий класс), потому что класс исхода и плечо грубее claim'а.
Модуль только читает: вердикт новизны — вопрос исследователю, а не ребро.

```python
NOVELTY_PROMPT_VERSION: str
NOVELTY_SYSTEM_PROMPT: str
def cluster_key(store, claim_id) -> tuple[str, ...] | None: ...
NOVELTY_SWAPPED_PROMPT: str
NOVELTY_USER_TEMPLATE: str
STATUSES = ("known", "contested", "novel")
COMBINED_STATUSES = ("known", "contested", "novel", "unstable")
PRIOR_LEVELS = ("exact", "arm_endpoint", "broad")
@dataclass(frozen=True)
class PriorClaim: claim_id, citation_token, text, quote, published_at,
                  level="broad"
@dataclass(frozen=True)
class NoveltyVerdict: status, prior, justification
@dataclass(frozen=True)
class NoveltyCall: claim_id, claim, variant, priors, prompt
class NoveltyClient(Protocol):
    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...
def prior_claims(store, claim_id, *, as_of=None, limit=20) -> tuple[PriorClaim, ...]: ...
def ranked_prior_claims(store, claim_id, *, as_of=None, limit=20) -> tuple[PriorClaim, ...]: ...
def build_novelty_prompt(claim, priors, *, swapped=False) -> ExtractionPrompt: ...
def parse_novelty(raw_json, priors) -> NoveltyVerdict: ...
def prepare_novelty(store, claim_id, *, as_of=None, limit=20,
                    variants=3) -> tuple[NoveltyCall, ...]: ...
def report_novelty(calls, raws) -> dict: ...
def judge_novelty(store, claim_id, client, *, as_of=None, limit=20,
                  variants=3) -> dict: ...
def combine_novelty(verdicts) -> dict: ...
```

Правила:

- **prior art** — claim'ы того же кластера из **других** статей, у которых
  `published_at` строго раньше cutoff; cutoff — `as_of` или день статьи
  claim'а;
- **три уровня prior art**: `exact` — та же комбинация плеча (co-intervention)
  и конечная точка; `arm_endpoint` — то же плечо и точка без комбинации;
  `broad` — исходный ключ плечо+класс. `ranked_prior_claims` отдаёт каждого
  prior'а один раз на сильнейшем уровне и сортирует exact → arm_endpoint →
  broad (внутри уровня — по дате, затем по id); `prepare_novelty` использует
  именно его. `prior_claims` остаётся широким уровнем для обратной
  совместимости и census. Уровень — сила prior art, а не вердикт: модели он
  пока не печатается, но отчёт несёт `level` каждого prior'а;
- **кластер** — плечо intervention (до «versus») и исход; `cluster_key` отдаёт
  его двумя помеченными строками: `intervention:<node>` и либо
  `outcome_class:<class>`, либо `outcome:<node>`. Плечо обязано однозначно
  называть одну сущность по вхождению имени, иначе `ValidationError` «names no
  condition cluster», а не догадка;
- **класс исхода сильнее свободного текста**, потому что текст не держится:
  «tumor growth», «tumor weight» и «tumour bioluminescence» — один класс
  `tumor_burden`, и без него каждый вариант формулировки держит собственный
  кластер из одного claim'а. Класс — объявленная эквивалентность, поэтому claim
  с `other` (модель говорит, что список не назвал величину) остаётся на свободном
  пути: `outcome:<node>`. Claim **без** класса (написанный до словаря) сначала
  проходит `classify_outcome`: если формулировка называет ровно один класс, claim
  входит в этот класс и находит prior art других статей; если два класса или ни
  одного — остаётся на сущностном пути. Объявленный класс не переписывается;
  класс и свободный путь — разные пространства имён ключа;
- **три варианта** одного вопроса: прямой порядок, обратный и другая
  формулировка; `variants` их урезает. `stability` — доля вариантов, согласных
  с большинством; вердикт, зависящий от порядка, виден, а не усредняется;
- **пустой prior art** — детерминированный `novel` без вызова модели: нечего
  спрашивать;
- **разбор строгий**: неизвестный статус, индекс вне показанного списка, дубль,
  пустое обоснование, `novel` с индексами — `ValidationError`;
- **ничего не пишется**: отчёт несёт `citation_token` каждого prior'а и версию
  промпта;
- **кросс-модельный итог** (`combine_novelty`) — это не истина, а согласие:
  нужно **не меньше двух** моделей, статус каждой — из `STATUSES`; `known`
  ставится только если **две модели назвали один и тот же prior**
  (`corroborated_prior`), иначе одиночный `known` — `unstable`; единодушие
  сохраняет статус, любой раскол — `unstable`, а не `contested` (раскол
  «novel/contested» говорит, что модели видели разные prior'ы, а не что prior'ы
  спорят); `agreement` — доля моделей с самым частым одиночным статусом и
  описывает модели, а не claim. `unstable` живёт только в отчёте и никогда не
  становится статусом корпуса.

## lise.lexicon

Словарь сокращений, который корпус читает сам: имя сущности, встретившееся в
запросе, раскрывается в остальные имена той же сущности, а греческие буквы
запроса получают латинское написание. Это удобство поиска, а не факт: словарь
меняет то, какие claim'ы найдутся, и ничего не пишет в корпус.

```python
def fold(text: str) -> str: ...
def phrase(name: str) -> str: ...
def synonyms(names: Iterable[tuple[str, str, str]]) -> dict[str, frozenset[str]]: ...
def query_extras(query: str, known: Mapping[str, frozenset[str]]) -> list[str]: ...
```

- `fold` — NFKC, casefold, греческие буквы в латинские имена (`β` → `beta`,
  `µ`/`μ` → `mu`), пунктуация в пробелы; так «β-Hydroxybutyrate» и
  «beta hydroxybutyrate» сравнимы;
- `phrase` — имя как фраза FTS5 (`HDL-cholesterol` → `"hdl cholesterol"`),
  нарезанная тем же способом, что индекс;
- `synonyms` — по списку `(type, name, node_id)` строит карту
  свёрнутое-имя → остальные имена **того же узла**; имя, которое делят два узла,
  из карты выбрасывается: раскрытие угадало бы, какую сущность имел в виду
  запрос, а неверный синоним хуже его отсутствия;
- `query_extras` — ищет имена в запросе как целые фразы (сначала длинные) и
  добавляет фразы-синонимы; плюс латинские/греческие пары для токенов
  (`beta` → `"β"`). Повторы убираются, порядок детерминирован.

`find_claims` и `find_papers` добавляют `query_extras` **только во второй
ярус** (OR): строгий AND остаётся ровно теми словами, которые спросили.
Расширение читает индекс имён на каждый запрос — при десятках тысяч имён это
отдельное решение с замером, а не бесплатная операция.

## lise.grounding

Онтологическая привязка: локальное имя говорит, **что текст упоминает**, а
онтология — **чем сущность является**. Артефакт привязки — кэш внешней
курируемой онтологии (EBI OLS4: ChEBI, Mondo, NCIt, SNOMED, EFO), а не
рукописный словарь: у каждого термина есть онтология, CURIE, метка, ссылка и
лицензия.

```python
@dataclass(frozen=True)
class OntologyTerm: name, curie, label, ontology, url
def load_terms(path: str | Path) -> dict[str, OntologyTerm]: ...
def propose(names: Sequence[str],
            terms: Mapping[str, OntologyTerm]) -> tuple[OntologyTerm | None, str]: ...
```

Правила:

- **артефакт читается, а не угадывается**: имя сворачивается тем же
  `lise.lexicon.fold`, что и поиск; имя, которому две онтологии дают разные
  CURIE, из карты выбрасывается — выбирать одну молча нельзя;
- **`propose` отвечает `matched` только при одном термине** на все имена узла;
  `unmatched` (онтология не знает) и `ambiguous` (имена указывают на разные
  термины) — это отказы, а не повод выбрать первый;
- **CURIE — второй ключ идентичности, а не замена локальному**: узел сохраняет
  метку и alias'ы; `identity_key` становится
  `entity:{type}:{curie}`, поэтому новая строка с тем же CURIE сливается в
  этот узел даже под другим написанием;
- **привязка выполняется один раз**: узел с CURIE не переименовывается
  (`ValidationError`), CURIE, уже принадлежащий другому узлу, — отказ
  `EntityConflictError` с кандидатом (слияние решает человек);
- сборка артефакта — офлайн (`bench/ontology/build.py`), с фиксированным
  приоритетом онтологий; лицензии: MeSH — с атрибуцией, Mondo/ChEBI — CC BY,
  UMLS не используется (лицензия запрещает распространение).

## lise.eval

Детерминированный офлайновый слой качества: читает строки, уже лежащие в корпусе,
или батчи на диске; не пишет, не зовёт модель и не ходит в сеть. Каждая доля несёт
числитель и знаменатель, при нулевом знаменателе `rate == 0.0`.

```python
ANSWER_STATES: tuple[str, ...] = ("clean", "unchecked", "exposed")

def citation_fidelity(store, claims: Sequence[CorpusEntity], *,
                      artifact_store: ArtifactStore | None = None,
                      require_artifact: bool = True) -> dict[str, Any]: ...
def retraction_free_rate(store, hypotheses: Sequence[CorpusEntity]) -> dict[str, Any]: ...
def temporal_holdout(store, claims: Sequence[CorpusEntity], *,
                     cutoff: str) -> dict[str, Any]: ...
def arena(cases: Sequence[GoldenCase],
          runs: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]],
          *, meta: Mapping[str, Mapping[str, Any]] | None = None,
          include_extra: bool = True, match_quotes: str = "exact") -> dict[str, Any]: ...
def token_usage(store, run_ids: Sequence[str]) -> dict[str, Any]: ...
```

`citation_fidelity` прогоняет каждый claim через тот же вердикт, что `lise check`
(`lise.service.citation_outcome`), включая строгость по умолчанию
(`require_artifact=True`), поэтому проверка корпуса и проверка eval не
расходятся. Отчёт: `claims`, `papers` (уникальные `paper_id`), `verified`
(`numerator`/`denominator`/`rate`), `outcomes` (все коды `CITATION_OUTCOMES`,
включая нулевые) и `problems` с `claim_id`, кодом и текстом. Неизвестная статья —
исход `unknown_paper`, а не исключение; непереданный `artifact_store` —
`artifact_unchecked`, то есть «не проверено», а не «проверено».

`retraction_free_rate`: «ответ» — гипотеза и её рёбра доказательства. Цитируемая
статья `clean` только если `is_retracted` ложно **и** `retraction_checked_at`
непусто; иначе `unchecked` (правило 14: отсутствие проверки — не «чисто»). Любая
отозванная статья делает ответ `exposed`, и это старше `unchecked`. Отчёт:
`answers`, `clean`, `unchecked`, `exposed`, `no_evidence` (гипотеза без рёбер —
не ответ), `share_without_retracted` = (`clean + unchecked`) / `answers`,
`verified_clean_rate` = `clean / answers`, списки `exposed_answers` и
`unchecked_answers`. Локальная статья без сетевого идентификатора всегда
`unchecked`: её отзыв никто не проверял.

`temporal_holdout`: день статьи — `published_day(payload)`; `day < cutoff` —
`pre_cutoff`, `day >= cutoff` — `post_cutoff` (день cutoff уже утечка), нет
дня — `undated`, и такая статья никогда не считается pre. `leakage` — доля
claim'ов, цитирующих post-cutoff статьи (одна поздняя статья, процитированная
дважды, течёт дважды). `cutoff` не в формате `YYYY-MM-DD` — `ValidationError`.

`token_usage` суммирует `prompt_tokens`/`completion_tokens` из манифестов
`corpus_runs` для переданных ранов; повтор id считается один раз (один ран —
один вызов). Отчёт: `runs`, `found`, `missing` (id без манифеста), `cached`,
`without_usage` (манифест без токенов), `prompt_tokens`, `completion_tokens`,
`total_tokens`, `detail` по ранам с `paper_id` и `model`. **Цена не
вычисляется**: провайдер отдаёт usage, а не тариф, и придуманный unit cost
нельзя проверить по корпусу; единица измерения — токен.

Калибровка (ECE/Brier) намеренно не измеряется: `Claim` фиксирует
детерминированную привязку цитаты к артефакту и не несёт вероятностной
уверенности, а `confidence` рёбер `evidence` не может калиброваться против
статуса гипотезы, так как сам участвует в его формировании: независимого
ground truth нет, и такой замер был бы тавтологией. Добавлять поле уверенности
в `Claim` ради метрики — смена контракта, а не измерение.

Фасеты сравниваются так же точно, как в `lise.score`; отчёт наследует это
ограничение.

`arena` сравнивает прогоны на golden set: `runs[name][case_name]` — произведённые
claim'ы. Каждый прогон считается в coverage-режиме
(`score_report(..., include_unmatched=True)`), поэтому один идеальный claim из
двадцати не даёт F1 = 1.0. `runs` держит micro-F1 по фасетам, F1 каждого фасета,
счётчики claim'ов и `missing_cases`; `pairs` — по каждой паре: F1 по фасетам, по
кейсам и micro с `winner` и `delta`; ничья при `abs(diff) <= 1e-4`. Обмен A и B
зеркалит отчёт (победы меняются местами, `delta` меняет знак), A против A — все
ничьи. Неизвестное имя кейса — `ValidationError`; отсутствующий кейс считается
пустой продукцией и попадает в `missing_cases`.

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

## lise.profiles

```python
DEFAULT_PROFILE = "laptop"
PROFILE_NAMES = ("laptop", "desktop", "server")
@dataclass(frozen=True)
class Profile:
    name: str
    fetch_workers: int
    max_supplement_bytes: int
    artifact_compresslevel: int
PROFILES: dict[str, Profile]
def resolve_profile(name: str | None = None) -> Profile: ...
```

Профиль — это бюджет машины, а не флаг отдельной команды: на ноутбуке с
несколькими гигабайтами свободного места и на сервере с зеркалом корпуса
различается не только число потоков, и копировать серверную командную строку на
ноутбук не должно быть опасно.

| профиль | параллельных запросов | максимальный supplementary | gzip |
|---|---|---|---|
| `laptop` (по умолчанию) | 4 | 50 МБ | 6 |
| `desktop` | 8 | 200 МБ | 6 |
| `server` | 16 | 1 ГБ | 6 |

Профиль выбирается `--profile` или `LISE_PROFILE`; явный флаг важнее
окружения. Неизвестное имя — `ValueError`, а не тихий откат к ноутбуку:
молчаливое ограничение на сервере делает долгий прогон непонятно медленным, а
молчаливые серверные лимиты на ноутбуке забивают диск.

Параллелизм — только сетевой: подготовка версии (метаданные, тело, разбор JATS)
идёт в пуле, а запись в корпус остаётся в одном потоке и в порядке входа. Так
опубликованный порядок отчёта не зависит от числа потоков, а SQLite не получает
второго писателя. Замер на 10 статьях PMC OA: 1 поток — 13.3–15.3 с (1.3–1.5 с
на статью), 4 потока — 4.3–4.6 с (0.43–0.46 с), те же 10 статей и те же статусы.

## lise.pool

Локальный каталог научных работ поверх SQLite: `works`, `journals`, `fulltext`,
`topics`, `work_topics`, `meta`. Версия схемы — `POOL_SCHEMA_VERSION = 3`;
каталог другой версии отвергается `PoolError` («rebuild the catalogue»), потому
что это сборочный артефакт, а не корпус. Миграций в каталоге нет намеренно:
колонки, отброшенные при разборе снапшота, из готового файла не восстановить, и
«миграция», оставляющая их пустыми, дала бы вид рабочего каталога без данных.

```python
POOL_SCHEMA_VERSION = 3
def init_pool(path: Path) -> None: ...
def normalise_issn(text: str) -> str: ...
def quartiles(rows, *, buckets: int = 4) -> dict[str, str]: ...
class Pool:
    def query(*, domain=None, field=None, work_topic=None, topic=None,
              quartile=None, year_from=None, year_to=None, has_full_text=None,
              license_open=None, limit=100, offset=0) -> list[dict]: ...
    def resolve_topics(text: str, *, limit: int = 5) -> list[str]: ...
    def topics_count() -> int: ...
    def get(identifier: str) -> dict | None: ...
    def pmc_versions(pmcids: Sequence[str]) -> dict[str, str]: ...
    def stats() -> dict[str, int]: ...
```

Квартиль журнала не публикуется Scimago, а вычисляется: внутри пары
(field, year) работы ранжируются по SJR и делятся на Q1–Q4. Лучший квартиль
работы денормализуется в `works.best_quartile_rank` (1–4, 5 — неизвестно) при
сборке (`refresh_quartiles`): запрос без этой колонки сортировал весь набор
совпадений и стоил 170 мс на 500 тыс. работ, с ней — 0.5 мс.

**Темы.** `topics` — справочник OpenAlex (4516 строк, ~4 МБ, CC0) с иерархией
domain/field/subfield, `topics_fts` — FTS5-`unicode61` по названию, описанию и
ключевым словам (триггеры держат индекс в актуальном состоянии), `work_topics`
— все темы работы со score (в среднем 2.7), `works.topic_id` — главная.
Справочник нужен потому, что до него на работу приходилась одна колонка
`works.topic` (только `topics[0]`): фраза «coral reef bleaching» находила 0
работ при 86 в справочнике, а `LIKE '%gene regulation%'` стоил 334 мс на 200
тыс. работ, чтобы вернуть 13 строк.

`resolve_topics` переводит свободный текст в канонические id за 0.33–0.41 мс
(AND по токенам, затем префиксный OR); id вида `T14423` принимается как есть.
Отбор работ идёт по этим id: при числе кандидатов не больше
`_TOPIC_CANDIDATE_LIMIT = 3000` — выборка кандидатов и сортировка (0.9 мс на
1000 работ), выше — скан по `works_rank` с проверкой связи (0.7 мс на 40 тыс.
работ). Порог измерен на 200 тыс. работ / 600 тыс. связей: 2000 работ 3.1 мс
против 5.3 мс, 5012 — 6.0 против 3.9. Один план не годится для обоих случаев:
оптимальный для редкой темы даёт 245 мс на частой.
Без справочника (старый каталог или строка не нашлась) запрос откатывается на
прежний `LIKE` по одной колонке.

`fulltext.pmc_version` хранит версию объекта в бакете (`PMC123.2`): мост
запрашивает тело именно той версии, а не гадает `.1`. `Pool.pmc_versions(pmcids)`
отдаёт версию для каждого известного PMCID одним батч-запросом (чанки по 500
параметров — потолок SQLite иначе ломает план на 10 тыс. строк); PMCID
нормализуется, строка без версии в результат не попадает, поэтому «нет версии»
и «версия пустая» не различить и не нужно — обе означают API-путь.

`lise.pool_build` наполняет каталог потоково: `import_topics` (справочник
тем из JSON), `import_scimago` (SJR-таблица пользователя),
`import_openalex`/`import_openalex_lines` (JSONL снапшота, файл или stdin —
снапшот не обязан лежать на диске; `openalex_row` проецирует все темы работы,
а не первую), `import_pmc_inventory` (доступность тела по PMCID, с версией),
`refresh_quartiles`.

```python
@dataclass(frozen=True)
class SyncReport: source, seen, added, updated, unchanged, stale, duplicate,
                  absent, pruned, ranked, truncated
def sync_pmc_inventory(path, pool_path, *, prune=False, limit=None,
                       batch=2000) -> SyncReport
def sync_works(pool_path, works, *, batch=500) -> SyncReport
def sync_openalex(path, pool_path, *, limit=None) -> SyncReport
def sync_openalex_lines(lines, pool_path, *, limit=None) -> SyncReport
def refresh_quartiles(pool_path, *, work_ids=None, batch=500) -> int
```

Инкремент: источник говорит, что есть сейчас, каталог — что уже записано, и
пишется только разница. Источник не переписывает то, о чём не изменилось, и не
роняет строки, которых не понимает.

- **PMC-инвентарь.** Версия сравнивается численно (`PMC1.10` новее `PMC1.9`);
  та же версия — `unchanged` без записи, новее — `updated`, старее — `stale`
  (каталог впереди источника). PMCID, которого каталог не знает, — `added`.
  PMCID, который каталог знает по `source='pmc-oa'`, а инвентарь больше не
  перечисляет, — `absent`; удаляется только с `prune`, потому что строка
  каталога говорит о бакете, а не о корпусе. Пустой инвентарь с `prune` —
  отказ, а не стирание каталога. Строки других `source` не считаются
  отсутствующими, не переименовываются и не удаляются (удаление и сброс флага
  ограничены `source='pmc-oa'`); после удаления `works.has_full_text`
  пересчитывается запросом `EXISTS`, а не по списку PMCID.
- **Отсутствие устанавливается только по полному скану.** `absent`
  считается, если поток дошёл до конца; если `limit` реально отсёк данные,
  `absent = 0`, а `truncated = true` — «отсутствие не проверялось», и это
  отличие видно в отчёте. `limit`, который совпал с концом файла, усечением не
  считается. `prune` вместе с `limit` — отказ.
- **Absent считается через временную таблицу** `seen_pmc` (`temp_store=FILE`):
  инвентарь на миллионы версий не должен лежать в RAM, и порядок файла не
  предполагается. Список отсутствующих тоже материализуется во временную
  таблицу с первичным ключом, чтобы prune не сканировал её на каждой пачке.
- **OpenAlex.** Снапшот — полный дамп, поэтому строка, чей `updated_at` не
  новее сохранённого, пропускается без записи: больше — `updated`, ровно
  столько же — `unchanged`, меньше — `stale`; отсутствующая работа — `added`,
  более новая — с переписыванием тематических связей. Даты сравниваются как
  моменты, а не как строки: равный момент, записанный как `Z` и как
  `+00:00`, — одно и то же. Если дата пустая или неразбираемая с любой
  стороны, сохранённая строка выигрывает (текстового сравнения нет): строка без
  даты не обновляется, пока каталог не будет пересобран.
- **Повтор ключа внутри пачки** схлопывается в самую новую версию (PMCID) или
  строку (работу) и считается отдельным `duplicate`, а не `stale` и не
  `unchanged`: иначе классификация отброшенной копии зависела бы от того, что
  каталог знает о версии, которую всё равно не записывали. Повтор в более
  поздней пачке — уже не дубликат, а сравнение с записанным каталогом.
  Инвариант: `added + updated + unchanged + stale + duplicate = seen` на
  единицах источника (версии инвентаря, валидные работы OpenAlex; `absent` и
  `pruned` считают уникальные PMCID).
- **`limit` считает работы, а не строки файла**: невалидная строка JSONL не
  съедает бюджет ни для файла, ни для stdin. `limit` и `batch` меньше
  единицы — `ValueError` в API и код 2 в CLI.
- **`fulltext` мержит, а не заменяет**: инвентарь знает версию и источник, но не
  `sha256`/`chars`; upsert сохраняет то, что вызывающий не передал. Для
  `has_supplement` различаются «не знаю» (ключа нет — значение остаётся) и
  явное `false` (сбрасывает ранее записанное `true`); `source` существующей
  строки не перезаписывается. Раньше `INSERT OR REPLACE` затирал эти колонки.
- **`has_full_text` — функция строки**: при записи любой пачки работ флаг
  пересчитывается по наличию PMCID в `fulltext`, поэтому порядок
  `pool-sync --openalex` и `--pmc-inventory` и смена PMCID не оставляют
  расхождения.
- **Квартиль** пересчитывается в той же транзакции, что и запись работ: процесс,
  убитый между записью и ранжированием, не оставит новую работу с рангом 5.
- **Писатель один.** Каталог открывается в WAL (`init_pool`) с
  `busy_timeout=5000`, так что чтение (`pool-query`, `hydrate`) не блокирует
  запись и наоборот; два одновременных `sync` не поддерживаются — это
  операторская ошибка, а не режим. Батчи и идемпотентность: каждые N строк —
  одна транзакция; убитый sync на повторе доигрывается, потому что записанное
  становится `unchanged`.

CLI: `pool-init`, `pool-build` (`--topics`, `--scimago`,
`--openalex PATH|-`, `--pmc-inventory`, `--limit`), `pool-sync` (`--pool`,
ровно один из `--pmc-inventory PATH`/`--openalex PATH|-`, `--prune` только с
инвентарём и только без `--limit`, `--limit`, `--json`; другой набор и
`--limit` меньше единицы — код 2, несовместимая схема, нечитаемый файл или
битый gzip — код 1), `pool-query`
(`--domain`, `--field`, `--topic`/`--work-topic`,
`--quartile Q1..Q4`, `--year-from/--year-to`, `--has-full-text`,
`--license-open`, `--limit`, `--offset`, `--json`), `pool-get`, `pool-stats`.
Флаги `--has-full-text` и `--license-open` трёхзначные: их отсутствие — «не
фильтровать», а не «только выключенные».

## lise.bibtex

```python
def render_bibtex(papers: Sequence[Mapping[str, Any]]) -> str: ...
def export_bibtex(corpus: CorpusStore, *, topic_id: str | None = None,
                  session_id: str | None = None,
                  limit: int | None = None) -> str: ...
```

## lise.cli

Команда `lise` (entry point `lise.cli:main`): `init`, `setup`, `topics`, `list`,
`show`, `bibtex`, `audit`, `check`, `contradictions`, `falsify`,
`investigate`, `novelty`, `attempts`, `find`, `seed-conditions`, `ground`,
`score-facets`, `eval`, `extract`, `extract-claims`, `select-evidence`,
`verify-claims`, `mentions`,
`ingest`, `ingest-pdf`, `ingest-bibtex`, `ingest-pmc`, `hydrate`, `fetch-supplements`, `refresh`, `cache`,
`sources`, `pack`.
У всех, кроме `setup`, `sources`, `score-facets`, `eval arena` и `pack build`/`pack fetch`
(первой нужен `--lake`, второй обходится без БД), обязателен `--db`; у `cache`
допустим `--cache` вместо `--db`. Читают БД `topics`, `list`, `show`, `bibtex`, `audit`,
`check`, `contradictions`, `falsify` (без `--record`), `investigate`,
`novelty`, `attempts`, `eval corpus`, `find`;
пишут — `init` (схема), `extract` (батч claim/entity/mention),
`extract-claims` (вызов модели + батч + манифест рана), `falsify --record`
(артефакт отчёта + строка аудита; корпус не трогает), `select-evidence`
(вызов модели + рёбра evidence к гипотезе), `ground` (CURIE сущностям),
`mentions`
(детерминированные рёбра `mentions`), `ingest`, `ingest-pmc`, `hydrate`,
`fetch-supplements` (сеть + артефакты), `refresh`
(сеть + корпус), `cache` (своя база кэша). `pack build` читает локальное
озеро и пишет детерминированный corpus pack; `pack fetch` скачивает релизный
ассет с проверкой sha256; `pack verify`/`pack import` работают офлайн. Ни одна
команда не придумывает цитаты.

`list` принимает `--topic`, `--session`, `--kind`, `--limit`, `--published-before`
и один из `--offset`/`--before-id`: вторым флагом листают по курсору, не
пересчитывая префикс.
`lise list --kind entity` печатает в строке `label` сущности; `lise topics`
показывает счётчик `entities=N` (для ненулевого счётчика).
`check` печатает JSON-отчёт `citecheck` и возвращает 0 или 1; с `--artifacts DIR`
цитаты проверяются по файловому хранилищу артефактов. Проверка по артефакту —
режим по умолчанию: статья без текста делает цитату недоказанной, поэтому
`check` на `metadata_only` корпусе возвращает 1. `--no-require-artifacts`
читает унаследованный корпус без такого требования.
`--require-edge-provenance` дополнительно требует обоснование и источник у
каждого ребра доказательства.
`verify-claims --db DB --paper P [--model B] [--limit N] [--batch]` обходит
claim'ы статьи и печатает `lise.claimcheck`-отчёт `{paper_id, claims, verdicts,
rejected, results}`; с `--batch` — один вызов на статью и дополнительное поле
`mode: "batch"`; отклонение — это находка, а не ошибка, поэтому код 0; любая
`ValidationError`/`TransportError` — `verify-claims: ...` в stderr и код 1.
`show --db DB ID [--artifacts DIR]` печатает сущность и её исходящие рёбра; для
гипотезы добавляет `evidence_status` (тот же смысл, что в `investigate`): с
`--artifacts` цитаты проверяются по тексту, без него живой вердикт `unchecked`.
`falsify --record [--artifacts DIR] [--run-id R]` дополнительно пишет отчёт в
хранилище артефактов (по умолчанию `<db>.artifacts`) и одну строку аудита;
корпус, рёбра и версии гипотезы не меняются, повтор того же ответа не
дублируется. `attempts --hypothesis ID [--artifacts DIR] [--limit N]` печатает
JSON `{hypothesis_id, attempts, count}`, где у каждой попытки есть `artifact`,
`created_at`, `run_id`, `counterexamples`, а с `--artifacts` — `report` или
`problem`; неизвестная гипотеза — код 1.
`contradictions --hypothesis ID` печатает матрицу `lise.resolve` как JSON
(`ensure_ascii=False`, `indent=2`, `sort_keys=True`) и возвращает 1 с
`contradictions: ...` в stderr для неизвестного id или id не-hypothesis.
`hypotheses --db DB [--domain biomed] [--topic ID] [--min-support 2]
[--top-k 3] [--max 100] [--session S] [--run-id R] [--json] [--create]` печатает
ранжированные кандидаты (с `--json` — точный JSON), а с `--create` — по строке
`dedupe_key created|known hypothesis_id`; `--create` требует `--session`.
`ground --db DB --ontology PATH --session S [--paper ID] [--run-id R] [--limit N]
[--dry-run]` привязывает сущности корпуса к онтологии из артефакта
(`lise.grounding`): узел без CURIE получает CURIE, только если все его имена
дают ровно один термин; `--dry-run` печатает план и ничего не пишет; CURIE,
принадлежащий другому узлу, — строка `conflict` в отчёте, а не слияние.
Печатает JSON `{ontology, terms, checked, counts, rows}`, где `counts` — по
статусам `grounded|would_ground|already|unmatched|ambiguous|conflict`.

`seed-conditions --db DB --session S [--run-id R]` прикрепляет словарь условий
(`lise.vocabulary`) и печатает JSON `{conditions, new_entities, entities}`;
повторный прогон идемпотентен, `new_entities` тогда 0.

`find --query TEXT [--kind {claim,paper}] [--paper ID] [--limit N] [--json]`
ранжирует claim'ы (по умолчанию) или статьи лексическим индексом и **не зовёт
модель и не ходит в сеть**: без `--json` печатает по строке на попадание
`rank. id [kind] text`, с `--json` — список объектов `{id, kind, paper_id,
title, text, quote}` в порядке `bm25`; `--paper` сужает claim'ы до одной
статьи и несовместим с `--kind paper` (код 2), `--limit` меньше единицы даёт
пустой список, неизвестный id статьи — пустой список, а не ошибку.

`score-facets --golden PATH --case NAME --batch PATH [--coverage] [--no-extra]
[--match-quotes {exact,contains}]` не трогает корпус:
загружает golden, находит кейс по имени (неизвестное имя — `score-facets: ...`
в stderr и код 1), читает батч через `lise.extract.load_extract_batch`, считает
`score_case(case, batch.claims, include_unmatched=args.coverage,
include_extra=args.include_extra, match_quotes=args.match_quotes)` и печатает
JSON-отчёт с теми же опциями `json.dumps`; любая `ValidationError` даёт
`score-facets: ...` в stderr и код 1. Без `--coverage` действует режим v0.11:
измеряются только claim'ы, которые произвели обе стороны.

`eval corpus --db DB (--session S | --topic T) [--artifacts DIR] [--cutoff DATE]`
печатает JSON `{mode, scope, fidelity, retraction, temporal}`; без `--cutoff`
секция `temporal` равна `null`. `eval arena --golden PATH --a DIR [--b DIR] [--no-extra]
[--match-quotes {exact,contains}]` читает `*.json` батчи из каталогов (имя кейса —
имя файла без расширения) и печатает отчёт арены. `eval tokens --db DB
--run-id R [--run-id R ...]` печатает `token_usage` перечисленных ранов; цена
не считается, а `missing`/`without_usage` — данные отчёта, а не код 1. Все три
команды печатают только JSON, без `--json`; любая `ValidationError` даёт
`eval: ...` в stderr и код 1, отсутствующий или противоречивый флаг — код 2.

`ingest` принимает повторяемый `--id` (doi:/pmid:/pmcid:/openalex_id:/arxiv:/
local:), `--session`, `--topic`, `--source`, `--cache`, `--artifacts`,
`--mailto`, `--no-full-text`, `--no-retraction-check`,
`--allow-non-commercial`, `--enrich-known`, `--json`; код возврата 1, если хотя
бы один item — `error`. Пути по умолчанию: кэш `<db>.http-cache.db`, артефакты
`<db>.artifacts/`, закладка прогонов `<db>.bookmark.db`.

`ingest --file PATH --id local:SLUG --title T --author A [--author A2] --year Y
[--license L] [--published-at D]` импортирует локальный UTF-8 текст без сети:
ровно один `--id` схемы `local`, обязательные `--title`/`--author`/`--year`,
несовместимость с `--source`, `--enrich-known` и `--no-full-text` (код 2 и
`ingest: ...` в stderr), `--id local:...` без `--file` — тоже код 2. Клиент
сети в этом режиме не создаётся; нечитаемый файл — код 1.
`hydrate --pool PATH --db DB --session S` прикрепляет строки каталога к корпусу
через `lise.ingest.pipeline`, а строки с записанной версией объекта — через бакет
PMC OA (`PmcOaImporter.import_batch`), поэтому supplementary обнаруживаются в том
же прогоне. Отбор: `--domain`, `--field`, `--work-topic`
(тема OpenAlex, подстрока `works.topic`), повторяемый `--quartile`, `--year-from`,
`--year-to`, трёхзначные `--has-full-text`/`--license-open`, `--limit`,
`--offset`; `--topic` — исследовательская нить корпуса, к которой привязываются
статьи, как у `ingest`. `--run-id` задаёт id, под которым прогон пишется в
закладку `<db>.bookmark.db` (`--queue` переопределяет путь), `--chunk` — размер
батча кандидатов на одну запись. `--resume RUN_ID` продолжает записанный
прогон: `--pool` и `--session` тогда не нужны, повторяются только `pending` и
`error`, а статья, уже лежащая в корпусе, закрывается без запроса. `--dry-run`
печатает план и не ходит в сеть (в том числе с `--resume`: тогда печатается
записанный прогон, а не запрос); отсутствующий `--db` при `--dry-run` не
создаётся, и закладка тоже. `--chunk` меньше единицы — код 2; неоткрываемая
закладка — `hydrate: ...` в stderr и код 1. Строка `resume with: ...` идёт в
stderr, чтобы `--json` оставался машиночитаемым. `--cache`, `--artifacts`,
`--mailto`, `--allow-non-commercial`, `--no-full-text`,
`--no-retraction-check`, `--json` — как у `ingest`. Код возврата 1, если хотя бы
один item — `error`. `pool-query` принимает `--work-topic` как синоним `--topic`.
`fetch-supplements --db DB (--paper ID | --all) [--limit N] [--max-mb N]
[--kind EXT] [--workers N] [--profile P] [--cache PATH] [--artifacts DIR]
[--mailto M] [--allow-non-commercial] [--json]` качает байты уже
обнаруженных supplementary: ровно один из `--paper`/`--all` (иначе код 2),
`--kind` можно повторять (`--kind xlsx --kind pdf`, точка в расширении
необязательна), `--max-mb` по умолчанию — лимит профиля, `--limit` меньше
единицы и нечисловой `--max-mb` — код 2, неизвестная статья в `--paper` — код 1.
Код 1 — если хотя бы один файл получил статус `error`; отказ по лицензии — не
ошибка. Клиент поднимает собственный потолок тела до `--max-mb` + 1 МиБ, иначе
запрошенный пользователем файл отвергался бы транспортом раньше лицензии.

`refresh` принимает `--session`, `--max-age-days`, `--limit`, `--cache`,
`--artifacts`, `--mailto`, `--json`.
Сетевые команды читают окружение: `LISE_MAILTO` — контакт polite-пула (нужен
Unpaywall), `LISE_NCBI_API_KEY` — ключ NCBI, поднимающий пейсинг eutils до
10 запросов/с.
`cache` принимает `--cache`/`--db`, `--purge-expired`, `--json`.
`sources` печатает реестр адаптеров и политики хостов, `--json` — машиночитаемо.
`extract` принимает `--input PATH` с JSON-батчем версии 1 и необязательный
`--artifacts DIR` для сверки цитат по тексту, печатает `BatchReport` как JSON
и возвращает 1 при любой ошибке чтения или валидации.
`mentions` требует ровно один из `--session`/`--topic`/`--paper`, принимает
необязательный `--run-id` и печатает `MentionReport` как JSON.

`extract-claims` принимает обязательные `--paper` и `--session`, а также
`--topic`, `--run-id`, `--artifacts DIR`, `--out PATH`, `--cache PATH`,
`--model`, `--base-url`, `--timeout SECONDS` (по умолчанию 60),
`--reasoning-effort` (то же в `LISE_LLM_REASONING_EFFORT`; без флага — дефолт
провайдера), `--offline` и `--salvage` (сохранить валидные claim'ы,
отвергнутые перечислить по индексу). `--out` пишет скомпилированный батч
(`batch.as_dict()`, тот же JSON-формат версии 1) до его применения, поэтому
прогон можно воспроизвести и оценить через `score-facets`/`eval arena`; ошибка
записи — `extract-claims: ...` и код 1. Модель берётся из `--model` или `LISE_LLM_MODEL`
(без неё — отказ), адрес — из `--base-url`, `LISE_LLM_BASE_URL` или
`DEFAULT_BASE_URL`, ключ — из `LISE_LLM_API_KEY`; кэш по умолчанию
`<db>.llm-cache.db`. Команда строит промпт по проверенному тексту статьи
(неизвестная статья или отсутствующий артефакт — отказ до вызова модели),
вызывает `lise.llm`, компилирует батч и **до** его применения регистрирует
`add_run` с моделью, `prompt_version`, seed и payload
`{paper_id, prompt_tokens, completion_tokens, cached, response_sha256}`;
затем применяет батч и печатает JSON
`{run_id, paper_id, model, prompt_version, prompt_tokens, completion_tokens,
cached, claims, mentions_written, mentions_existing, rejected}`; `rejected` —
список `{index, reason}` (пустой у строгого прогона). `ValidationError` и
`TransportError` дают `extract-claims: ...` в stderr и код возврата 1.

`select-evidence` принимает обязательные `--hypothesis`, `--paper` и
`--session`, необязательный `--question` (переопределяет текст гипотезы) и те
же `--run-id`, `--cache`, `--model`, `--base-url`, `--timeout`,
`--reasoning-effort`, `--offline`, что и `extract-claims`. Команда читает
claim'ы статьи из корпуса (статья без claim'ов — отказ до вызова модели),
спрашивает модель, какие из них отвечают на вопрос, и пишет рёбра
`add_evidence` с relation и обоснованием; новых claim'ов не создаёт. Вопрос
по умолчанию — `hypothesis.text`. Печатает JSON
`{run_id, hypothesis_id, paper_id, question, model, prompt_version,
prompt_tokens, completion_tokens, cached, claims_shown, selected, relations,
linked}` и регистрирует `add_run` с payload вида `selection`.
`ValidationError`/`TransportError` — `select-evidence: ...` и код 1.

Версия пакета: `lise.__version__ == "0.21.0"`. Runtime-зависимостей нет.

## Schema v8: субстрат платформы (0.19)

На момент Захода 1 версия схемы была `SCHEMA_VERSION = 8` (сейчас 10).
Миграция `v7 → v8` идемпотентна: старые БД бэкфиллятся в той же транзакции,
БД из будущего отвергается `SchemaError`.
Код ядра остаётся `stdlib-only`; все новые колонки nullable или с дефолтом.

### lise.domains
```python
@dataclass(frozen=True)
class DomainPack:
    id: str
    version: str
    study_types: frozenset[str]
    outcome_classes: frozenset[str]
    outcome_polarity: Mapping[str, str]        # higher_better | higher_worse | axis
    outcome_keywords: Mapping[str, tuple[str, ...]]
    comparison_axes: tuple[str, ...]
    extraction_guidance: str = ""

DEFAULT_DOMAIN = "biomed"
def get_domain_pack(domain_id: str = "biomed") -> DomainPack   # неизвестный id -> ValueError
def list_domain_packs() -> tuple[str, ...]                    # biomed первым
```
Пакеты лежат в `src/lise/data/domains/*.json`: `biomed` (дефолт, побитово
совпадает с константами models/resolve), `molecular_biology`,
`chemistry_materials`, `general_science`.

### lise.models
- `EVIDENCE_TIERS = frozenset({"full_text", "table", "supplement", "abstract"})`.
- `FACET_KEYS` получает `"dosage"`; `PROMPT_FACET_KEYS = FACET_KEYS - {"dosage"}`.
  Промпт экстрактора перечисляет только `PROMPT_FACET_KEYS`, поэтому текст
  промпта и его версия не менялись; `SCHEMA_SHA256` считается по тому же
  набору.
- `EntityKind` получает `"context"`; `StudyContext` (kind `context`):
  `paper_id, name, system, study_type, intervention, locator, quote,
  quote_offsets` обязательны, `comparator, dosage_regime, assay_method,
  sample_size, pitfalls, lineage` опциональны. Цитата проверяется тем же
  правилом, что у claim: `end - start == len(quote)`.
- `Claim` получает `context_id: str | None = None`, `evidence_tier: str =
  "full_text"`, `effect_metric: str = ""`. `evidence_tier` проверяется по
  закрытому множеству; `effect_metric` — свободный текст ≤ `MAX_EFFECT_METRIC_CHARS`.

### lise.kernel / lise.store (v8)
Новые таблицы (все — индексы, источник истины остаётся в payload):
- `claim_index(claim_id PK, paper_id, domain, outcome_class, direction,
  study_type, evidence_tier, published_day)` — поддерживается триггерами на
  `corpus_entities`; `domain` берётся из `corpus_topics.domain`;
- `paper_coverage(paper_id, artifact_sha256, pass_kind, scope_key, domain,
  schema_sha256, prompt_version, model, claims_written, truncated,
  omitted_locators, run_id, created_at, PK(...))` — реестр прочитанного;
- `paper_blocks(paper_id, locator, kind, start, end, body)` + FTS5
  `paper_blocks_fts` — секционный поиск для Zoom-In;
- `corpus_meta(key, value)` — счётчики `entity_names_epoch` (кэш имён) и
  `corpus_write_epoch` (действительность keyset-курсоров);
- `corpus_topics.domain TEXT NOT NULL DEFAULT 'biomed'`; `add_topic(...,
  domain="biomed")`.

Новые методы `CorpusStore` (и `SqliteCorpusStore`):
```python
CoverageRecord(paper_id, artifact_sha256, pass_kind, scope_key, domain="biomed",
               schema_sha256="", prompt_version="", model="", claims_written=0,
               truncated=False, omitted_locators=(), run_id=None, created_at="")
BlockHit(paper_id, locator, kind, start, end, snippet, rank)

links_of_many(entity_ids, *, rel=None, as_of=None) -> dict[str, list[Link]]
record_coverage(entry: CoverageRecord) -> None          # upsert
coverage_of_many(paper_ids, *, domain=None) -> dict[str, list[CoverageRecord]]
index_paper_blocks(paper_id, blocks) -> int
search_paper_blocks(query, *, paper_ids=None, kinds=None, limit=50) -> list[BlockHit]
claim_ids_for_cluster(*, domain="biomed", outcome_class=None, study_type=None,
                      published_before=None, limit=None) -> list[str]
entity_names_epoch() -> int
```

### lise.service
- `attach_context(store, context, *, session_id, topic_id=None, audit="",
  artifact_store=None, lineage=None, run_id=None, require_artifact=True) -> str` —
  проверяет `artifact_text[start:end] == context.quote` и не-отозванность
  статьи, пишет узел и ребро `context_of` к статье.
- `attach_claim`: если у claim задан `context_id`, пишет ребро `in_context`
  после проверки, что контекст существует и принадлежит той же статье
  (`ValidationError` иначе).
- `attach_paper`: при наличии `artifact_text` и `artifact_map` индексирует
  блоки в `paper_blocks` (идемпотентно).
- Константы рёбер: `REL_CONTEXT_PAPER = "context_of"`,
  `REL_CLAIM_CONTEXT = "in_context"`.

### lise.resolve
- `corpus_conflicts(store, *, topic_id=None, limit=None, outcome_class=None,
  domain="biomed")`: при `outcome_class` читает только срез `claim_index`
  вместо страницы всего корпуса; семантика вердиктов не меняется.
- Новая ось `dosage`: пара с противоположным эффектом и разными значениями
  фасета `dosage` даёт `conditional_divergence(axes=["dosage"])`.
- `missing_facets` считается по `PROMPT_FACET_KEYS`, поэтому старые claim'ы
  не начинают «не хватать» dosage.
- Чтение `mentions` батчится через `links_of_many` (один запрос на чанк).

### lise.lexicon
```python
@dataclass(frozen=True)
class LocalAbbreviation(short, long, offsets: tuple[int, int])
extract_local_abbreviations(text: str) -> dict[str, LocalAbbreviation]  # Schwartz–Hearst
expand_abbreviations(value: str, abbreviations: Mapping[str, LocalAbbreviation]) -> str
```
Смещения указывают на определение в тексте статьи; раскрытие — только целыми
токенами и только из определений этой же статьи.

### lise.extractor
- `ExtractionPrompt.abbreviations: tuple[tuple[str, str], ...] = ()` — короткие
  формы, определённые в статье.
- `compile_extract_batch` раскрывает эти формы в значениях фасетов и
  перепроверяет payload; `quote`/`quote_offsets` не меняются.
- Промпт и его версии не изменились (см. тест на дрейф промптов).

### lise.claimcheck
- `EXTENDED_VERDICTS = (*VERDICTS, "distorts_result", "missing_context_in_quote")`
  и отдельная версия промпта `EXTENDED_CLAIM_CHECK_PROMPT_VERSION`; без
  контекста промпт, версия и словарь остаются прежними.
- `build_claim_check_prompt(claim, *, context=None)`,
  `check_claim(..., *, context=None)`, `prepare_claim_check(..., *, context=None)`:
  при переданном контексте модель видит условия из Methods и расширенный
  словарь вердиктов; `distorts_result` считается дефектом claim'а,
  `missing_context_in_quote` — свойством цитаты.

## Schema v9: обратная связь по claim'ам (11.E/E1)

Версия схемы `SCHEMA_VERSION = 9`. Миграция `v8 → v9` идемпотентна: таблица,
индексы и триггеры создаются `IF NOT EXISTS`, старые БД открываются без потери
данных, БД из будущего по-прежнему отвергается `SchemaError`. Исторические
разделы ниже сохраняют версию схемы на момент описываемого Захода.

### lise.kernel / lise.store (v9)

- `claim_feedback(id TEXT PRIMARY KEY, claim_id TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (verdict IN ('wrong','quote_mismatch','ok')),
  note TEXT, run_id TEXT, created_at TEXT NOT NULL)`; индексы
  `idx_claim_feedback_claim (claim_id)` и `idx_claim_feedback_run (run_id)`.
- Таблица append-only: триггеры `claim_feedback_no_update` и
  `claim_feedback_no_delete` отзывают `UPDATE`/`DELETE` через `RAISE(ABORT)`.
  Новый вердикт — новая строка с новым `id`; предыдущая не перезаписывается.
- `CorpusStore.add_feedback(claim_id, verdict, *, note=None, run_id=None)
  -> Feedback` и `CorpusStore.feedback(*, run_id=None, claim_id=None,
  claim_ids=None) -> list[Feedback]` — запись и чтение таблицы. Порядок строк
  `(created_at, id)`.

### lise.models / lise.service (v9)

~~~python
FEEDBACK_VERDICTS: tuple[str, ...] = ("wrong", "quote_mismatch", "ok")
MAX_FEEDBACK_NOTE_CHARS = 2000

@dataclass(frozen=True)
class Feedback:
    id: str
    claim_id: str
    verdict: str
    note: str | None
    run_id: str | None
    created_at: str
    def as_dict(self) -> dict[str, Any]: ...

record_feedback(store, claim_id, verdict, note=None, run_id=None) -> Feedback
list_feedback(store, run_id=None, claim_id=None) -> list[Feedback]
~~~
- Неизвестный `claim_id` или цель не-kind `claim` — `ValidationError`.
- `verdict` вне `FEEDBACK_VERDICTS`, `note` не строка или длиннее 2000
  символов — `ValidationError`; ни одна строка не пишется.
- Без явного `run_id` вердикт наследует `payload.lineage.run_id` claim'а;
  явный аргумент побеждает.

### lise-web (v9)

- `POST /api/claims/{claim_id}/feedback` с телом `{verdict, note?}` → 200
  `{id, claim_id, verdict, note, run_id, created_at}`; неизвестный claim — 404,
  неверный `verdict` или `note` длиннее 2000 — 422.
- `GET /api/runs/{run_id}/feedback` → `{feedback: [...]}` для claim'ов этого
  run; неизвестный run даёт пустой список, а не 404.

### lise.packs (v9)

- `FORMAT_VERSION = "lise.pack/3"`; читаются `lise.pack/2` и `lise.pack/3`.
  v3 добавляет член `feedback.jsonl` и счётчик `counts["feedback"]`; v2-паки
  без фидбека читаются и импортируются как раньше.
- Строки `feedback.jsonl` канонические: ключи отсортированы, порядок
  `(created_at, id)`, каждый verdict ссылается на claim архива. Член входит в
  merkle, поэтому подмена вердикта ломает `verify_pack`.
- `import_pack` восстанавливает строки по `id` идемпотентно: тот же `id` с
  другим содержанием — отказ, повторный импорт строк не добавляет.
  `PackImportReport.feedback` считает вставленные строки.

## Schema v10: журнал отбора в ядре (12.B)

Версия схемы `SCHEMA_VERSION = 10`. Миграция `v9 → v10` идемпотентна:
таблица, индексы и триггеры создаются `IF NOT EXISTS`. Если пакет уже создал
`run_selection_log` без колонки `version`, таблица **пересобирается** (CREATE
новой → INSERT SELECT с `version = 1` → DROP старой → RENAME), поэтому
вторая запись того же ключа действительно добавляет версию 2. Миграция
не удаляет строки и не отключает FK; осиротевшие `run_id` восстанавливаются
записью в `corpus_runs`. Старые БД открываются без потерь, БД из будущего
по-прежнему отвергается `SchemaError`.

### lise.kernel (v10)

- `run_selection_log(run_id, paper_id, stage, version, score, reason,
  created_at)` — таблица ядра: `run_id TEXT NOT NULL REFERENCES corpus_runs(id)`,
  `PRIMARY KEY (run_id, paper_id, stage, version)`, индексы
  `idx_run_selection_log_run (run_id)` и
  `idx_run_selection_log_run_stage (run_id, stage)`.
- Журнал append-only: триггеры `run_selection_log_no_update` и
  `run_selection_log_no_delete` отзывают `UPDATE`/`DELETE` через
  `RAISE(ABORT)`.
- Версии монотонны: триггер `run_selection_log_version_monotonic` запрещает
  `version <= MAX(version)` для того же `(run_id, paper_id, stage)`.
- Шаги миграции лежат в `V10_STATEMENTS`; пакету больше не нужно создавать
  таблицу в рантайме.
- Для каждого `run_id` без строки `corpus_runs` создаётся манифест
  `created_at = MIN(created_at)` его решений, `model = ''`, `payload =
  {"recovered":"selection log without a run row"}`. Решения не удаляются,
  FK остаётся включённым: провенант осиротевшего лога восстанавливается, а
  не отбрасывается.

### lise_swarm (v10)

- `record_selection(store, run_id, entries) -> int` append-only: в одной
  транзакции для каждого `(paper_id, stage)` берётся `MAX(version) + 1` и
  вставляется новая строка; прежняя не перезаписывается.
- `prisma_summary(store, run_id)` считает каждую пару `(paper, stage)` один
  раз — по её последней версии.
- `lise_web.views.prisma_view` тоже показывает только последнюю версию
  каждого `(paper_id, stage)`: в UI нет дублей решения, видны последние
  причина и скор.
- `ensure_prisma_table` удалён: таблицу создаёт открытие БД ядром.
- Ран регистрируется в `corpus_runs` одним пакетом вместе со всеми решениями
  после волн (требование FK); отменённый ран не оставляет ни манифеста, ни
  журнала. Подписанный манифест записывается один раз в конце рана.

## Schema v11: журнал решений (13.A)

Версия схемы `SCHEMA_VERSION = 11`. Миграция `v10 → v11` идемпотентна:
таблица, индексы и триггеры создаются `IF NOT EXISTS`; существующие строки и
Foreign Keys не трогаются. Новый публичный API описан ниже и входит в тот же
коммит, что и миграция.

### lise.decisions

```python
DECISION_STAGES = ("retrieve", "screen", "rank", "extract", "verify", "select")
DECISION_ACTIONS = ("candidate", "selected", "rejected", "ranked", "verified")
DECISION_SUBJECT_KINDS = ("paper", "claim", "hypothesis", "query")
RETRIEVAL_REASONS = frozenset({
    "year_cutoff", "license", "retracted", "covered", "no_identifier",
    "no_artifact", "cap", "duplicate", "low_score",
})
DECISION_REASONS = frozenset({"no_quote", "bad_offsets", "below_threshold"})
REASON_CODES = RETRIEVAL_REASONS | DECISION_REASONS

def record_decision(store: LiseStore, run_id: str, *, stage: str,
    subject_kind: str, subject_id: str = "", action: str, reason: str,
    reason_code: str = "", citation_token: str = "", call_digest: str = "",
    response_digest: str = "", model: str = "", system_fingerprint: str = "",
    cached: bool = False, prompt_tokens: int = 0, completion_tokens: int = 0,
    payload: Mapping[str, Any] | None = None) -> str: ...
def list_decisions(store: LiseStore, run_id: str, *, stage: str | None = None,
                   limit: int = 500) -> list[dict[str, Any]]: ...
def decision_trace(store: LiseStore, citation_token: str) -> list[dict[str, Any]]: ...
```

- `agent_decisions`: `id` детерминирован (`d` + первые 16 hex
  `sha256(run_id|seq|stage|subject_id|action)`), `UNIQUE (run_id, seq)`, FK
  к `corpus_runs(id)`; индексы `(run_id, seq)`, `(run_id, stage)`,
  `(citation_token)`. `seq` присваивается внутри транзакции, повтор того же
  `(run_id, seq)` — отказ.
- reason обязателен и непуст после полного trim (пробелы, tab, CR, LF);
  `stage`, `subject_kind`, `action` — закрытые словари; `payload` ≤ 4096 байт.
  Нарушение — `ValidationError` в сервисе и `RAISE(ABORT)` триггера
  `agent_decisions_require_reason`, то есть и запись в обход сервиса не проходит.
  Непустой `reason_code` сверяется со словарём только сервисом: БД гарантирует
  лишь NOT NULL колонки, словарь в SQL не дублируется.
- `citation_token` принимается только если он уже есть в `corpus_entities`;
  `payload` проходит через `canonical_payload("decision", ...)` и укладывается
  в тот же бюджет 4 KiB. Нарушение — `ValidationError`, не предупреждение.
- Триггеры `agent_decisions_no_update`, `agent_decisions_no_delete` и
  `agent_decisions_no_replace` запрещают UPDATE, DELETE и `INSERT OR REPLACE`
  с существующим id или `(run_id, seq)`: объяснение не может исчезнуть или
  молча замениться после проверки.
- `list_decisions` возвращает строки в порядке `seq` (с разкодированным
  `payload` и булевым `cached`), `decision_trace` — все решения по цитате в
  порядке `created_at, run_id, seq`, а не по seq между разными ранами.
  Оба ответа на вопрос «почему эта статья» не вызывают модель.
- CLI: `lise decisions --db DB --run RUN [--stage S] [--json]` и
  `lise decisions --db DB --citation TOKEN`.

## Schema v12: вопрос как объект (14.A)

Версия схемы `SCHEMA_VERSION = 12`. Миграция `v11 → v12` идемпотентна:
`CREATE TABLE IF NOT EXISTS`, индексы и триггеры создаются только один раз;
существующие строки и Foreign Keys не трогаются.

### lise.questions

```python
CONFIG_KEYS = ("model", "prompt_version", "seed", "temperature")
QUESTION_DIFF_KEYS = ("new_papers", "removed_papers", "corpus_changes",
                      "config_changes", "added_tokens", "removed_tokens", "answer_changed")

def question_key_for(text: str, *, domain: str = "biomed",
                     topic_id: str = "") -> str: ...
def create_question(store: LiseStore, text: str, *, domain: str = "biomed",
                    topic_id: str = "", created_by: str = "agent") -> str: ...
def append_answer(store: LiseStore, question_id: str, *, answer: Mapping[str, Any],
                  run_id: str | None = None, cited_tokens: Iterable[str] = (),
                  corpus_state: list[dict[str, Any]], config_state: Mapping[str, Any],
                  note: str = "") -> int: ...
def get_question(store: LiseStore, question_id: str) -> dict[str, Any]: ...
def list_questions(store: LiseStore, *, limit: int = 50) -> list[dict[str, Any]]: ...
def list_versions(store: LiseStore, question_id: str) -> list[dict[str, Any]]: ...
def latest_version(store: LiseStore, question_id: str) -> int: ...
def question_diff(store: LiseStore, question_id: str, from_version: int,
                  to_version: int) -> dict[str, Any]: ...
```

- **Политика идентичности.** `question_key = 'q-' + sha256(json([normalized_text, domain, topic_id]))[:32]`,
  где поля сериализуются каноническим JSON-массивом (без ручного разделителя),
  `normalized_text = strip(collapse_whitespace(NFC(text).casefold()))`, а
  `domain/topic = strip().casefold()`. Тот же key —
  та же сущность: повторный `create_question` возвращает существующий id и
  не пишет дубль. Переформулировка даёт другой key и **новый вопрос**, а не
  новую версию старого.
- `answer` сериализуется канонически (`sort_keys`, разделители без пробелов),
  укладывается в бюджет 4096 байт; `answer_sha256` — sha256 этой строки.
  Превышение и не-JSON — `ValidationError` с сообщением про `answer`, а не
  предупреждение.
- `cited_tokens` принимаются только если токен уже есть в корпусе (та же
  проверка, что в `lise.decisions`). `corpus_state` — список
  `{paper_id, retracted, allowed_use}`, отсортированный по `paper_id`;
  каждая бумага обязана существовать в корпусе, а `retracted`/`allowed_use`
  должны совпадать с её payload (отсутствующие поля читаются как false и unknown).
  Иначе — `ValidationError`. Записанный снимок историчен: последующая смена
  статуса статьи не переписывает старую версию ответа.
  `config_state` — ровно `{model, prompt_version, seed, temperature}`.
- `question_diff` разделяет причины и никогда их не смешивает: новые
  `paper_id` → `new_papers`, исчезнувшие → `removed_papers`;
  изменившиеся `retracted/allowed_use` у того же
  paper → `corpus_changes`; другое `config_state` → `config_changes`;
  цитаты → `added_tokens/removed_tokens`; другое `answer_sha256` →
  `answer_changed`. Без изменений все списки пусты и флаг ложен.
- Триггеры `research_questions_no_update/no_delete/no_replace` и
  `question_versions_no_update/no_delete/no_replace` запрещают UPDATE,
  DELETE и INSERT OR REPLACE; `question_versions_version_monotonic` требует
  `version = COALESCE(MAX(version), 0) + 1` (пропуск номера — отказ);
  `question_versions_require_answer_sha256` отвергает
  пустой хэш даже при записи в обход сервиса.
- CLI: `lise question --db DB create --text ... [--domain ...] [--topic-id ...] [--json]`,
  `... list [--json]`, `... show --id ID [--versions] [--json]`,
  `... answer --id ID [--from-run RUN] [--answer JSON] [--corpus-state JSON]
  [--config-state JSON] [--cited-token TOKEN] [--json]`,
  `... diff --id ID --from N --to M [--json]`.
- Web (только чтение): `GET /api/questions`, `GET /api/questions/{id}`,
  `GET /api/questions/{id}/diff?from=&to=`. Неизвестный id — 404, неверный
  диапазон версий — 400.

## Schema v13: роли доказательств и уверенность (14.B)

Версия схемы `SCHEMA_VERSION = 13`. Миграция `v12 → v13` добавляет две
колонки в `corpus_links` без пересборки таблицы и без потери старых рёбер:
`certainty TEXT NOT NULL DEFAULT 'high' CHECK (certainty IN
('high','moderate','low','very_low'))}` и
`certainty_reasons TEXT NOT NULL DEFAULT '[]'` (JSON-массив).

```python
EVIDENCE_RELATIONS = frozenset({"supports", "refutes", "neutral", "refines", "context"})
DIRECTIONAL_EVIDENCE_RELATIONS = frozenset({"supports", "refutes", "neutral"})
CERTAINTY_LEVELS = ("high", "moderate", "low", "very_low")
CERTAINTY_REASONS = frozenset({"risk_of_bias", "inconsistency", "indirectness",
                              "imprecision", "publication_bias"})

def add_evidence(store: LiseStore, hypothesis_id: str, claim_id: str, *,
                 relation: str = "supports", confidence: float = 1.0,
                 certainty: str = "high", certainty_reasons: Iterable[str] = (),
                 reviewer: str = "agent", justification: str, session_id: str,
                 audit: str = "", run_id: str | None = None) -> dict[str, Any]: ...
```

- `refines` и `context` — полноценные роли ребра, но **не направленное**
  доказательство: `contradiction_matrix`, `falsify` и eval-сэмплер читают
  только `DIRECTIONAL_EVIDENCE_RELATIONS`. Добавление рёбер с этими ролями не
  меняет список вердиктов и пары матрицы. Неизвестная роль по-прежнему
  `ValidationError`.
- Certainty — closed vocabulary. `certainty != 'high'` требует непустого
  списка причин из `CERTAINTY_REASONS`; `high` с причинами, неизвестный
  уровень или неизвестная причина — `ValidationError`, а не предупреждение.
  Причины дедуплицируются и сортируются; CHECK и триггер
  `corpus_links_certainty_rule` отвергают неизвестный уровень, не-JSON,
  `high` с причинами и понижение без причин даже при записи в обход сервиса.
  Миграция v13 дополнительно восстанавливает триггер монотонности версий
  вопроса на базах, пришедших с v12.
- `report.investigate` возвращает `evidence_certainty` со счётчиками уровней
  и отсортированным списком причин; `render_markdown` печатает уровень и
  причины рядом с evidence-строками. Вердикты матрицы и статус гипотезы от
  уверенности **не зависят**.

## Пакеты знаний и локальная онтология (Заход 2)

Заход 2 не меняет схему корпуса (`SCHEMA_VERSION = 8`) и не добавляет
runtime-зависимостей. Появляются два новых шва: перенос проверенного корпуса
между установками (`lise.packs`) и оффлайн-разрешение имён в CURIE
(`packages/lise-ontology`), а также `uv workspace`, в котором живут оба пакета.

### Рабочее пространство и границы

- Корневой `pyproject.toml` содержит `[tool.uv.workspace] members = ["packages/*"]`;
  `lise-ontology` подключён в dev-extra, поэтому `uv sync --extra dev` ставит
  и ядро, и пакет. Точка входа `lise` и wheel ядра не меняются.
- `tests/test_architecture_boundaries.py` сканирует импорты через AST:
  `src/lise` не импортирует ни один `packages/*`; пакеты могут импортировать
  `lise`, но не друг друга; `loom` запрещён всем; сторонние библиотеки — никому.
  Правило проверяется на реальном дереве и на синтетической фикстуре нарушения.

### lise.packs
~~~python
FORMAT_VERSION = "lise.pack/3"       # читаются и lise.pack/2

@dataclass(frozen=True)
class PackManifest:
    format_version: str
    domain: str
    counts: Mapping[str, int]          # kind -> N, плюс links/topics/artifacts/feedback
    licenses: Mapping[str, int]
    merkle_sha256: str
    created_at: str

@dataclass(frozen=True)
class PackVerification:
    manifest: PackManifest
    valid: bool
    problems: tuple[str, ...]
    def raise_if_invalid(self) -> PackManifest: ...

@dataclass(frozen=True)
class PackImportReport:
    imported: Mapping[str, int]
    skipped: Mapping[str, int]
    links: int
    artifacts: int
    facts: int                       # ревизии session_facts
    quotes_checked: int
    merkle_sha256: str
    feedback: int = 0                # вставленные вердикты (v3)

export_pack(store: LiseStore, out_path: Path, *, topic_id=None, session_id=None,
            artifact_store: ArtifactStore | None = None) -> PackManifest
verify_pack(pack_path: Path, *, artifact_store: ArtifactStore | None = None,
            require_artifacts: bool = False) -> PackVerification
import_pack(store: LiseStore, pack_path: Path, *, artifact_store: ArtifactStore | None = None,
            verify_quotes: bool = True, run_id: str | None = None) -> PackImportReport
~~~
- Архив — `tar.gz` с членами `manifest.json`, `entities.jsonl`, `links.jsonl`,
  `topics.jsonl`, `session_facts.jsonl`, `feedback.jsonl` (с v3) и
  `artifacts/<sha256>.txt`. JSONL
  канонический: строки сортированы по id, ключи отсортированы, пробелов нет.
  Архив читается потоково (`r|gz`) с лимитами: ≤ 10 000 членов, 64 MiB на
  член, 512 MiB суммарно; повтор имени, абсолютный путь, `..`, симлинк или
  не-файл отвергаются до чтения тела.
- `merkle_sha256` — корень бинарного дерева над листьями
  `sha256(path + "\n" + sha256(content))`, листья отсортированы по имени.
  `manifest.json` в дерево не входит, поэтому корень детерминирован и не
  зависит от timestamp'ов tar.
- Полный текст статьи попадает в архив **только** при `allowed_use == "open"`;
  `licenses` в манифесте считает лицензии бумаг в scope; `verify_pack`
  сверяет `counts`/`licenses`/`domain` манифеста с содержимым архива.
  `verify_pack(..., require_artifacts=True)` отвергает бумагу с
  `artifact_sha256`, текст которой не приложен и не найден в `artifact_store`.
- `import_pack` проверяет архив (меркл, payload'ы, ссылки, цитаты по
  `check_quote` и `artifact_sha256`) **до** первой записи и пишет всё одной
  транзакцией; при ошибке БД остаётся пустой. Тот же пакет импортируется
  идемпотентно: существующие id попадают в `skipped`, а не перезаписываются.
  Совпадение `dedupe_key` с другой строкой — отказ, а не тихое слияние;
  тот же id с другим payload или другой привязкой (`topic_id`/`session_id`),
  та же версия связи с другим содержанием, конфликтующая тема (id совпал,
  domain/заголовок нет) и конфликтующая ревизия `session_facts` — тоже отказ.
- Scope-экспорт замыкает ссылки: в пак попадают бумаги, на которые ссылаются
  экспортированные claim'ы/контексты, и все темы, которыми помечены его
  строки, — иначе импорт терял бы `published_day` и
  `claim_index.domain`.
- `session_facts` переносятся целиком (для scope — сессии его сущностей и
  сессии, последний topic-факт которых указывает на тему), поэтому
  принадлежность теме, заданная через сессию, а не через `topic_id`,
  восстанавливается после импорта.
- `artifact_store` вызывающего меняется только после успешного коммита: отказ
  оставляет и БД, и артефакт-стор нетронутыми.
- При `verify_quotes=True` цитата claim'а/контекста обязана лежать на артефакте;
  если артефакта нет ни в паке, ни в `artifact_store`, импорт отказывает.
  `verify_quotes=False` переносит записи без проверки цитат.

CLI:
~~~text
lise pack export --db DB --out PATH [--topic T] [--session S] [--artifacts DIR]
lise pack verify PACK [--artifacts DIR] [--require-artifacts]
lise pack import --db DB PACK [--artifacts DIR] [--no-verify-quotes]
lise pack build --domain NAME --lake DB --query TEXT --limit N --out PATH
                [--ontology DB] [--artifacts DIR] [--license-allow LIST] [--json]
lise pack fetch NAME [--out DIR] [--base-url URL] [--checksums URL] [--sha256 HEX]
~~~
pack build по умолчанию разрешает только cc0,cc-by,cc-by-sa; --license-allow
задаёт список через запятую; --json печатает отчёт selected, written_papers,
written_artifacts, skipped, sha256, out. --artifacts — каталог
<slug(work_id)>.txt; --ontology добавляет синонимы по curie.
pack fetch по умолчанию берёт --base-url
https://github.com/wevelostdancin/lise/releases/latest/download, --out —
текущий каталог, --checksums — <base-url>/SHA256SUMS; --sha256 заменяет
проверку по файлу сумм. Обе команды работают с file:// офлайн.
`pack verify` возвращает 0 для целого пака, 1 — для повреждённого (проблемы в
stderr); структурно нечитаемый архив и невалидный манифест — `ValidationError`.

### lise.packbuild

~~~python
DEFAULT_BASE_URL = "https://github.com/wevelostdancin/lise/releases/latest/download"
DEFAULT_LICENSE_ALLOW: tuple[str, ...] = ("cc0", "cc-by", "cc-by-sa")

@dataclass(frozen=True)
class BuildReport:
    selected: int; written_papers: int; written_artifacts: int
    skipped: Mapping[str, int]; sha256: str; out: str
    def as_dict(self) -> dict[str, Any]: ...

@dataclass(frozen=True)
class FetchReport:
    name: str; path: Path; sha256: str; bytes: int
    def as_dict(self) -> dict[str, Any]: ...

def license_family(text: str | None) -> str: ...
def build_pack(*, domain: str, lake: Path, query: str, limit: int, out: Path,
               ontology: Path | None = None, artifacts_dir: Path | None = None,
               license_allow: Any = DEFAULT_LICENSE_ALLOW) -> BuildReport: ...
def fetch_pack(name: str, *, out_dir: Path | None = None,
               base_url: str = DEFAULT_BASE_URL, checksums_url: str | None = None,
               sha256: str | None = None) -> FetchReport: ...
~~~
- `license_family` распознаёт только явные маркеры: токены cc0/cc-by/cc-by-sa
  (и их версии) по границам слов, URL creativecommons.org/licenses/... и фразу
  `public domain` целиком. Голое `by`/`nc`/`nd` в прозе — не лицензия;
  всё неопознанное даёт `unknown` и не проходит allowlist.
  `allowed_use="open"` выставляется только после строгой классификации.
- `build_pack` читает lake в `mode=ro`, отбирает кандидатов по всем терминам
  запроса (+ синонимы онтологии по curie), считает отказы с причинами
  `not_open_access`, `license_not_allowed`, `no_identifier`, `bad_year`,
  `invalid_payload`. Инвариант:
  `selected == written_papers + sum(skipped.values())`. Claim'ы не создаются.
  `entities.jsonl` сортируется по `id`; архив байт-в-байт воспроизводим.
  Артефакты — `<slug(work_id)>.txt`, лимиты в байтах заимствованы у
  `lise.packs` (64 МиБ на член, 512 МиБ суммарно).
- `fetch_pack` допускает только схемы `https`/`file`, сверяет sha256 через
  `hmac.compare_digest` и ставит проверенные байты атомарно через `mkstemp` +
  `os.replace`; предсказуемый `.partial` не используется. SHA256SUMS: ровно
  два поля, точное имя; дубликат имени и `..` — отказ. `--sha256` заменяет
  файл сумм.

### packages/lise-ontology
~~~python
SCHEMA_VERSION = 1                      # версия файла ontology.db; contract:schema-other: lise-ontology

@dataclass(frozen=True)
class BuildReport:
    path: Path; terms: int; curies: int
    ontologies: tuple[str, ...]; sources: tuple[str, ...]

@dataclass(frozen=True)
class GroundingResult:
    status: Literal["matched", "ambiguous", "unmatched"]
    curie: str | None
    label: str
    ontology: str
    candidates: tuple[str, ...]
    entity_type: str = ""              # тип matched-термина из онтологии

@dataclass(frozen=True)
class GroundingBatchReport:
    checked: int; matched: int; ambiguous: int; unmatched: int
    resolved: Mapping[str, str]          # node_id -> curie

build_ontology(sources: Sequence[Path], out_path: Path) -> BuildReport
OntologyGrounder(db_path).ground(name, *, entity_type=None, organism_hint=None,
                                 local_abbrevs=None) -> GroundingResult
OntologyGrounder.ground_corpus(store, *, topic_id=None, run_id=None) -> GroundingBatchReport
~~~
- Источники сборки — локальные JSON (`{"terms": [...]}`), TSV с заголовком
  `curie/label/synonyms/entity_type/organism/ontology` (синонимы через `;`) и
  OBO (`[Term]`, `synonym:`, `is_obsolete: true` пропускается). Сети нет ни в
  сборке, ни в `ground()`.
- Индекс: `ontology_terms(form, curie, label, ontology, entity_type, organism,
  synonym)` с индексами по `form` и `curie`; `form` — `lise.matching.match_form`.
  База открывается read-only; версия файла сверяется с `SCHEMA_VERSION`.
- `ground()` возвращает `matched` только при единственном CURIE после
  фильтрации по `entity_type`/`organism_hint`; два и более кандидатов —
  `ambiguous` с `curie=None` и отсортированными `candidates`; пусто —
  `unmatched`. Правила «молча выбрать первый» в коде нет.
- `local_abbrevs` (сокращения статьи) раскрываются до запроса; исходное
  написание пробуется вторым.
- `ground_corpus` проходит `entity`-узлы scope, пишет `curie` только для
  однозначно разрешённых и не перезаписывает уже заданный CURIE. При заданном
  `run_id` выборка ограничивается значениями фасетов system/intervention/outcome
  claim'ов этого рана; без `run_id` поведение прежнее (весь scope).
  `GroundingResult.entity_type` заполняется из строки онтологии только при
  `matched`.

### lise_swarm.grounding (Заход 11.A)

```python
@dataclass(frozen=True)
class EntityReport:
    entities: int; mentions: int; skipped: int

async def attach_run_entities(store, grounder, *, run_id: str, session_id: str,
                              paper_ids: Sequence[str],
                              committer: SingleWriterCommitter,
                              topic_id: str | None = None,
                              limit: int = 200) -> EntityReport
```

- уникальные значения фасетов `system`/`intervention`/`outcome` claim'ов пула
  проходят `grounder.ground`; узел `EntityNode(type=result.entity_type or
  "concept", label=value, curie=result.curie, source="ontology")` пишется
  через `committer.submit(attach_entity, ...)`, только если `status` равен
  `matched`. `ambiguous`/`unmatched` увеличивают `skipped` и не создают узлов;
- после узлов `committer.submit(extract_mentions, store, MentionScope(...),
  run_id=run_id)` считает новые рёбра. `attach_entity` и `extract_mentions`
  идемпотентны: второй прогон даёт 0 новых узлов и 0 новых рёбер.

CLI:
~~~text
lise-ontology build SOURCE... --out ontology.db [--json]
lise-ontology ground --db ontology.db NAME [--entity-type T] [--organism O]
                    [--abbrev SHORT=LONG] [--json]
~~~

## Озеро литературы lise-lake (Заход 3)

Пакет `packages/lise-lake` — локальный каталог литературы и детерминированные
нормализаторы небазовых источников. Сети нет: всё строится из снапшотов,
которые уже лежат на диске.

### LakeStore
```python
SCHEMA_VERSION = 1  # contract:schema-other: lise-lake

class LakeStore:
    def __init__(self, path: str | Path) -> None
    def upsert_works(self, rows: Iterable[Mapping[str, Any]]) -> int
    def add_citations(self, pairs: Iterable[tuple[str, str]]) -> int      # citing -> cited
    def upsert_vectors(self, rows: Iterable[tuple[str, Sequence[float]]]) -> int
    def search_lexical(self, query, *, limit=50, year_from=None, year_to=None) -> list[tuple[str, float]]
    def search_terms(self, terms, *, require_all=True, limit=50, year_from=None, year_to=None) -> list[tuple[str, float]]
    def ancestors_of(self, work_ids, *, limit=100) -> list[tuple[str, int]]
    def descendants_of(self, work_ids, *, limit=100) -> list[tuple[str, int]]
    def get_many(self, work_ids) -> dict[str, dict[str, Any]]
    def find_work_id(self, *, doi=None, pmid=None, pmcid=None, arxiv_id=None) -> str | None
    def vectors(self) -> dict[str, WorkVector]
    def dense_items(self, dims: int) -> list[tuple[int, str]]
    def add_alias(self, alias: str, work_id: str) -> None
    def resolve_alias(self, alias: str) -> str | None
    def buffer_citations(self, pairs) -> int
    def resolve_buffered_citations(self) -> tuple[int, int]   # (inserted, unresolved)
    def counts(self) -> dict[str, int]
```
- Таблицы: `works` (идентификаторы, title, abstract, year, published_day, is_oa,
  license, is_retracted, best_quartile_rank, cited_by_count, oa_body_uri),
  `works_fts` (FTS5, porter+unicode61), `citations(citing_id, cited_id)` с
  двусторонними индексами, `work_vectors(work_id, dims, bits)`.
- `upsert_works` сливает записи: пустое поле не стирает сохранённое, `is_oa`/
  `is_retracted`/`cited_by_count` монотонно растут; идентификаторы служат
  склейкой (`find_work_id`), поэтому OpenAlex- и PubMed-строки об одной статье
  дают одну работу.
- `add_citations` отказывает `ValidationError`, если конец ребра неизвестен.
- `upsert_vectors` принимает готовые dense-эмбеддинги и квантует их в знак
  (бит на измерение). Модель эмбеддингов в пакет не входит: правилом проекта
  запрещены runtime-зависимости (ONNX Runtime из спеки §6.1 не подключается),
  поэтому вектор считает внешний инструмент, а пакет хранит и ищет биты.
- `ancestors_of`/`descendants_of` — один индексный запрос с подсчётом
  совместных цитирований.

### Загрузчики снапшотов
```python
class IngestReport:  # works, citations, vectors, unknown_references, skipped
def ingest_openalex(path, store, *, batch=2000) -> IngestReport
def ingest_pubmed_xml(path, store, *, batch=2000) -> IngestReport
def ingest_pmc_inventory(path, store) -> IngestReport
def ingest_arxiv(path, store) -> IngestReport
def ingest_vectors(path, store, *, batch=2000) -> IngestReport
```
Потоковое чтение (JSONL построчно, PubMed XML через `iterparse` с очисткой
корня, PMC — CSV по строкам); повторная загрузка идемпотентна; неизвестные
цитируемые работы считаются в `unknown_references`, а не отвергают весь
снапшот. Ссылки не копятся в памяти: `ingest_openalex` складывает их в
таблицу `pending_citations` и разрешает после прохода, когда известны все
работы и alias'ы; дубликат идентификатора внутри одного батча склеивается в
одну работу.

### LakeRetriever
```python
RRF_K = 60

@dataclass(frozen=True)
class CandidateWork:
    work_id: str; identifiers: Mapping[str, str]; title: str; abstract: str
    year: int | None; published_day: str; is_oa: bool; license: str
    is_retracted: bool; cited_by_count: int; best_quartile_rank: str
    oa_body_uri: str; retrieval_sources: tuple[str, ...]; rrf_score: float

@dataclass(frozen=True)
class LakeRetrievalResult:
    candidates: tuple[CandidateWork, ...]
    excluded_retracted: tuple[CandidateWork, ...]
    stats: Mapping[str, int]

LakeRetriever(store, *, grounder: OntologyGrounder | None = None)
.search(query, *, limit=2000, year_from=None, year_to=None, snowball_hops=1,
        query_vector: Sequence[float] | None = None) -> LakeRetrievalResult
```
- BM25 (FTS5) с OR-расширением: каждый токен запроса прогоняется через
  `OntologyGrounder.ground`, совпавший термин добавляет токены своей метки.
- Dense — бинарный индекс: Хэмминг по знакам, `heapq.nsmallest` на весь индекс;
  без `query_vector` плотное ранжирование пропускается.
- Co-citation snowball: top-20 семян из BM25 и dense, 1 hop назад и вперёд с
  подсчётом совместных цитирований.
- Слияние — RRF(k=60); веса: `bm25` 1.0, `dense` 1.0, `snowball` 0.5, чтобы
  графовый кандидат не обгонял прямой лексический хит при равном ранге.
- Отозванные работы (`is_retracted`) никогда не попадают в `candidates`: они
  уходят в `excluded_retracted` и считаются в `stats["excluded_retracted"]`.
- Год фильтруется после слияния, поэтому фильтр действует на все три источника.

### Нормализаторы (OffsetMap)
```python
StructuredTableNormalizer().normalize_jats_tables(xml_bytes) -> ParsedFullText
ArxivLatexParser().parse_archive(tar_gz_bytes) -> ParsedFullText
PdfExternalAdapter().from_grobid_tei(tei_bytes) -> ParsedFullText
PdfExternalAdapter().from_docling_json(json_bytes) -> ParsedFullText
verify_offset_map(raw: bytes, parsed: ParsedFullText) -> None
```
- `lise.ingest.offsets.NORMALIZERS` расширен совместимо: `lise.jats/1` (дефолт)
  плюс `lise.tables/1`, `lise.latex/1`, `lise.external/1`; неизвестное имя
  по-прежнему отвергается `OffsetMap.from_json`.
- Таблицы: одна самодостаточная строка на строку данных
  (`[Table 2] Group: KD | Day: 21 | Volume: 140 ± 22 mm3`), точные `Run` на
  значения ячеек и `Block` на таблицу.
- LaTeX: `.tex`-члены архива в порядке имён, комментарии и команды вычищаются
  детерминированно; `raw` карты — конкатенация декодированных `.tex`.
- Внешний PDF: GROBID TEI и Docling JSON превращаются в абзацные блоки; OCR в
  пакет не входит.
- `verify_offset_map` сверяет оба дайджеста, порядок и непересечение
  спанов и каждый `exact`-run: сдвиг на 1 байт отвергается, если сдвинутые
  байты отличаются; сдвиг в позицию с идентичным содержимым неотличим по
  содержимому — карта фиксирует позицию, а не identity байтов.

### Ворота Захода 3
`bench/platform/lake_bench.py` на 100 000 работ (BM25 + dense + snowball + RRF,
5 тёплых прогонов): медиана **36.5 мс**; холодный первый запрос **121.2 мс**;
широкий запрос на 300 терминов **196.0 мс**; бюджет 200 мс проверяется по
максимуму из трёх.

## Стигмергический рой lise-swarm (Заход 4)

Пакет `packages/lise-swarm` — движок исследовательского прогона над корпусом
`lise`. Он не общается свободным текстом: волны читают и пишут типизированные
строки одного корпуса, а результат прогона фиксируется манифестом.

### Модели и события
```python
@dataclass(frozen=True)
class ResearchQuery:
    question: str; domain: str = "biomed"
    year_from: int | None = None; year_to: int | None = None
    max_abstracts: int = 300; max_fulltexts: int = 40; token_budget: int = 500_000

EVENT_STAGES = ("wave_0_pool", "wave_1_abstract_map", "wave_2_deep_delta", "completed")

@dataclass(frozen=True)
class SwarmEvent:
    stage: str; message: str; run_id: str = ""; counters: Mapping[str, int] = ...

@dataclass(frozen=True)
class ResearchPlan: question, domain, year_from/to, terms, entities,
                     inclusion, exclusion, max_abstracts, max_fulltexts, token_budget

@dataclass(frozen=True)
class VerdictProof:
    a_citation: str; b_citation: str; verdict: str
    axes: Mapping[str, str]; chain: tuple[tuple[str, str, str], ...]
    evidence_tiers: tuple[str, ...]

@dataclass(frozen=True)
class ResearchResult:
    run_id; plan; prisma_summary; delta_matrix; verdict_proofs
    study_contexts; falsification; spend_summary; manifest_sha256
    entities: int = 0; mentions: int = 0; entities_skipped: int = 0
```
`run_id` — дайджест входов плана; перед первой волной он **резервируется**
одной транзакцией (`swarm_run_reservations`), поэтому упавший прогон не
переиспользует id, а два параллельных запуска одного вопроса получают разные
id (`base`, `base-2`). `replay` каждого id детерминированно восстанавливает
именно его результат: манифест проверяется по `manifest_sha256`, экстрактор не
вызывается.

### SingleWriterCommitter и SpendLedger
```python
class SingleWriterCommitter:          # один воркер, asyncio.Queue
    async def submit(self, fn, *args, **kwargs) -> T
    async def flush(self) -> None
    async def close(self) -> None

class SpendLedger:
    def record_call(self, *, prompt_tokens: int, completion_tokens: int) -> None
    def record_resume(self, papers: int = 1) -> None
    def record_rejections(self, count: int) -> None
    def summary(self) -> SpendSummary
```
`SpendSummary.rejected_claims` считает **только** claim'ы. Отказанные
рукава живут отдельно в `SpendSummary.refused_arms` и
`HarvestReport.arms_refused`; `HarvestReport.claims_rejected` — тоже только
claim'ы, а `HarvestReport.rejected` остаётся вычисляемым свойством
(`claims_rejected + arms_refused`) для обратной совместимости. В контракте
батча также есть `normalized_facets`; `dropped_response_keys` живёт у
`HarvestReport` (не у батча). У `HarvestReport` есть парные счётчики формы: `normalized_facets` (принятые
плоские claim'ы) и `flat_shape_claims` (все плоские claim'ы, принятые и
отвергнутые). В манифест рана пишутся `entities`, `mentions`,
`entities_skipped`.

Все записи волн проходят через коммиттер: сто параллельных корутин не дают
`database is locked` (стресс-тест). Исключения коммиттера доставляются
вызывающему, а не теряются в воркере.

### PRISMA-лог
Таблица `run_selection_log(run_id, paper_id, stage, version, score, reason,
created_at)` создаётся миграцией ядра (v10), `run_id` — FK к `corpus_runs(id)`;
стадии: `pool, excluded_retracted, excluded_year, excluded_covered,
excluded_no_identifier, excluded_no_year, excluded_license,
excluded_no_artifact, excluded_cap, abstract_triage, deep_read, section_zoom`.
Журнал append-only: `UPDATE`/`DELETE` отвергаются триггерами, а повторная
запись того же `(run_id, paper_id, stage)` добавляет строку со следующим
`version`, не перезаписывая прежнюю (ключ PRISMA — `(run_id, paper_id, stage,
version)`). `prisma_summary(store, run_id)` считает каждую пару `(paper,
stage)` один раз — по её последней версии, поэтому задвоения нет. Ни одна
исключённая статья не исчезает без причины: статьи за пределами
`max_abstracts`/`max_fulltexts` и пропущенные по бюджету получают
`excluded_cap`, а стадии `abstract_triage`/`deep_read` пишутся только тем,
кого экстрактор действительно прочитал. `section_zoom`-кандидаты
ограничены `max_fulltexts`; каждый прочитанный блок — новая версия решения.

### Planner и Tier0
```python
QueryPlanner().build(query, *, grounder=None) -> ResearchPlan
Tier0Selector(corpus).split(paper_ids, *, domain="biomed", year_from=None,
    year_to=None, zoom_terms=(), zoom_limit=20) -> PoolSplit
```
План детерминирован: токены вопроса без стоп-слов, сущности через
`OntologyGrounder`, критерии включения/исключения из `DomainPack`. Tier0 одним
запросом `coverage_of_many` делит пул на covered / abstract-only / fresh,
отсеивает ретракции и годы с записью причин и ищет `section_zoom`-кандидатов
через `search_paper_blocks`.

### Волны
- `Tier1AbstractHarvester`: параллельные вызовы экстрактора по абстрактам
  (`abstract_triage`), `evidence_tier="abstract"`, `domain=` домен плана.
- `Tier2FullTextHarvester`: полный текст, `domain=` домен плана,
  `include_contexts=True`; сначала пишутся рукава `StudyContext` (уникальные
  имена), затем claims с уже известным `context_id` и ребром `in_context`
  (`canonical_fulltext`).
- `Tier3ZoomInExtractor`: один блок ≤ 1 500 символов, смещения пересчитываются
  через `ExtractionPrompt.source_offsets`, `evidence_tier="table"` для таблиц,
  `section_zoom` в покрытии.
Деление пула по длине артефакта: артефакт длиннее `ABSTRACT_MAX_CHARS`
(4 000) идёт в глубокое чтение, короче — в абстракты. Это **эвристика**, а не
свойство статьи: короткий настоящий полный текст будет помечен уровнем
`abstract`. Статья с `abstract_triage` и длинным артефактом повышается до
глубокого чтения на следующем прогоне; статья с каноническим чтением не
перечитывается. Бюджет `token_budget` считается по сумме prompt+completion и
проверяется перед каждым вызовом (параллельные вызовы могут превысить его на
уже запущенные); отклонённые claim'ы цитат считаются в
`spend_summary.rejected_claims`.

### Движок и CLI
```python
ResearchSwarm(store, artifacts, *, extractor=None, retriever=None,
              grounder=None, falsifier=None, session_id="swarm", topic_id=None,
              llm_config: LlmConfig | None = None)
.run(query, *, on_event=None, paper_ids=None) -> Awaitable[ResearchResult]
.verify_run(run_id) -> dict[str, Any]
.replay(run_id) -> ResearchResult
```
`run` без экстрактора выполняет оффлайн-часть (план, пул, PRISMA, манифест) —
это Контур А. Манифест (`lise.swarm/2`) хранится в `corpus_runs` и в
`ArtifactStore`. `verify_manifest(payload, run_id, store=None)` сверяет подпись
и, для /2, `decisions_sha256` с журналом;legacy `lise.swarm/1` читается и
помечается `pinned=False`.

### Replay semantics
- **audit replay** — проверка, что записанный вывод следует из записанных
  решений и сохранённых ответов модели. Это то, что Lise гарантирует: модель
  не вызывается, сверяются `decisions_sha256`, `call_digest` и подпись манифеста.
- **re-execution** — повторный вызов модели. Lise его НЕ обещает и не проверяет:
  провайдеры меняют модель под тем же именем, сэмплирование недетерминировано.
Формулировка «replay воспроизводит прогон» не используется.

### Манифест /2 и честные метаданные (13.B)
- `call_context = {model, provider, prompt_version, seed, temperature,
  system_fingerprint, decisions_count, decisions_sha256}`. Значения берутся из
  `LlmConfig` клиента и промпта; неизвестное остаётся пустым, а не выдуманным.
  `spend_usd` из `SpendLedger` равен 0, пока нет таблицы цен.
- `decisions_sha256` — sha256 канонической JSON-строки всех решений прогона в
  порядке `seq`; подмена любой строки ломает `verify_manifest` и audit replay.
- Запись решений в рое: одна строка `stage="extract"` на успешный вызов с
  `call_digest` из `lise.llm.call_digest`, `response_digest`, моделью,
  `system_fingerprint`, `cached` и токенами; по строке на отвергнутый claim с
  `action="rejected"` и кодом из `RejectedClaim.reason`. PRISMA-стадии не
  дублируются.
- `GET /api/runs/{run_id}/decisions?stage=...` — журнал одного рана; неизвестный
  `run_id` даёт 404.
- `ResearchResult.pinned` отражает тип манифеста: `False` для /1, `True` для /2.

```text
lise-swarm plan --question Q [--domain D] [--year-from Y] [--year-to Y]
lise-swarm run --db DB [--lake LAKE] [--artifacts DIR] --question Q
lise-swarm replay --db DB --run-id RUN
```

### Ворота Захода 4 (измерено)
- Контур А: `1495 passed`; стресс-тест коммиттера 100/100 без блокировок, сериализация
  доказана пиком одновременных задач = 1; отмена submit не убивает писателя.
- «Никогда не ходить дважды»: повторный прогон по смежному вопросу над тем же
  пулом — 0 вызовов экстрактора, `resumed_papers` учитывает пропущенное.
- Zoom-In: факт из таблицы, отсутствующий в каноническом наборе, найден через
  `paper_blocks_fts`, смещения валидны, `citecheck` без проблем.
- Оффлайн human_sr_v1: pool recall 7/7 для статей с текстом (8 кандидатов),
  7/12 по всем строкам; `replay_matches=true`, отчёт —
  docs/reports/2026-12-06-z4-swarm-human-sr.md.

## Согласованность швов и промпт v2 (Заход 7)

Заход 7 закрывает пять межслойных дефектов, найденных после Захода 6, и делает
экстрактор доменно-осознанным. Новых runtime-зависимостей нет; схема БД не
менялась (`SCHEMA_VERSION = 8`).

### Промпт v2: `domain` и `include_contexts`

`build_extraction_prompt(..., domain="biomed", include_contexts=False)`
сохраняет **побайтово** исторический промпт: тот же
`EXTRACTION_SYSTEM_PROMPT`, `PROMPT_VERSION = "8b69546a1417"` и
`SCHEMA_SHA256 = "81c2cbbbbbec"`. Это проверяется тестом и оффлайн-воротами
`bench/platform/live_extract_v2.py --offline-verify`.

При `include_contexts=True` или `domain != "biomed"` промпт собирается из
`get_domain_pack(domain)`:

- закрытые словари `study_types` и `outcome_classes` берутся из пакета,
  `extraction_guidance` пакета печатается отдельной строкой;
- фасеты перечисляются полным `PROMPT_V2_FACET_KEYS = FACET_KEYS` (включая
  `dosage`); `dosage` и опциональное поле claim'а `effect_metric` описаны
  явно;
- при `include_contexts=True` промпт просит массив `contexts` (локальное имя
  рукава, system, study_type, intervention, comparator, dosage_regime,
  assay_method, sample_size, locator, дословная quote, pitfalls) и поле
  `"context": "arm_1"` у claim'а;
- `prompt_version` и `schema_sha256` — sha256 от шаблона **вместе с
  каноническим пакетом** (id, version, отсортированные словари, guidance,
  `include_contexts`), поэтому правка JSON-пакета — видимая смена версии
  промпта, а не тихий дрейф. Версии для текущих пакетов: biomed+contexts
  `753736e4392a`, molecular_biology+contexts `867a7ad5c841`,
  chemistry_materials+contexts `237b5f2c4ee8`,
  general_science+contexts `1d305f5b4dfb`.

### Привязка `Claim ↔ StudyContext`

`compile_extract_batch(..., context_ids: Mapping[str, str] | None)`:

- claim с полем `context` получает `context_id` из отображения
  `имя рукава -> id уже записанного StudyContext`; поле `context` в payload
  не попадает;
- **неизвестное имя рукава — `RejectedClaim`**, а не тихий `None`: claim,
  считавший, что прочитан в рукаве 2, не должен сравниваться с условиями всей
  статьи;
- claim с `context`, когда промпт контекстов не просил (`include_contexts
  is False`), — тоже `RejectedClaim`;
- `effect_metric` принимается строкой (не строка — `RejectedClaim`) и
  сохраняется в payload; ограничение длины — `MAX_EFFECT_METRIC_CHARS`.

`lise_swarm.harvesting.compile_contexts` отказывает пустое и повторяющееся имя
рукава (`ValidationError`): отображение «последний победил» привязало бы claim
к чужим условиям. `Tier2FullTextHarvester` пишет рукава **до** claim'ов.

`compile_contexts_salvaging(prompt, raw) -> tuple[list[StudyContext], tuple[str, ...], tuple[str, ...]]`
— форма, которой пользуется волна: **плохой рукав стоит рукава, а не статьи.**
- третий элемент кортежа — имена отбракованных рукавов. Харвестер считает
  `refused_arm_claim_refs` (claim'ы, назвавшие эти рукава) и пишет аудит с
  причиной `unknown context arm 'X'`; `context_id = None` не присваивается:
  провенанс не ослабляется;
- `claims_from_response(prompt, raw, *, evidence_tier, session_id, ...)`
  возвращает `(claims, claims_rejected, dropped_response_keys, normalized_facets)`.
  `normalized_facets` — сколько принятых claim'ов было собрано из плоской
  формы; `HarvestReport.flat_shape_claims` — сколько claim'ов пришли плоскими
  всего (принятые и отвергнутые), чтобы форма ответа оставалась наблюдаемой.
  Верхние ключи ответа не роняют волну: всё вне `claims`/`contexts` (по
  запросу промпта) попадает в `dropped_response_keys` и аудит
  `dropped_response_keys`, а не срезается молча и не превращается в фатальную
  ошибку. Один лишний ключ провайдера не имеет права стоить всего прогона;
  форма ответа остаётся наблюдаемой через `flat_shape_claims`.
- `bench/platform/live_extract_v2.py --replay-receipts` пересчитывает пять
  закоммиченных квитанций офлайн; `--assert-baseline` требует принятых
  `{1:113, 2:109, 3:126, 4:120, 5:131}` (сумма 599), `claims_rejected=47`,
  `arms_refused=5`, `normalized_facets=154`, `flat_shape_claims=167` и
  раскладку причин `{comparator:16, context-facet:1, long:10, quote:10,
  arm:10}`; сумма причин равна `claims_rejected`. Сводка квитанций — формат
  `lise.extract-v2.summary/2`; прежняя сохраняется как `summary-v1.json`.
Рукав с недословной цитатой или повторяющимся именем отбрасывается и называется
в возвращённых причинах; его claim'ы потом отвергает компилятор как неизвестный
рукав, а claim'ы без рукава остаются доказательством. Отказы рукавов прибавляются
к `HarvestReport.rejected` и к `spend_summary.rejected_claims`.

### Границы рана в `ResearchSwarm`

- `delta_matrix` рана содержит только пары, оба claim'а которых лежат в пуле
  статей этого рана. Сам скан остаётся корпусным (пара считается по корпусу),
  но результат рана — его пул: вторая тема в той же SQLite-базе не появляется
  ни в матрице, ни в вебе.
- пул кандидатов фальсификатора ограничен теми же статьями
  (`falsify(..., paper_ids=pool)`).

### Веб-чтение: четыре уровня доказательности

- `lise_web.views._claim_ref` принимает все `EVIDENCE_TIERS`
  (`full_text | table | supplement | abstract`); факт из таблицы или
  сапплемента — доказательство, а не `409 Conflict`.
- фильтр «только глубокие доказательства» (`?evidence=full_text`) оставляет
  `{"full_text", "table", "supplement"}`; счётчики `tiers` в ответе
  `/matrix` содержат все четыре ключа.
- `matrix_view` передаёт `services.grounder` в `build_verdict_proofs`;
  `WebServices.grounder` — необязательное поле (по умолчанию `None`), так что
  демо-стенд без онтологии работает как раньше, а сервер с онтологией отдаёт шаг
  `curie:` в `proof.chain`.

### `lise_ontology`: чтение из нескольких потоков

`connect_ontology` открывает индекс с `check_same_thread=False`. Один
`OntologyGrounder` совместно используется потоком веб-обработчика (FastAPI
запускает синхронные хендлеры в threadpool) и `asyncio.to_thread` в рое;
доступ остаётся read-only. Тест — в `packages/lise-ontology/tests/test_grounder.py`.

### `bench/audit`: без `/tmp/lise-real`

`bench/audit/conftest.py` собирает корпуса аудита офлайн из закоммиченных
байтов через `bench.corpora.loader.ensure_corpus`; `pytest bench/audit -q`
проходит при отсутствующем `/tmp/lise-real` и без сети.

---

## Живой контур: мост озера, эмбеддер и боевой CLI (Заход 8)

Заход 8 замыкает продуктовый контур: рой стартует над **пустой рабочей БД** и
локальным `LakeStore`, сам материализует найденные статьи и работает
через живой OpenAI-совместимый шов. Схема БД не менялась.

### `lise_lake.embedder`
```python
class QueryEmbedder(Protocol):
    dims: int
    def embed_query(self, text: str) -> Sequence[float]: ...

class HashedQueryEmbedder:            # локальный, детерминированный
    def __init__(self, dims: int = 256) -> None: ...

class HttpQueryEmbedder:              # OpenAI-совместимый POST /v1/embeddings
    def __init__(self, base_url: str, model: str, *, api_key: str = "",
                 dims: int = 256, transport: EmbeddingTransport | None = None,
                 timeout: float = 30.0) -> None: ...
```
- `HashedQueryEmbedder` — signed feature hashing по токенам, вектор
  L2-нормирован; это мост по написанию, а не по смыслу (так и записано в
  докстринге). Ноль сети, одинаковый текст — одинаковый вектор.
- `HttpQueryEmbedder` принимает транспорт `(url, headers, body, timeout) -> (status, headers, bytes)`,
  поэтому тестируется без сокета. Ответ без `data[0].embedding` или с
  чужим числом измерений — `ValidationError`; не-200 — `TransportError`.
- `LakeRetriever(store, *, grounder=None, embedder=None)`: при
  вызове `search(query)` без `query_vector` вектор считается
  эмбеддером. Без эмбеддера dense-ранжирование по-прежнему пропускается.

### `lise_swarm.materializer.LakeMaterializer`
```python
@dataclass(frozen=True)
class MaterializeSkipped: work_id: str; reason: str

@dataclass(frozen=True)
class MaterializeReport:
    papers: Mapping[str, str]        # work_id -> paper_id
    created: int; enriched: int; abstracts: int; fulltexts: int
    retracted: tuple[str, ...]
    skipped: tuple[MaterializeSkipped, ...]
    def paper_ids(self) -> tuple[str, ...]: ...

class LakeMaterializer:
    def __init__(self, store, artifacts, *, fulltext_root: Path | None = None,
                 policy: LicensePolicy | None = None,
                 session_id: str = "materializer", run_id: str | None = None) -> None: ...
    def materialize_candidates(self, candidates, *,
                               fulltext_limit: int = 40) -> MaterializeReport: ...
```
Правила:
- отозванный кандидат **не** становится `Paper` — работа уходит в
  `MaterializeReport.retracted` и в `run_selection_log` (стадия
  `excluded_retracted`), claim'ов по ней не появляется;
- лицензия решается `LicensePolicy.decide`; отказ (closed/unknown при
  дефолтной политике) — `skipped` с причиной и стадией
  `excluded_license` в логе, а не тихое исчезновение;
- идентификаторы — только `doi/pmid/pmcid/arxiv` из `CandidateWork`;
  кандидат без них или без года — `skipped` с причиной (год — обязательное
  поле `Paper`); существующая статья находится по идентификатору до записи;
- открытый полный текст читается только при `is_oa` и локальном файле по
  `oa_body_uri` (basename в `fulltext_root` или сам путь): JATS
  (`.xml/.xml.gz`) через `parse_jats_full_text`, LaTeX-архив
  (`.tar.gz/.tgz`) через `ArxivLatexParser`. Текст пишется с
  `artifact_map`, поэтому `paper_blocks_fts` индексируется; непарсящийся
  файл — не полный текст, остаётся абстракт;
- иначе абстракт озера пишется как артефакт (уровень `abstract` волны 1);
  без текста вообще `Paper` создаётся без артефакта и будет исключена
  волной как `excluded_no_artifact`;
- уже прикреплённый полный текст **не** перезаписывается абстрактом
  (`attach_paper` хранит первый артефакт), повторный проход пишет ноль
  строк и возвращает те же paper id.

### `ResearchSwarm`: пул из озера и память секций
- конструктор получает `fulltext_root: Path | None = None`;
- `_resolve_pool` стал асинхронным и идёт через
  `SingleWriterCommitter`: сначала статьи, уже известные корпусу, затем
  материализация неизвестных кандидатов **в порядке выдачи озера**. Порядок пула
  детерминирован, отозванные/отклонённые лицензией работы попадают в
  `run_selection_log` без `Claim`;
- `Tier0Selector.split` больше не предлагает пару `(paper, locator)`,
  у которой уже есть запись `section_zoom` в `paper_coverage`:
  прочитанный блок — это память, как и прочитанная статья;
- `Tier3ZoomInExtractor` ставит `evidence_tier="table"` для любого
  блока, чей kind начинается с `table` (ячейка JATS индексируется как
  `table-row`; раньше она молча становилась `full_text`).

### Боевой CLI `lise-swarm run`
```text
lise-swarm run --db DB [--lake LAKE] [--artifacts DIR] --question Q
  [--ontology ONTOLOGY_DB] [--fulltext-root DIR]
  [--model MODEL] [--base-url URL] [--api-key-env ENV] [--llm-cache PATH]
  [--reasoning-effort EFFORT] [--timeout SECONDS]
```
- `--model` включает живой `OpenAiCompatibleClient` (он же фальсификатор),
  ключ берётся из `--api-key-env` (по умолчанию `LISE_LLM_API_KEY`);
  без ключа команда отказывает с кодом 2, а не падает трейсбеком;
- `--llm-cache` подключает `LlmCache`; его соединение теперь
  открыто с `check_same_thread=False`, потому что `complete()` вызывается
  из `asyncio.to_thread` и один кэш делят параллельные статьи волны;
- `--ontology` включает `OntologyGrounder` (план получает `CURIE`);
- без `--model` команда остаётся оффлайн-путём (план, пул, PRISMA, манифест).

---
## Прогрессивный UX и итеративный Zoom-In (Заход 10)

### `POST /api/runs/{run_id}/zoom`
```json
{"focus_query": "доза 0.42 мг/кг", "max_blocks": 10}
```
- тело валидируется строго: `focus_query` — 1..500 символов после схлопывания
  пробелов, `max_blocks` — целое 1..20 (по умолчанию 10); иначе 422;
- 404 — неизвестный ран; 409 — ран не завершён или у этого рана уже идёт zoom;
- 202 `{"run_id": ..., "status": "running"}` и фоновая задача:
  `ResearchSwarm.zoom(run_id, focus_query, *, max_blocks, paper_ids=None)` ищет
  через `paper_blocks_fts` только по статьям пула этого рана и только
  блоки без записи `section_zoom` в `paper_coverage`; каждый
  найденный блок читает `Tier3ZoomInExtractor`, пишет claim с уровнем
  `table` (kind начинается с `table`) или `full_text` и отмечает
  `section_zoom` в журнале отбора;
- по завершении реестр эмитит SSE-кадр `wave` со стадией
  `section_zoom` и счётчиками `zoom_claims`; ошибка фоновой задачи —
  кадр `error` с кодом `zoom_failed` (текст исключения не уходит в провод);
- `ResearchSwarm.pool_of(run_id)` и `domain_of(run_id)` читают пул и
  домен из журнала отбора и манифеста; повторный вызов по тому же запросу
  возвращает `blocks=()`, `claims=0` — прочитанный блок это память.

### Клиент
- **Прогрессивный Wave 1:** по кадру `wave_1_abstract_map` клиент сразу грузит
  `/matrix` и показывает предварительную карту с плашкой «Волна 2 читает
  полные тексты» (`data-testid="wave1-partial"`), вместо пустых скелетонов;
  по завершении рана плашка снимается;
- **Уточнение:** панель `zoom-bar` на вкладке матрицы (только для
  завершённого рана) шлёт `focus_query`; после 202 клиент опрашивает
  `/matrix` до изменения числа пар (до ~14 с) — SSE-поток рана к этому
  моменту уже закрыт, поэтому кадр `section_zoom` не может быть единственным
  сигналом;
- **Уровни доказательности:** бейджи всех четырёх уровней в матрице и в
  `Provenance Drawer`; счётчики `/matrix` содержат 4 ключа; фильтр
  «только глубокие» = `full_text | table | supplement`;
- **PRISMA:** этапы локализованы (`excluded_retracted` → «отозвана» и т.д.),
  фильтр «Все / Отсеянные / Включённые», колонка оценки скрывается, если сервер
  не вернул ни одной оценки;
- **BioDB:** длинные CURIE переносятся по `:`/`_` (`overflow-wrap: anywhere`),
  дублирование капса и бейджа в карточках риска убрано, у записи — внешняя
  ссылка (UniProt / RCSB PDB / AlphaFold / Ensembl / ChEMBL), у статьи в
  Drawer — DOI / PMC / PubMed; все внешние ссылки `target="_blank"` и
  `rel="noopener noreferrer"`; кнопка «Скопировать цитату + токен»
  (`data-testid="copy-citation"`) копирует дословную цитату и `citation_token`;
- **Состояние кнопки запуска** во время выполнения называет текущую волну.

Запрещено и не делается: вычислять оффсеты/противоречия на клиенте, смешивать
уровни без бейджа, ходить в сеть по внешним ссылкам в E2E (проверяются `href` и
`rel`).

---
## Память, отмена и экспорт запуска (Заход 11.B)

Сервер перестаёт быть одноразовой сессией: история, старые запуски, отмена,
честный статус зума и живой счётчик токенов переживают рестарт и закрытую
вкладку. Ни цены, ни ETA продукт не показывает.

### Реестр запусков: гидратация и ленивый replay
```python
class RunRegistry:
    async def hydrate(self, limit: int = 200) -> int: ...
    async def cancel(self, record: RunRecord) -> tuple[str, str]: ...
    # ("cancelling" | "finished", "run" | "zoom" | "")
```
- при старте приложения `lifespan` вызывает `hydrate(200)`: читает
  `corpus_runs` (новые сверху, `created_at DESC, rowid DESC`) и строит
  `RunRecord(status="completed", result=None, restored=True)`; пул берётся из
  `run_selection_log` (стадия `pool`), потому что матрица скоупится пулом;
- при гидратации проверяются **формат и дайджест** каждого манифеста (без
  полного replay); несоответствие сразу помечает ран `failed/manifest_mismatch`
  в списке, а не только после открытия. Сам результат поднимается **лениво и
  один раз**: первый `GET /api/runs/{id}` (или
  `/matrix`, `/prisma`, ...) вызывает `ResearchSwarm.replay(run_id)` — тем же
  компилятором и с той же проверкой дайджеста, что и CLI. Несовпадение
  `manifest_sha256` — не успех: ран получает `status="failed"`,
  `error="manifest_mismatch"`, `error_message`; нечитаемый манифест —
  `manifest_unavailable`;
- контент рана с непроверяемым манифестом **не отдаётся**: `/matrix`,
  `/contexts`, `/falsification`, `/prisma`, `/bio`, `/bibtex`, `/pack`
  отвечают **409** с причиной, а объясняет состояние только `summary` (200,
  `status="failed"`). Так испорченный манифест не может отдать матрицу
  просто потому, что сводку ещё не открывали;
- `GET /api/runs` и `GET /api/runs/{id}` работают после рестарта; список и
  открытие старого рана отдают тот же `manifest_sha256` и ту же матрицу, что
  до рестарта. Идентификатор в истории — swarm run id; живой ран доступен и по
  своему web-id, и по swarm-id (реестр хранит алиас `swarm_id → web_id`);
- `summary` дополнен: `restored`, `spend_live`, `zoom_status`,
  `zoom_error`, `warnings`, `error_message`. У восстановленного рана
  `spend_live` стартует с расхода манифеста, чтобы счётчик не показывал ноль
  рядом с `spend`;
- `warnings` — честные состояния, не ошибки: `no_fulltext` (пул непустой, но
  полных текстов не читалось — матрица только по абстрактам);
- `GET /api/runs/{id}/events` для восстановленного рана отдаёт синтетический
  терминальный кадр `done` со своим статусом: поздний клиент не ждёт вечно.

### Отмена: `DELETE /api/runs/{run_id}`
- `running` → `task.cancel()` и `zoom_task.cancel()`, ожидание задачи не дольше
  2 с, затем `status="cancelled"`, `error="cancelled"`, ответ **202**
  `{run_id, status, stopped: "run"}`; уже потраченные токены остаются в
  `spend_live` (манифест у отменённого рана не пишется, поэтому `spend` пуст
  — это названо, а не спрятано);
- `completed`/`cancelled`/`failed` без живых задач → **204**; неизвестный ран → 404;
- завершённый ран с идущим follow-up зумом: отменяется только зум, ответ **202**
  `{run_id, status: "completed", stopped: "zoom"}`, ран остаётся
  `completed`, а зум получает `zoom_status="cancelled"`,
  `zoom_error="zoom_cancelled"` и SSE-кадр `section_zoom` с сообщением
  `follow-up zoom cancelled` — остановленный зум отличим от успешного;
- отмена не начинает новых вызовов модели: отменяется очередной await, а
  текущий HTTP-запрос дописывает свой результат; поток получает терминальный
  кадр `done` со `status="cancelled"`;
- CORS разрешает `DELETE`.

### Живой счётчик токенов
- `SpendLedger(on_call=...)` вызывает колбэк на event loop после каждого
  записанного вызова; `ResearchSwarm.run` превращает его в
  `SwarmEvent("usage", ...)` с **инкрементами** `prompt_tokens`,
  `completion_tokens`, `extractor_calls`;
- реестр суммирует инкременты в `record.counters` и эмитит SSE-кадр
  `event: usage` с накопленными итогами (монотонный, повторяется при реплее
  по `Last-Event-ID`); тот же счётчик отдаётся как `spend_live`;
- последний кадр и `spend_live` совпадают с финальным `spend` манифеста у
  рана без зума; follow-up зум тратит реальные токены после записи манифеста, и
  его вызовы видны только в `spend_live` (манифест иммутабелен);
- `ResearchSwarm.zoom(..., on_event=...)` получил колбэк, чтобы зум тоже
  отдавал usage-кадры;
- у восстановленного рана `spend_live` = расход манифеста + вызовы после
  рестарта (зум): счётчик не теряет дорестартовый расход и не задваивает его;
- `spend` считает **экстракторные** проходы (abstract/fulltext/zoom);
  вызов фальсификатора в него не входит, и это названо, а не подразумевается.

### Экспорт запуска: BibTeX и pack без темы
- `GET /api/runs/{id}/bibtex` → `text/plain`, один `@article` на статью пула
  рана; `GET /api/runs/{id}/pack` → `application/gzip`
  (`filename="<run_id>.lise-pack.tar.gz"`); оба — 409, пока ран выполняется;
- скоуп пака — `lineage.run_id` рана плюс статьи пула: claim соседнего рана
  той же web-сессии не попадает, а статья, чьи claim'ы все отклонены, остаётся
  в библиографии;
- ядро: `export_pack(store, out, *, run_id=None, paper_ids=(), ...)`,
  `export_bibtex(corpus, *, paper_ids=None, ...)`,
  `CorpusStore.page(..., run_id=None)` (фильтр
  `json_extract(payload,'$.lineage.run_id')`); тема для экспорта больше не
  нужна, topic-эндпоинты сохранены;
- `PrismaTab` строит ссылки на run-scoped эндпоинты и виден всегда (в том
  числе у failed-рана: пул, PRISMA-лог и библиография у него есть);
- границы пака названы: рёбра `link` между двумя сущностями скоупа
  отгружаются, даже если писавший их claim принадлежит другому рану, а
  `session_facts` идут по общей web-сессии — у `link` и `session_facts` нет
  поля рана, поэтому run-уровневый фильтр к ним неприменим;
- web-id (`web-…`) — идентификатор сессии, а не БД: после рестарта ран
  открывается по swarm-id из истории, старый web-id даёт 404. Это граница
  названа, а не замаскирована.

### Статус зума и ошибки
- `zoom_status: "idle" | "running" | "failed" | "cancelled"` в summary;
  `running` выставляется **до** ответа 202, ошибка задачи — `failed` +
  `zoom_error="zoom_failed"`, остановленный явно — `cancelled` +
  `zoom_error="zoom_cancelled"`; зум, отменённый вместе с раном, возвращается в
  `idle`;
- клиент опрашивает summary, а не матрицу: `idle` → успех и одна
  перезагрузка read-моделей; `failed` → баннер
  (`data-testid="zoom-error"`) и старая матрица не выдаётся за новую; пять
  подряд `null`-ответов статуса — тоже ошибка, не успех;
- таксономия ошибок провода (код + человеческая подсказка в
  `error_message`, сырой текст исключения — только в лог):
  `missing_key`, `rate_limited`, `upstream_timeout`, `upstream_error`,
  `empty_pool`, `invalid_pipeline`, `missing_source`, `cancelled`,
  `manifest_mismatch`, `manifest_unavailable`, `zoom_failed`,
  `internal_error`; `TransportError` классифицируется по причине
  (401/403 → `missing_key`, 429 → `rate_limited`, сеть/таймаут →
  `upstream_timeout`);
- пустой пул — `EmptyPoolError(ValidationError)` из
  `lise_swarm.engine`: ран падает с `empty_pool`, а не завершается пустой
  матрицей; `no_fulltext` — предупреждение завершённого рана;
- недоступная фальсификация хранит фиксированные `reason_code`
  (`no_claims` | `invalid_response`) и человеческую `reason`; сырой текст
  исключения остаётся в логе сервера и в провод не попадает;
- отменённый или упавший ран получает `swarm_run_id` из первого же события роя,
  поэтому его экспорт несёт собственную линию (`lineage.run_id`), хотя
  манифест так и не был записан.

### Deep health
`GET /api/health?deep=1` (200 всегда, без падений) добавляет
`checks: {database, artifacts, frontend, model_key, lake}` со значениями
`ok | missing | error | demo`; `status="degraded"`, если база, хранилище
артефактов или ключ модели не готовы. Обычный `GET /api/health` отдаёт `model` (имя настроенной модели) и `pid`
(процесс сервера): `lise-web stop` сверяет его с pid-файлом, поэтому
останавливает свой сервер и там, где `ps` недоступен. `WebServices` несёт
`model_name`, `model_configured`, `lake_available`.

### Клиент
- кнопка «Остановить запуск» (`data-testid="run-stop"`) шлёт DELETE;
  «Очистить результаты» остаётся отдельным действием;
- живой счётчик «Токены сейчас» (`data-testid="spend-live"`) растёт по
  usage-кадрам; финальные числа — из манифеста; цены и ETA отсутствуют;
- фазы: `cancelled` («остановлен») в топбаре и в левой панели;
- предупреждения рана — плашкой (`data-testid="run-warning"`), баннер
  отсутствующего ключа — `data-testid="key-warning"`.

---
## Живые источники и боевой сервер (Заход 9)

### `lise_bio.live.CachedHttpBioTransport`
```python
class CachedHttpBioTransport:
    def __init__(self, cache_dir: Path | str, *,
                 http_client: HttpClient | None = None,
                 fallback: BioTransport | None = None,
                 now: Callable[[], str] = ...) -> None: ...
    def fetch(self, source_db: str, curie: str) -> bytes: ...
    def supports(self, curie: str) -> bool: ...
```
- белый список хостов ровно из контракта (`rest.uniprot.org`, `alphafold.ebi.ac.uk`,
  `data.rcsb.org`, `rest.ensembl.org`, `www.ebi.ac.uk`); клиент —
  `lise.ingest.http.HttpClient` с этими политиками;
- `fetch` возвращает байты **конверта** (source_db, source_release, license,
  record_uri, fetched_at, upstream_sha256, payload); конверт проверяется
  `parse_envelope`, а на диск пишется `cache_bytes(record)` с его целостностным
  дайджестом. Второй вызов по тому же CURIE читает диск и делает **0** HTTP-
  запросов; подмена байтов кэша отвергается `RecordIntegrityError`;
- поддержаны источники, чей upstream-payload адаптер читает как есть:
  `uniprot` (JSON UniProtKB), `pdb_alphafold` для `PDB:` (RCSB entry,
  нормализованный в поля адаптера), `chembl` (molecule + activity + target,
  нормализованные в `activities`/`targets`);
- `AlphaFold:` и `Ensembl:` **отказывают** с `ValidationError`: адаптеры
  читают поля, которых в upstream нет (по-остаточный pLDDT-профиль, сшитая
  ортологическая пара), и pass-through выдал бы факт, который адаптер не может
  прочитать. `fallback` (например, фикстуры) обслуживает **только** эту
  форму отказа (" + c("UnsupportedSourceError") + ") и " + c("LookupError") + ": чужой CURIE,
  запись с чужим payload или не-разрешённая лицензия — отказ, который фолбэк
  не подменяет;
- CURIE чужой БД отвергается до любого запроса; префиксы сравниваются
  без учёта регистра. Адаптер " + c("AdapterBase.canonical_curie") + " приводит
  префикс к своему написанию (" + c("UNIPROT:Q00987 → UniProt:Q00987") + ") **до**
  вызова транспорта, потому что ядро канонизирует его в верхний регистр, а
  файлы кэша и фикстур названы в написании базы;
- " + c("upstream_sha256") + " — дайджест sha256 реальных тел ответов (одно тело у
  UniProt/PDB, несколько у ChEMBL: molecule + activity + target), а не
  дайджест пере-сериализованного payload; " + c("source_release") + " называет то,
  что действительно известно: версию записи UniProt, дату релиза записи PDB
  (" + c("RCSB PDB entry released …") + "), отсутствие идентификатора релиза у живого
  ChEMBL REST — прямо (" + c("ChEMBL live REST (no release id)") + "). DTO-поля,
  которые адаптер добавить не может, не выдумываются;
- кэш на диске защищён целостностным дайджестом от случайной порчи и наивной
  правки, но не от того, кто может пересчитать " + c("cache_sha256") + ": это
  локальный кэш, а не подписанный артефакт. Граница названа, а не спрятана.

### `lise_bio`: регистр префикса и скоуп аудитора
- `AdapterBase.claims` и `BioSource.claims` сравнивают префикс CURIE
  без учёта регистра. Раньше `UNIPROT:Q00987` (как его хранит ядро) не
  принадлежал ни одному адаптеру, и шина молча возвращала пустой список фактов;
- `PreWetLabAuditor.audit(store, *, topic_id=None, target_organism=..., db_facts,`: `paper_ids` сужает аудит до
  пула рана; claim/context чужой статьи не поднимает флаг по этой гипотезе.
  Узлы-`entity` не несут paper_id и остаются в скоупе, если их упоминает
  оставленный claim.

### `lise_web`: динамические CURIE и `lise-web serve`
```python
class DynamicBioProvider:
    def __init__(self, store, artifacts, *, transport=None,
                 target_organism="NCBITaxon:9606") -> None: ...
    def curies_for(self, paper_ids, run_id=None) -> tuple[str, ...]: ...
    def snapshot(self, *, paper_ids=(), run_id=None) -> BioSnapshot: ...
```
- CURIE берутся из claim'ов пула рана по рёбрам `mentions` (плюс статьи,
  чьи claim'ы несут `lineage.run_id` рана), а не из статического списка;
- обогащение идёт по группам префиксов: смерть одного источника не роняет
  снимок, а попадает в `BioSnapshot.skipped` (`{curie, reason}`); если у
  транспорта есть фолбэк (" + c("has_fallback()") + "), CURIE не отсеивается
  заранее по " + c("supports()") + " — фолбэк получает шанс ответить;
- `PreWetLabAuditor` вызывается с **тем же** пулом, из которого взяты
  CURIEs (`paper_ids` рана + статьи его claim'ов по `lineage.run_id`); пустой
  пул — пустой аудит, никогда не корпусный;
- `BioSnapshot` получает `skipped`; протокол `BioProvider.snapshot`
  принимает `paper_ids` и `run_id` (демо-провайдер их игнорирует).

Единый CLI: `lise-web = "lise_web.cli:main"`.
```text
lise-web demo  [--host H] [--port P] [--workdir DIR] [--no-browser] [--reset] [--pace-ms MS]
lise-web serve --data-dir DIR | --db DB --artifacts DIR
               [--lake LAKE] [--ontology ONTOLOGY] [--llm-cache PATH]
               [--bio-cache DIR] [--model MODEL] [--base-url URL]
               [--api-key-env ENV] [--timeout S]
               [--fulltext-root DIR] [--frontend-dist DIR]
               [--target-organism TAXON] [--host H] [--port P]
```
- `demo` сохраняет 100% прежнего поведения (те же флаги, тот же стенд);
- `serve` собирает `WebServices` над реальными БД: `ResearchSwarm` с
  ретривером/граундером/живым клиентом, `DynamicBioProvider` и `grounder` в
  матрице; без `--model` сервер остаётся оффлайн-читалкой;
- `lise_web` — корень композиции: таблица слоёв в
  `tests/test_architecture_boundaries.py` разрешает импорт `lise_ontology` и
  `lise_lake`, а `packages/lise-web/pyproject.toml` объявляет их
  workspace-зависимостями.


### Локальный конфиг, `lise setup` и Settings API (Заход 11.C/C2)

Модуль `lise.config` публикует `Config`, `load_config(path=None)`,
`save_config(cfg, path)` и `resolve_config(cli_overrides, path=None)`.
Файл — `$XDG_CONFIG_HOME/lise/config.toml` (иначе `~/.config/lise/config.toml`):
каталог 0700, файл 0600, запись атомарная (временный файл в том же каталоге,
`fchmod` 0600, `os.replace`). Чтение — `tomllib`; неизвестный ключ или секция —
`ValidationError`, а не тихий дефолт. Секции: `[model] model/base_url/api_key_env`,
`[data] dir`, `[ui] lang`. Значения по умолчанию: `lang="ru"`,
`data_dir=$XDG_DATA_HOME/lise` (иначе `~/.local/share/lise`); имя env-переменной
ключа по умолчанию — `LISE_LLM_API_KEY`.
Приоритет каждого поля: CLI-флаг > env > файл > default. Канонические env-имена —
`LISE_LLM_MODEL`, `LISE_LLM_BASE_URL`, `LISE_LLM_API_KEY_ENV`, `LISE_DATA_DIR`,
`LISE_LANG`; `LISE_MODEL`/`LISE_BASE_URL`/`LISE_API_KEY_ENV` — алиасы, которые
применяются, только если каноническое имя не задано. `LISE_LLM_API_KEY` — это
**само значение ключа** для рабочих прогонов: оно не входит в конфиг и не
переопределяет имя env-переменной.

`lise setup` — неинтерактивная идемпотентная подготовка: флаги
`--data-dir`, `--model`, `--base-url`, `--api-key-env`, `--lang`,
`--pack PATH`, `--check-model/--no-check-model`, `--json`. Команда создаёт
data-dir (0700) и `artifacts/`, инициализирует пустую схему `corpus.db` через
`SqliteKernel`, пишет конфиг 0600, по флагу делает один дешёвый вызов модели
(`max_tokens=1`, отказ — код 2) и/или импортирует пак, печатает
`http://127.0.0.1:8765` и следующий шаг. Ключ не печатается и не пишется в файл.

`serve --data-dir DIR` выводит `db=DIR/corpus.db` и `artifacts=DIR/artifacts`,
а также `lake.db`, `ontology.db`, `llm-cache.db`, **только если эти файлы
существуют**; явные `--db/--artifacts/--lake/--ontology/--llm-cache` всегда
побеждают производные пути. Производные дополнительные БД подключаются только
при явном `--data-dir`: старый вызов `--db/--artifacts` их не подцепляет. Голый
`serve` без флагов, конфига и env заканчивается понятной ошибкой с кодом 2.
Модель, base_url и имя env-переменной ключа берутся из конфига (env входит в
слой конфига), CLI перекрывает их. `--frontend-dist` по умолчанию берётся из
`LISE_FRONTEND_DIST`.

Settings API доступен только с loopback: при отсутствии `request.client` или
чужом host — 403; IPv4-mapped `::ffff:127.0.0.1` нормализуется в loopback,
`X-Forwarded-For` игнорируется. `TestClient` по умолчанию использует
`client=("testclient", 50000)` и получает 403 — тесты обязаны передавать
loopback-адрес явно.

- `GET /api/settings` → `{model, base_url, api_key_env, key_configured, lang,
  data_dir, config_path, version}`. Поле `configured` из плана захода
  реализовано как `key_configured`: оно точнее и не смешивается с
  `model_configured`. Значения ключа в ответе нет никогда.
- `PUT /api/settings` принимает `model`, `base_url`, `lang`, `data_dir` и
  write-only `api_key`; проверяет `lang ∈ {ru,en}`, http(s)-`base_url` и
  абсолютный `data_dir`, сохраняет конфиг 0600 и возвращает ответ как GET.
  `api_key` живёт только до следующего `POST /api/settings/test` и затем
  выбрасывается; рабочий ключ берётся из env (keyring — следующий шаг).
- `POST /api/settings/test` → `{ok, model, latency_ms, error|null}`: один
  вызов с `max_tokens=1`; без модели — `error="model not configured"`.
- `GET /api/setup/status` → `{needs_setup, data_dir, config_path, papers,
  model_configured, key_configured, lang, version}`. `needs_setup` равен
  `true` только когда модель не сконфигурирована (файл ∪ env); отсутствие
  файла конфига и пустой корпус сами по себе визард не включают — импорт пака
  необязателен.
- `POST /api/setup/import {path}` импортирует пак через `import_pack`; путь
  обязан быть абсолютным путём до существующего файла, отказ — 422 с причинами.

---
## Шина биологических БД lise-bio (Заход 5)

Пакет `packages/lise-bio` соединяет литературное доказательство с открытыми
структурированными БД строго через `EntityNode.curie`. Запись БД никогда не
выдаётся за литературный `Claim`: она входит как `DbFact` со своим релизом,
URI записи, sha256 сырых байтов и лицензией. Runtime-зависимостей нет,
сеть в тестах запрещена.

- `lise_bio.models`: `DbFact(subject_curie, source_db, source_release,
  record_uri, record_sha256, license, facet_kind, summary, structured_data)`,
  `fact_key`, `WetLabRiskFlag(severity, kind, summary, supporting_claims,
  supporting_db_facts)`, `LICENSE_ALLOWLIST`, `SOURCE_DBS`, `FACET_KINDS`,
  `LicenseError`, `RecordIntegrityError` (оба — `ValidationError`).
- `lise_bio.transport`: `BioTransport`, `DirectoryTransport`, `MappingTransport`,
  `fixture_root()`. Каждый envelope несёт `source_release`, `license`,
  `record_uri`, `fetched_at`, `upstream_sha256`; payload обязан
  идентифицировать запрошенный CURIE, иначе `RecordIntegrityError`.
- `lise_bio.adapters`: `UniProtAdapter`, `StructureAdapter`,
  `OrthologAdapter`, `ChEMBLAdapter`; `RawRecord`; детерминированный
  глобальный alignment для консервативности остатков.
- `lise_bio.bus.BioDbBus.enrich_entities(curies) -> tuple[DbFact, ...]`:
  дедупликация с сохранением порядка, лицензионный гейт, кэш с повторной
  проверкой обоих дайджестов, сырые байты в `ArtifactStore` под
  `record_sha256`, `record_uri` остаётся upstream.
- `lise_bio.auditor.PreWetLabAuditor.audit(store, *, topic_id=None,
  target_organism="NCBITaxon:9606", db_facts) -> tuple[WetLabRiskFlag, ...]`:
  детерминированные правила `ortholog_site_mismatch` (high),
  `ortholog_domain_divergence` (medium), `off_target_activity`
  (high/medium по рабочей концентрации, только relation `=`),
  `unreachable_localization`, `low_structure_confidence`,
  `no_experimental_structure`, `ortholog_missing`,
  `dosage_not_comparable`; при нескольких концентрациях берётся максимум.

Лицензии фикстур: UniProt CC-BY-4.0, AlphaFold CC-BY-4.0, PDB CC0-1.0,
ChEMBL CC-BY-SA-3.0, Ensembl — `Ensembl-No-Restriction` (disclaimer, не SPDX).
Закрытые/неизвестные/NC лицензии отвергаются. Пакет импортирует только
`lise`; `lise` не импортирует пакет.

## Веб-платформа исследователя lise-web (Заход 6)

Пакет `packages/lise-web` — тонкий сервер FastAPI (REST + SSE) и
клиент React+TS+Vite. Клиент не вычисляет вердикты, уровни доказательств и
смещения: он рендерит серверные read-модели. Запуск:
`UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo` (офлайн-стенд без ключа).

- `POST /api/runs` → 201 `{run_id,status,plan}`; `GET /api/runs`,
  `GET /api/runs/{id}` (план, PRISMA-воронка, spend, counters, manifest).
- `GET /api/runs/{id}/events` → `text/event-stream`: `id/event: wave|done|error`
  кадры, heartbeat, реплей с `Last-Event-ID` (или `?last_event_id=`);
  терминальный кадр повторяется при переподключении за ним.
- `GET /api/runs/{id}/matrix?evidence=all|full_text` → пары
  (`contradiction`, `conditional_divergence`) с `ClaimRef.quote_offsets`,
  `ProofRef` и серверным `summary`; фильтр уровня — на сервере.
- `GET /api/runs/{id}/contexts`, `/falsification`, `/prisma`, `/bio`.
- `GET /api/overview` → `{papers, claims, topics, groups: [{domain,
  outcome_class, study_type, claims}]}` без параметров, всегда 200:
  read-only срез `claim_index` без вызова модели и без записей.
- `GET /api/search?q&kind=claims|papers&limit=20&cursor` →
  `{query, kind, results: [{id, kind: claim|paper, title, snippet, score}],
  count, next_cursor}`; пустой `q` — 422, неверный курсор — 400, `limit`
  ограничивается 1..200. Ранжирует тот же `search_page`, что и eval; `kind`
  в ответе множественный, у результата — единственный.
- `GET /api/papers/{id}/excerpt?start&end&pad` → проверенный срез артефакта:
  `quote == text[start:end]`, байты хэшируются к `artifact_sha256`;
  иначе 400/404/409. `context_start/context_end` — серверные.
- `GET /api/topics/{id}/bibtex` и `/pack` (gzip `.lise-pack.tar.gz`).
- `POST /api/claims/{id}/feedback {verdict, note?}` → 200 с объектом вердикта
  (404 для неизвестного claim, 422 для неверного вердикта или длинной заметки);
  `GET /api/runs/{id}/feedback` → `{feedback: [...]}` для claim'ов этого run.
- Безопасность: demo-стенд слушает только loopback, CORS — два dev-origin,
  SPA-fallback не выходит за `frontend/dist`, в SSE не попадает сырой traceback.
- Демо-корпус детерминирован (8 статей, ретракция, год, абстракт, полный
  текст, mouse→human `StudyContext` с 10 µM и 10 mg/kg), `--pace-ms`
  замедляет только demo-извлекатель для наблюдаемости волн. Фронтенд —
  React+TS+plain CSS, без UI-фреймворка и клиентского provenance-кода;
  mock-корпус не попадает в production bundle; E2E Playwright гоняет
  реальный стенд и проверяет, что подсвеченный текст дословно равен
  `Claim.quote`, консоль/5xx чисты.
- Пакет импортирует `lise`, `lise-swarm`, `lise-bio`; обратные импорты
  запрещены AST-тестом.

## lise.ingest — детерминированный ввод (L0)

Пакет `lise.ingest` — сетевой слой L0: HTTP с политиками, постоянный кэш,
адаптеры источников, нормализация полного текста JATS с картой смещений,
проверка отзывов и инжест-пайплайн. LLM здесь нет: одни и те же байты дают
один и тот же корпус, а один сбойный item не отменяет остальные.

### lise.ingest.errors

```python
class IngestError(RuntimeError): ...
class HostNotAllowed(IngestError): host, url
class UnsupportedScheme(IngestError): scheme, url
class ResponseTooLarge(IngestError): url, limit
class HttpError(IngestError): status, url, attempts, retry_after
class HttpNotFound(HttpError): ...
class TransportError(IngestError): url, attempts, reason
class MalformedResponse(IngestError): url, reason
class CacheError(IngestError): ...
class SourceError(IngestError): source, reason
```

Каждая ошибка несёт факты (host, status, attempts), а не только текст: политика
ретраев не строится на разборе сообщений.

### lise.ingest.http

```python
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_POLICIES: tuple[HostPolicy, ...]
def default_policies(ncbi_api_key: str | None = None) -> tuple[HostPolicy, ...]: ...
class HostPolicy: host, min_interval=0.0, retries=2, timeout=20.0
class HttpRequest: url, headers, timeout
class RawResponse: status, headers, body, url
class HttpResponse: status, url, headers, body, sha256, fetched_at, from_cache
    def text(self, *, encoding: str | None = None) -> str: ...
    def json(self) -> Any: ...
Transport = Callable[[HttpRequest], RawResponse]
class UrllibTransport: ...
class HttpClient:
    def __init__(self, policies=None, *, transport=None, clock=None, sleep=None,
                 now=None, user_agent=..., contact="", max_bytes=...,
                 ncbi_api_key="",
                 cache_size=256, cache_seconds=900.0, max_retry_after=60.0,
                 retries=None) -> None: ...
    @property allowed_hosts -> frozenset[str]
    @property contact -> str
    def get(self, url, params=None, *, headers=None,
            use_cache=True) -> HttpResponse: ...
    def get_json(self, url, params=None, *, headers=None) -> Any: ...
    def get_text(self, url, params=None, *, headers=None) -> str: ...
    def fetch_many(self, urls, *, workers=4) -> list[HttpResponse | IngestError]: ...
```

Правила HTTP-слоя:

- allow-list — точное совпадение hostname с политикой, проверяется до запроса и
  на каждом redirect; разрешены только http/https и порты 80/443; URL с
  credentials — отказ (SSRF);
- redirect на хост вне allow-list или понижение https → http — отказ; не более
  пяти redirect;
- pacing — по монотонным часам и per-host локу; ретраи только для 429/500/502/
  503/504 и сетевых ошибок; прочие 4xx терминальны; 404/410 — HttpNotFound без
  ретраев;
- Retry-After принимается секундами или HTTP-date и ограничивается
  `max_retry_after`; без заголовка — экспоненциальный backoff `0.5 * 2^attempt`;
- тело читается с жёстким лимитом и никогда не буферизуется сверх него; размер
  проверяется ещё раз после транспорта;
- тело — bytes; JSON парсится строго (NaN/Infinity — MalformedResponse); XML —
  только через `lise.ingest.xml`;
- in-memory LRU хранит свежие ответы, TTL и размер ограничены, identity контакта
  входит в ключ;
- `fetch_many` изолирует ошибки по URL и возвращает результаты в порядке входа.

### lise.ingest.cache

```python
class CacheEntry: source, item_key, status, http_status, body, sha256,
                  content_type, url, fetched_at, expires_at
    def is_fresh(self, now: datetime) -> bool: ...
class HttpCache:
    def __init__(self, path: str | Path) -> None: ...
    def store(self, *, source, item_key, status, body, url, content_type="",
              ttl_seconds, now=None, http_status=200) -> CacheEntry: ...
    def put(self, entry: CacheEntry) -> None: ...
    def put_many(self, entries: Iterable[CacheEntry]) -> int: ...
    def get(self, source, item_key, *, now=None) -> CacheEntry | None: ...
    def get_many(self, source, item_keys, *, now=None) -> dict[str, CacheEntry]: ...
    def delete(self, source, item_key) -> None: ...
    def purge_expired(self, *, now=None) -> int: ...
    def stats(self, *, now=None) -> dict[str, int]: ...
```

Правила кэша:

- это отдельная SQLite-база (WAL), а не корпус: сырые ответы не раздувают
  метаданные корпуса;
- ключ — `(source, item_key)`, то есть элемент, а не пачка: пачка из 200 id
  меняется от одного нового id;
- хранится нормализованная запись источника вместе с `raw_sha256` исходного
  ответа; полный текст JATS кэшируется отдельно под `(source:fulltext, pmcid)`;
- свежесть хранится (`fetched_at`, `expires_at`), а не пересчитывается; TTL
  метаданных 7 дней, негативного ответа — 1 день, полного текста — 30 дней;
- digest тела проверяется на чтении: повреждённая запись считается промахом и
  удаляется, а не отдаётся как факт.

### lise.ingest.records

```python
SOURCE_ID_SCHEMES = ("doi", "pmid", "pmcid", "openalex_id", "arxiv", "local")
NETWORK_ID_SCHEMES: tuple[str, ...]   # SOURCE_ID_SCHEMES without "local"
class SourceId: scheme, value
    @property key -> str          # "doi:10.1000/x"
def parse_source_id(text: str) -> SourceId
class SourceRecord: source, source_id, title, authors, year, abstract, doi, pmid,
                    pmcid, openalex_id, arxiv_id, published_at, license,
                    is_open_access, is_retracted, retraction_checked_at, retraction_notices,
                    correction_notices, concern_notices, referenced_works,
                    full_text_url, full_text_kind, source_url, raw_sha256,
                    retrieved_at
    def identifiers(self) -> dict[str, str]: ...
    def paper(self, *, allowed_use: str = "unknown") -> Paper: ...
    def to_json(self) -> str: ...
    @classmethod from_json(cls, payload: str) -> SourceRecord: ...
```

Правила записей:

- `SourceId` нормализует значение своим нормализатором; неизвестная схема —
  ValueError; `parse_source_id` угадывает схему только по однозначной форме:
  `local:` требует явного префикса, голый slug схемой не считается;
- `local` — схема без сети: адаптеры объявляют `NETWORK_ID_SCHEMES` и такой
  идентификатор не резолвят; текст приходит из файла, а не из источника;
- `paper()` отказывает записи без названия, автора, года и внешнего
  идентификатора: такая запись не доказательство;
- флаг отзыва источника не переносится в Paper: `is_retracted` и
  `retraction_checked_at` ставит только watcher, потому что только он знает,
  когда и против каких источников проверял;
- `to_json` канонический (sort_keys, компактный JSON, ensure_ascii) — кэш и его
  digest воспроизводимы.

### lise.ingest.license

```python
def classify_license(text: str) -> str      # "open" | "non_commercial" | "unknown"
class LicensePolicy:
    allow_non_commercial: bool = False
    allow_unknown: bool = False
    def decide(self, license_text: str) -> tuple[str, str | None]: ...
```

Лицензия сопоставляется по токену, а не подстроке (`science` не должна выглядеть
как NC). CC BY-NC не входит в корпус без `allow_non_commercial=True`;
`unknown` — честное «неизвестно», а не синоним open, поэтому `decide` отказывает
и ему: причина называет флаг `allow_unknown_license`, который открывает дверь
явно. `non_commercial` и `unknown` — независимые запреты, и включение одного не
включает другого.

### lise.ingest.xml

```python
MAX_XML_BYTES = 8 * 1024 * 1024
def parse_xml(raw: bytes) -> ElementTree.Element
def local_name(tag: object) -> str
def text_of(element: Element | None) -> str
def strip_markup(text: str) -> str
```

Правила: любой XML сначала проверяется expat-скринингом — объявления сущностей,
внешние сущности и внутреннее DTD-подмножество запрещены (голый public DOCTYPE
разрешён, иначе PubMed/PMC не читаются); размер ограничен; ошибки разбора
превращаются в ValueError с устойчивым текстом.

### lise.ingest.offsets

```python
SCHEMA = "lise.fulltext/1"
NORMALIZER = "lise.jats/1"
class Run: raw_start, raw_end, start, end, exact
class Block: locator, kind, start, end, raw_start, raw_end
class OffsetMap: schema, normalizer, unicode_version, raw_sha256, text_sha256,
                 chars, runs, blocks
    def to_json(self) -> str: ...
    @classmethod from_json(cls, payload: str) -> OffsetMap: ...
    def block_at(self, start, end) -> Block | None: ...
    def raw_span(self, start, end) -> tuple[int, int] | None: ...
```

Правила карты:

- `Run.exact` истинно только когда сырые байты действительно декодируются в
  выданную строку; потребитель обязан отличать дословный спан от
  переписанного;
- `raw_span` возвращает None, если точный байтовый диапазон не доказуем; гадать
  внутри multibyte-символа запрещено;
- `to_json` канонический; `from_json` отвергает чужую схему/нормализатор и
  неизвестные ключи;
- `unicode_version` записывается в карту: NFC зависит от версии Unicode.

### lise.ingest.jats

```python
MAX_JATS_BYTES = 8 * 1024 * 1024
class JatsMetadata: title, authors, abstract, journal, doi, pmid, pmcid,
                    published_at, license
class FullText: text, metadata, offset_map
def parse_jats(raw: bytes) -> FullText
```

Правила нормализации JATS:

- только UTF-8 (BOM допустим); XML-декларация с другой кодировкой — SourceError:
  карта на угаданной кодировке была бы ложью;
- текст собирается в порядке документа: article-title, abstract, body
  (секции, абзацы, списки), подписи figure/table, ячейки таблиц; back matter,
  ref-list, permissions, contrib-group и служебные блоки исключены. Служебный
  блок исключается и тогда, когда издатель положил его **в body** отдельной
  секцией: `sec-type` из `ack`, `acknowledgements`, `kwd-group`, `keywords`,
  `contrib-info` отбрасывается так же, как `<ack>`/`<kwd-group>`. Иначе
  канонический текст одной статьи зависел бы от того, какой маршрут её принёс
  (Europe PMC кодирует back matter секциями внутри body, PMC — элементами back);
- inline-разметка разворачивается в текст; формулы заменяются токеном
  ` [formula] ` и всегда помечаются как non-exact;
- пробелы из явного набора (space/tab/LF/CR/NBSP/thin/NBSP) сжимаются до одного
  пробела, края блока обрезаются, NFC применяется один раз; регистр не
  меняется, NFKC и дефис-переносы не применяются;
- locator строится из `sec-type` (иначе порядкового номера): `sec:results/p:4`,
  `sec:3/p:2`, `abstract/p:1`, `fig:2/caption`, `table:1/row:3/col:2`;
- блоки разделяются `\n\n`, строки таблицы — `\n`, ячейки — табом.

### lise.ingest.sources

```python
ADAPTERS: dict[str, type[SourceAdapter]]
SOURCE_NAMES: tuple[str, ...]
def build_adapter(name, client, cache=None) -> SourceAdapter
class SourceAdapter:
    name, batch_size, metadata_ttl, negative_ttl, full_text_ttl, full_text_kind
    def fetch(self, ids, *, now=None) -> list[FetchOutcome]: ...
    def fetch_full_text(self, record, *, now=None) -> FullTextPayload | None: ...
class FetchOutcome: source_id, status, record, problem, cached
class FullTextPayload: kind, raw, url, sha256
```

Источники: `openalex`, `crossref`, `pubmed`, `europepmc`, `arxiv`, `biorxiv`,
`medrxiv`. Semantic Scholar не подключён: его API под CC BY-NC (`4 спеки).
Правила: адаптер только строит запрос и разбирает ответ; кэш, батчи и
per-item статусы — в базовом классе; отсутствующий ключ в ответе означает
`not_found`, исключение в батче — `error` для этого батча; полный текст
забирается только там, где источник его действительно отдаёт (Europe PMC JATS
для OA-статей); bioRxiv JATS за Cloudflare и не имитируется.
У одного JATS-тела два транспорта: быстрый NCBI PMC efetch и медленный
Europe PMC. Адаптер пробует их по порядку и кэширует первый успешный ответ,
поэтому медленный провайдер — резерв, а не единственный путь: лицензионный гейт
остаётся на записи (нет full_text_url — нет полного текста), а PMCID сам по
себе разрешением не считается. Записи без собственного тела (OpenAlex,
Crossref, PubMed, bioRxiv) догружаются через lise.ingest.fulltext.

Пейсинг хостов следует опубликованным лимитам: eutils 0.4 s (0.1 s с
api_key), Crossref 0.1 s (polite, один DOI), Unpaywall 1.0 s (100 000/день),
Europe PMC таймаут 60 s и один ретрай.

Каждый адаптер объявляет `supported_schemes`: неподдерживаемая схема не
запрашивается и не кэшируется как `not_found`, иначе источник получает ложную
негативную запись о статье, которую никогда не индексировал. Батч из одного
элемента (Crossref, bioRxiv) изолирует 404 на элементе и не теряет уже
полученные записи батча.

### lise.ingest.fulltext

```python
IDCONV_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
UNPAYWALL_URL = "https://api.unpaywall.org/v2/"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
IDCONV_BATCH = 200
def resolve_pmcids(client, ids, *, tool="lise") -> dict[str, str]: ...
class PmcFullTextResolver:
    def __init__(self, client, *, allow_non_commercial=False) -> None: ...
    def resolve(self, record) -> FullTextPayload | None: ...
```

Резолвер — резервный слой для записи, чей адаптер не отдал тело: он
превращает DOI/PMID в PMCID через NCBI ID Converter, проверяет право на
скачивание и забирает JATS из PMC (efetch?db=pmc). Право решается только
положительно: full_text_kind="jats" (источник сам объявил OA), is_open_access
is True, открытая лицензия по LicensePolicy, либо подтверждение Unpaywall —
и всё это лишь при известном email; неизвестная лицензия не открыта, а
CC BY-NC* требует allow_non_commercial. Любая ошибка резолвера (запрещённый
хост, таймаут, битый ответ) означает «полного текста нет», а не сбой прогона.

Порядок провайдеров внутри EuropePmcSource: NCBI efetch первым, Europe PMC
резервом; лицензионный гейт остаётся на записи, PMCID сам по себе разрешением
не считается. Препринты bioRxiv/medRxiv полный текст в вебе за Cloudflare не
отдают: путь для них — массовый s3://biorxiv-src-monthly (requester-pays,
.meca = PDF + JATS), а не поштучное скачивание; резолвер подхватит копию из
PMC, если она есть.
### lise.ingest.pmc_s3

```python
PMC_OA_BUCKET = "pmc-oa-opendata"
PMC_OA_HOST = "pmc-oa-opendata.s3.amazonaws.com"
INVENTORY_PREFIX = "inventory-reports/pmc-oa-opendata/metadata/"
def article_version(value: object) -> str: ...  # "PMC123.4" or ""
def read_inventory(path: Path) -> Iterator[str]: ...
def list_article_prefixes(client, *, prefix="", limit=None) -> list[str]: ...
def count_versions(versions, *, queue=None, run_id="", limit=None,
                   chunk=100) -> dict[str, int]: ...
    # versions / recorded / retryable / todo, see lise.ingest.bookmark
class PmcImportItem: version, status, paper_id, problem, full_text
class PmcImportReport: run_id, requested, attached, known, skipped_recorded,
                       skipped_retracted, skipped_license, skipped_incomplete,
                       not_found, failed, omitted, items
    def as_dict(self) -> dict[str, Any]: ...
class PmcOaImporter:
    def __init__(self, store, artifacts, client, *, parser=None, policy=None): ...
    def import_versions(self, versions, *, session_id, run_id=None, limit=None,
                        workers=1, queue=None, chunk=100,
                        max_items=10_000) -> PmcImportReport: ...
    def import_batch(self, versions, *, session_id, run_id, topic_id=None,
                     workers=1) -> tuple[str, list[PmcImportItem]]: ...
```

Массовое наполнение из публичного бакета PMC Open Access: инвентарь — gzipped
CSV (колонки bucket/key/date/etag, берётся ключ `metadata/PMC<id>.<ver>.json`),
метаданные версии несут `license_code`, `is_retracted`, `is_manuscript` и
`xml_url`, тело — JATS-объект `PMC<id>.<ver>/PMC<id>.<ver>.xml`. Бакет
анонимный: ключ и подпись не нужны, `s3://` переводится в HTTPS того же
хоста, query `md5` отбрасывается.

Правила допуска те же, что у API-пути: отозванная версия не скачивается
(`skipped_retracted`), лицензия проходит `LicensePolicy` (`skipped_license`,
CC BY-NC — только с `allow_non_commercial`), запись без авторов или года
получает `skipped_incomplete`, а не `error` (иначе она повторялась бы на каждом
повторе вечно), а 404/410 — `not_found`, который тоже завершён. Известная
статья (по любому из идентификаторов метаданных — `pmcid`, `pmid`, `doi`)
даёт `known`: второй узел не создаётся, supplementary обнаруживаются, а тело
прикрепляется, только если у статьи его ещё нет; первый артефакт не
перезаписывается, поэтому новая версия известной статьи текст не меняет.
Дешёвая проверка перед сетью: если PMCID версии (`version.split(".")[0]`) уже
есть в корпусе с непустым `artifact_sha256`, который подтверждён
`ArtifactStore.has`, импортёр возвращает `known` до запроса метаданных —
не один, а два запроса на версию экономятся. Такой `known` означает, что
проверенное тело в корпусе есть (`full_text=True`), а supplementary на этом
пути не переобнаруживаются: повторный импорт не ходит в сеть вовсе. Заявленный
digest без файла в хранилище известным не считается — потерянный артефакт должен
иметь шанс восстановиться, поэтому версия идёт обычным путём.
Ошибка одной версии не отменяет остальные. `source`
записи — `pmc`; отзыв для массового импорта не перепроверяется watcher'ом
(это отдельный прогон `refresh`), поэтому флаг берётся из метаданных и
отозванные версии просто не входят в корпус.

`article_version` — единственное место, где версия признаётся адресом объекта:
только `PMC<digits>.<digits>` возвращается, остальное — пустая строка, поэтому
каталог с мусором в `fulltext.pmc_version` не порождает запрос.

`import_batch` — та же пачка, что у массового импорта, но для моста: пишет один
corpus-манифест (`tool="hydrate-pmc"`, и тот же `tool` попадает в lineage
статьи, а не `ingest-pmc`) и возвращает его id (пустой, если пачка
ничего не запросила — все версии уже закрыты или отказ решён до запроса);
`--resume` и закладка остаются делом вызывающего.
`topic_id` прокидывается в `attach_paper`; нить получает новая статья, а уже
известная остаётся в своей (так `attach_paper` ведёт себя для всех дверей:
повторный ингест не перевешивает статью в другую нить). `PmcImportItem.full_text` говорит, есть ли у статьи проверенный текст
фактически записан, чтобы мост считал `HydrationReport.full_texts` по факту, а
не по числу запрошенных строк.

CLI: `lise ingest-pmc --db DB --session SID (--inventory PATH | --limit N)`,
плюс `--prefix`, `--run-id`, `--chunk N`, `--queue PATH`, `--artifacts`,
`--mailto`, `--allow-non-commercial`, `--workers`/`--profile` (по умолчанию —
профиль), `--resume RUN_ID`, `--dry-run`, `--json`. Без `--inventory` и без `--limit` команда отказывает
(код 2): неограниченный листинг всего бакета — не прогон; `--chunk` меньше
единицы и `--limit` меньше единицы — тоже код 2.

Каждый пишущий прогон ведёт закладку `<db>.bookmark.db` (`--queue`
переопределяет путь) и печатает `resume with: ...` в stderr, чтобы `--json`
оставался машиночитаемым. `--run-id` задаёт id прогона. `--resume RUN_ID`
продолжает записанный прогон: `--session` и флаги источника не нужны — они
берутся из заголовка закладки, а записанный источник переигрывается целиком,
поэтому `--inventory`/`--prefix`/`--limit`/`--run-id` вместе с `--resume` —
код 2. Сначала повтор добирает записанные `pending`/`error` (даже если источник
их больше не перечисляет), затем идёт по источнику; `--allow-non-commercial`
сверяется с политикой записанного прогона. Подсказка `resume with:` повторяет
`--queue`, если закладка лежит не по умолчанию. Неизвестный прогон (нет файла закладки или нет такой строки) —
`ingest-pmc: ...` в stderr и код 1, корпус при этом не создаётся.
`--dry-run` печатает «версий в источнике / уже записано / к запросу» и не
создаёт ни корпус, ни закладку, ни артефакты; в сеть он не ходит, кроме
листинга `--prefix`, который и есть источник плана. С `--resume` или
`--run-id` он открывает существующую закладку только на чтение и потому честно
показывает `recorded`/`todo` записанного прогона. `--allow-non-commercial`
вместе с `--resume` сверяется с политикой записанного прогона: противоречие —
код 2, а не прогон, где старые отказы лицензии закрыты, а новые пачки судят
по другой политике. С `--resume` несуществующего прогона dry-run — код 1; с
`--run-id`, которого нет в закладке, он считает источник как свежий
(`recorded` 0), не создавая файл. `--session` при `--resume`, не совпадающая
с записанной, — код 2. Код возврата 1, если хотя бы одна версия получила
`error` (как у `ingest`/`hydrate`), иначе 0; текстовая сводка печатает
`not found` наравне с остальными пропусками.

Подготовка версии (`_prepare`: метаданные, тело, разбор JATS) не пишет в
корпус и потому может идти в пуле (`workers`), а `_admit` — единственный
писатель и идёт последовательно в порядке входа. Порядок и статусы отчёта от
числа потоков не зависят. С закладкой пачка сначала планируется, затем
готовится в пуле и допускается; исходы пишутся одной транзакцией на пачку.
Версия, которую закладка уже закрыла, не доходит ни до сети, ни до отчёта о
запросах: она считается в `skipped_recorded`, а не в `requested`. Версия,
которую этот же прогон уже пробовал в фазе повтора, второй раз из потока не
запрашивается — один прогон, одна попытка на версию.

Отчёт считает исходы инкрементально и держит не больше `max_items` строк (по
умолчанию 10 000): прогон на миллионы версий не должен складывать миллионы
`PmcImportItem` в память ради сводки. `omitted` говорит, сколько строк не
поместилось; счётчики включают все. Манифест корпуса пишется на пачку и только
если в ней есть допускаемая версия (`prepared`): пачка из одних отказов не
оставляет осиротевших манифестов, `payload` — `tool`, `bookmark_run_id` и
`requested`, без списка версий (Bulk data — в артефакты). `corpus_run_id`
строки закладки непустой только у `attached` и `known`.
### lise.ingest.bookmark

```python
BOOKMARK_SCHEMA_VERSION = 4
KIND_PMC = "pmc-import"; KIND_HYDRATION = "hydration"
RETRYABLE = ("pending", "error")
PMC_SETTLED = ("attached", "known", "skipped_retracted", "skipped_license",
               "skipped_incomplete", "not_found")
HYDRATION_SETTLED = PMC_SETTLED + ("enriched", "skipped", "no_route")
HYDRATION_REVISITABLE = ("pending", "error", "known", "attached", "enriched")
def bookmark_path(db_path: Path) -> Path: ...   # <db>.bookmark.db
@dataclass(frozen=True)
class BookmarkItem:
    work_key: str; status: str; payload: Mapping[str, Any]
    paper_id: str | None; attempts: int; last_error: str; corpus_run_id: str
class BookmarkQueue:
    def __init__(self, path: Path, *, writable: bool = True) -> None: ...
    def create_run(self, run_id, *, kind, session_id, topic_id=None,
                   source=None, options=None, planned=()) -> dict[str, Any]: ...
    def get_run(self, run_id) -> dict[str, Any] | None: ...
    def plan(self, run_id, work_keys) -> None: ...
    def settled_among(self, run_id, work_keys) -> set[str]: ...
    def items(self, run_id, statuses=None) -> list[BookmarkItem]: ...
    def retryable(self, run_id) -> list[BookmarkItem]: ...
    def open_items(self, run_id) -> list[BookmarkItem]: ...
    def record_many(self, run_id, outcomes, *, attempt=True) -> None: ...
    def counts(self, run_id) -> dict[str, int]: ...
    def absorb(self, legacy_path: Path) -> dict[str, int]: ...
    def close(self) -> None: ...
```

Одна закладка на корпус (`<db>.bookmark.db`), рядом с ним и никогда внутри:
пересборка среза каталога не должна стирать историю прогона. Файл — только
бухгалтерия: что запланировано, что стало с каждой единицей работы и сколько
попыток это заняло; прочитанное хранит корпус, а не закладка. Вид прогона
(`kind`) — часть заголовка, а не отдельный файл: у импорта и гидратации общий
каркас `meta`/`runs`/`items` и одинаковые поля прогресса, различаются словарь
статусов и смысл `payload`.

Правила:

- **своя версия схемы, независимая от `SCHEMA_VERSION` корпуса**: файл
  `v1` (старый импорт) или `v1`–`v3` (старая гидратация) мигрирует в `v4`
  на месте одной транзакцией; `v4` открывается идемпотентно; версия больше
  текущей — `ValueError`, файл не перезаписывается. Вид старого файла
  определяется **по колонкам**, а не по номеру: обе старые закладки пишут
  `schema_version = 1` для разных форм (`version` против `openalex_id`);
- **`absorb` копирует старый sidecar в новую закладку, не переписывая
  источник**: файл, который помнит убитый прогон, — единственная его запись.
  Копия идемпотентна по `(run_id, work_key)`, поэтому повтор после падения
  ничего не добавляет; `--queue` с явным путём по-прежнему открывает любую
  закладку на месте;
- **`writable=False` открывает `mode=ro` и ничего не создаёт и не мигрирует**:
  так `--dry-run` считает записанный прогон, не переписывая его meta. Older
  файл на чтение — отказ с просьбой открыть запись, а не тихая миграция;
- **ключ строки — единица работы**: версия статьи (`PMC<id>.<ver>`) у импорта,
  OpenAlex-работа у гидратации. Новая версия известной статьи — новая работа
  импортёра; другие идентификаторы той же работы — `payload`, а не вторая
  строка;
- **вид проверяет статус при записи**: `pmc-import` не может записать
  `enriched`, `skipped` или `no_route` — они принадлежат гидратации; смешение
  словарей — `ValueError`, до файла оно не доходит. `not_found` — общий
  терминальный исход обеих дверей, у гидратации он свой по смыслу: ссылка не
  нашлась. `plan()` и `settled_among()` принадлежат импорту,
  `open_items()` — гидратации; вызов не для своего вида — `ValueError`;
- **повторный `run_id` обязан описывать тот же прогон**: другой `kind`,
  сессия, `source` или `options` — `ValueError`, а не молчаливая перезапись
  плана. Запланированные строки идемпотентны (`INSERT OR IGNORE`): повторный
  план не стирает записанный исход;
- **политика прогона** (`options`) хранится в заголовке и сравнивается на
  повторе: закладка не даёт судить старые отказы по новой политике;
- **`pending` и `error` повторяются**, завершённые статусы (`*_SETTLED`) — нет:
  отказ лицензии — вердикт прогона, `not_found` — исчезнувший объект;
- **`attempts` — записанные раунды запроса**: строка, закрытая закладкой, до
  `record_many` не доходит и счётчик не увеличивает; `attempt=False` у
  гидратации не считает попыткой исход, решённый без запроса. Убитый между
  ответом и записью пачки процесс теряет инкремент вместе с исходом — это
  свойство батчевой записи, а не «сколько раз мы сходили в сеть»;
- **`source` импорта** (абсолютный путь инвентаря, иначе `prefix`/`limit`) и
  `topic_id` гидратации живут в заголовке; нечитаемый `source` — отказ, а не
  листинг всего бакета. Закладка помнит версию, а не позицию в файле;
- **`settled_among` спрашивает пачкой** по primary key `(run_id, work_key)`;
  фильтр статуса считается в Python, иначе SQLite сканирует прогон по статусу
  и пачка из 100 ключей идёт 32 мс вместо 0,1;
- **писатель один**: два процесса с одним корпусом/закладкой задвоят запросы и
  перезапишут исходы; параллельный запуск — ошибка оператора, а не режим.

Поведение импортёра и гидратора (порядок фаз, статусы отчёта, манифесты,
разрешение идентификаторов) описано в `lise.ingest.pmc_s3` и
`lise.ingest.hydrate`; этот раздел — только о закладке.
### lise.ingest.retraction

```python
DEFAULT_RETRACTION_SOURCES = ("openalex", "crossref", "pubmed", "europepmc")
DEFERRED_SOURCES = ("crossref",)  # one request per identifier, second phase
DEFAULT_MAX_AGE = 7 * 24 * 3600
class RetractionSignal: source, status, notices, corrections, concerns, problem
class RetractionVerdict: status, checked_at, signals, sources_checked,
                         sources_failed, notices, corrections, concerns, disputed
    def is_retracted(self) -> bool: ...
    def as_dict(self) -> dict[str, Any]: ...
class RetractionReport: scanned, checked, retracted, clean, unknown, actions
class RetractionWatcher:
    def __init__(self, adapters, *, sources=DEFAULT_RETRACTION_SOURCES): ...
    def check(self, identifiers, *, now=None) -> RetractionVerdict: ...
    def check_many(self, identifiers, *, now=None) -> list[RetractionVerdict]: ...
    def apply(self, store, paper_id, verdict, *, session_id, artifacts=None,
              run_id=None, actor="agent") -> str: ...
    def recheck(self, store, *, session_id, artifacts=None, max_age_seconds=...,
                limit=100, run_id=None, now=None) -> RetractionReport: ...
```

Правила отзывов:

- вердикт трёхзначный: `retracted`, `clean`, `unknown`; `clean` требует хотя бы
  одного ответившего источника и ни одного сбоя; сбой источника даёт `unknown`,
  а не `clean`;
- положительный сигнал сильнее чистого; расхождение источников помечается
  `disputed`, но отзыв не отменяется;
- `notices` содержат только уведомления о данном отзыве: запись-уведомление
  (`RetractionOf`/`Retraction of`) не добавляет свою цель в notices, иначе
  статья-уведомление выглядит отозванной;
- `apply` — единственный писатель `is_retracted`/`retraction_checked_at`;
  повторный чистый ответ не снимает установленный отзыв (action `kept`);
- evidence вердикта пишется артефактом под digest, а в append-only audit
  попадает компактная сводка со ссылкой на digest;
- `check_many` батчит каждый источник один раз на весь набор статей, но в две
  фазы: сначала батч-источники, затем отложенные (`DEFERRED_SOURCES`;
  Crossref стоит один запрос на DOI) — только для статей, которые батч не
  закрыл, то есть не дал `clean`;
- `sources_checked` перечисляет только реально спрошенные источники, поэтому
  артефакт честно говорит, чем вердикт подтверждён; чистая статья не стоит
  запроса Crossref, цена — отзыв, известный только Crossref, для статьи,
  которую батч-источник назвал чистой, не увиден;
- `recheck` берёт только статьи с устаревшей или отсутствующей проверкой, и
  пропускает статьи без сетевого идентификатора (локальные): у них нет источника,
  который можно спросить, а вечный «due» вытеснял бы реальные статьи под `--limit`.

### lise.ingest.pipeline

```python
DEFAULT_ROUTES = {"doi": ("openalex", "crossref"), "pmid": ("pubmed", "europepmc"),
                  "pmcid": ("europepmc", "pubmed"), "openalex_id": ("openalex",),
                  "arxiv": ("arxiv", "openalex")}
class ParsedFullText: text, offset_map, authors, title, license, published_at
class LocalText: identifier, text, title, authors, year, license="", published_at=""
class IngestPolicy: allow_non_commercial=False, allow_unknown_license=False,
                    full_text=True, retraction_check=True, enrich_known=False
class IngestItem: source, key, status, paper_id, problem, full_text
class IngestReport: run_id, requested, items, full_texts, retractions,
                    freshness_sha256
    def counts(self) -> dict[str, int]: ...
    def as_dict(self) -> dict[str, Any]: ...
class Ingestor:
    def __init__(self, store, artifacts, *, client=None, cache=None, adapters=None,
                 full_text_parser=None): ...
    def ingest(self, identifiers, *, session_id, topic_id=None, source=None,
               run_id=None, policy=None, now=None) -> IngestReport: ...
    def ingest_local(self, entries, *, session_id, topic_id=None, run_id=None,
                     policy=None, now=None) -> IngestReport: ...
def parse_jats_full_text(raw: bytes) -> ParsedFullText
```

Правила инжеста:

- маршрут по схеме идентификатора с фолбэком: только `not_found` у первого
  источника пробует следующий; ошибка источника терминальна и не маскируется
  ответом фолбэка (иначе `not_found` скрывает сбой);
- некорректный идентификатор — item со статусом `error` с причиной, а не
  исключение, отменяющее весь run;
- известная локально статья не фетчится повторно, если не задан
  `enrich_known`; повторный инжест идемпотентен;
- лицензия проверяется до создания Paper; NC-запись — `skipped` с причиной;
- метаданные тонкой записи (например, EPMC без авторов) дозаполняются из
  распарсенного JATS, но уже stated источником значения не перезаписываются;
- полный текст и его карта прикрепляются одной транзакцией; сбой парсинга
  оставляет metadata-запись и пишет `problem`, а не теряет статью;
- тихая деградация запрещена: при `policy.full_text=True` пустой `problem`
  гарантирует `full_text is True` и `artifact_sha256`; иначе причина
  обязательна (`no open full text available`, если источник тела не дал, или
  `full text was not attached: <причина>`, если тело не распарсилось);
  `counts()` даёт `full_texts` и `metadata_only` рядом со статусами, чтобы
  статья без доказательства была видна в отчёте, а не выводилась вызывающим;
- один сбойный item не отменяет остальные; каждый item получает статус
  `attached`, `enriched`, `known`, `skipped`, `not_found` или `error`;
- обнаружение supplementary идёт от метаданных (`media_urls`), а не от
  отдельного запроса, и лицензия для него берётся из лицензии статьи; загрузка
  байтов — отдельная команда, статус и digest пишутся в `paper_supplements`;
- каждый запуск пишет run-манифест и freshness-артефакт: все попытки фетча
  инжеста по каждому источнику (включая фолбэк-промахи), digest ответов, digest
  полных текстов и локальные попадания; проверка отзыва пишет свой
  evidence-артефакт и audit, а не freshness-манифест;
- `Ingestor` не ходит в сеть, если адаптеры переданы явно; это шов для тестов.
  `client=None` допустим только для `ingest_local`: сетевой `ingest` без клиента —
  `ValueError` до любого фетча;
- `ingest_local` не зовёт сеть и не выдумывает метаданные: заголовок, авторы и год
  приходят от вызывающего. Текст нормализуется, кладётся артефактом, а digest
  пишется в `artifact_sha256` до `attach_paper`; карта смещений не нужна, потому
  что сырой текст и есть канонический. Повторный импорт того же `local_id` с тем
  же текстом — `known`, с другим — `error` (старый артефакт не перезаписывается);
  неизвестная схема, пустой текст и NC-лицензия без `allow_non_commercial` дают
  `error`/`skipped`, а не статью;
- freshness-манифест локального прогона несёт единственный источник `local_file`
  с digest'ами текстов и `requested == ok`; run-манифест пишет
  `"tool": "lise.ingest.local"`; проверка отзыва не выполняется, и статья остаётся
  `unchecked`, а не «чистой»;

### lise.ingest.pdf

```python
MAX_PDF_BYTES = 50 * 1024 * 1024
class PdfRequest: url, data, headers
class PdfImportItem: ok, paper_id, full_text, problem
    def as_dict(self) -> dict[str, Any]: ...
def default_parser(kind: str) -> FullTextParser: ...
def urllib_transport(request: PdfRequest, *, timeout: float = 120.0) -> bytes: ...
def parse_pdf(pdf, *, parser, endpoint, parser_fn=None, transport=None,
              filename="paper.pdf") -> ParsedFullText: ...
def import_pdf(store, artifacts, *, pdf, filename, session_id, license,
               parser, endpoint, parser_fn=None, transport=None, title="",
               authors=(), year=None, topic_id=None, run_id=None, doi=None,
               local_id=None, now=None) -> PdfImportItem: ...
```

- GROBID: POST {endpoint}/api/processFulltextDocument, multipart-поле input с PDF; ответ — TEI. Docling: POST {endpoint}/v1/convert/source, JSON {"file_sources": [{"base64_string": ..., "filename": ...}], "options": {"to_formats": ["json"]}}; из ответа берётся document.json_content. Оба ответа превращаются в ParsedFullText существующим PdfExternalAdapter из lise_lake; ядро получает адаптер через default_parser (динамический plugin, без статического импорта пакетов) и не знает о сети: транспорт — внедряемый callable, по умолчанию stdlib urllib с лимитом ответа;
- --license обязательна: LicensePolicy().decide проверяется до запроса к парсеру и до создания Paper; NC/unknown — отказ с причиной;
- пустой или битый парс — отказ с причиной, статьи без текста не бывает; успешный парс пишет нормализованный текст и карту смещений через attach_paper(..., artifact_text, artifact_map) с lineage lise.ingest.pdf/<parser>;
- endpoint — только http(s), без userinfo; причина отказа не содержит URL, заголовков и тела запроса.

### lise.ingest.bibtex

```python
@dataclass(frozen=True)
class BibEntry: key, kind, title, authors, year, doi, journal, file
class BibImportItem: ok, key, paper_id, full_text, pdf, problem
    def as_dict(self) -> dict[str, Any]: ...
def parse_bibtex(text: str) -> tuple[BibEntry, ...]: ...
def import_bibtex(store, artifacts, *, text, session_id, pdf_dir=None,
                  license="", parser="grobid", endpoint="", parser_fn=None,
                  transport=None, topic_id=None, run_id=None,
                  now=None) -> tuple[BibImportItem, ...]: ...
```

- читаются только @article/@inproceedings (stdlib, без зависимостей): title, author, year, doi, journal/booktitle; несовместимые записи не создают статей;
- PDF рядом с .bib ищется по citation key, DOI и полю file; найденный PDF идёт через lise.ingest.pdf, поэтому лицензия обязательна и там;
- отсутствие PDF — не ошибка: запись получает ok=True, problem="no PDF found nearby; metadata-only paper"; paper создаётся по DOI. Запись без DOI и без PDF — отказ: идентификатор не выдумывается;

### Двери импорта: CLI и HTTP

- lise ingest-pdf --db DB --artifacts DIR --session S --file X.pdf --parser grobid|docling --endpoint URL --title T [--author A] [--year Y] --license L [--topic T] [--run-id R] [--json]: обязательные --db, --session, --file, --parser, --endpoint, --license; печать отчёта as_dict(); код 1 при отказе;
- lise ingest-bibtex --db DB --session S --file library.bib [--artifacts DIR --pdf-dir DIR --license L --parser P --endpoint URL --topic T --run-id R --json]: по умолчанию PDF ищутся рядом с .bib; код 1, если хотя бы одна запись отвергнута;
- POST /api/import/pdf и POST /api/import/bibtex — multipart, только loopback (как settings), лимит 50 МиБ на файл и на тело; поля files, license, session, parser, endpoint, title, author (через ;), year, topic, run_id; в ответе {"files": [{ok, paper_id, full_text, problem}, ...]}, для bibtex добавляются key и pdf; 200 — все ок, 422 — отказ, 413 — лимит, 403 — не-loopback; битый файл не даёт 500;
- WebServices.pdf_transport/pdf_parser — швы для тестов: тесты никогда не ходят в сеть.

### lise.ingest.supplements

```python
MAX_SUPPLEMENT_BYTES = 50 * 1024 * 1024
def s3_https(url: str) -> str: ...
def filename_of(url: str) -> str: ...
def media_type_of(filename: str) -> str: ...
def supplement_entries(media_urls, *, license: str) -> list[dict[str, Any]]: ...
class SupplementItem: paper_id, filename, status, bytes=0, sha256="", problem=""
class SupplementReport: run_id, items
    def counts(self) -> dict[str, int]: ...
    def as_dict(self) -> dict[str, Any]: ...
class SupplementFetcher:
    def __init__(self, store, artifacts, client, *, policy=None,
                 max_bytes=MAX_SUPPLEMENT_BYTES) -> None: ...
    def fetch(self, rows, *, run_id: str,
              kinds: Sequence[str] | None = None,
              include_figures: bool = False) -> SupplementReport: ...
```

Supplementary-материалы отделены от текста намеренно: метаданные PMC называют
файлы (`media_urls` — список `s3://pmc-oa-opendata/PMC1.1/<file>?md5=…`), так
что обнаружение не стоит ни одного лишнего запроса, а байты качаются отдельной
командой — один supplementary бывает крупнее тысячи статей.

Правила:

- обнаружение пишет строку `discovered` с URL, медиатипом (по расширению),
  лицензией статьи и `allowed_use` из `classify_license`; байтов не трогает;
- качать можно только при `allowed_use = open`; `unknown` (например `TDM` или
  пустая лицензия) — только с `allow_unknown_license`, `non_commercial` —
  только с `allow_non_commercial`; иначе файл получает `skipped_license` с
  причиной, а не качается;
- `fetch(..., kinds=None, include_figures=False)` по умолчанию качает табличные,
  текстовые и архивные вложения, а растровые фигуры и видео получает как
  `skipped_kind` без единого запроса: строка остаётся `discovered`, поэтому
  явный `include_figures=True` или `kinds` скачает её позже; явный фильтр
  `kinds` сильнее дефолта;
- отдельного поля лицензии у supplementary в PMC нет: наследуется лицензия
  статьи, поэтому и гейт тот же;
- размер проверяется после загрузки: файл больше `max_bytes` (по умолчанию
  50 МБ) не сохраняется и получает `error` с причиной — он не должен незаметно
  занять диск;
- сбой транспорта — `error` у одного файла с `problem`, прогон продолжается;
- успех — `fetched` с `artifact_sha256`, размером и временем: байты лежат в
  артефактах как есть (`.bin`, без повторного сжатия: xlsx, pdf и jpg уже
  сжаты), digest считается от самих байтов.

### lise.ingest.hydrate

Мост между каталогом и корпусом. Каталог говорит, что существует, насколько
хорош журнал и есть ли тело; корпус держит прочитанные тексты. Модуль планирует
выборку из каталога и передаёт её существующему `Ingestor`; сам он в корпус не
пишет и правила провенанса не ослабляет — лицензию, отзыв и артефакт решает
пайплайн. Каталог здесь — подсказка, а не источник истины: `has_full_text`, 
`is_oa` и `is_retracted` из снапшота могут разойтись с источником, поэтому план
решает только *что запросить*.

```python
PENDING = "pending"
class HydrationQuery: domain=None, field=None, work_topic=None, quartile=(),
                     year_from=None, year_to=None, has_full_text=None,
                     license_open=None, limit=50, offset=0
class HydrationCandidate: openalex_id, title, year, doi=None, pmid=None, pmcid=None,
                          pmc_version=None, quartile=None, has_full_text=False,
                          is_retracted=False, status=PENDING, identifier="",
                          paper_id=None
    def as_dict(self) -> dict[str, Any]: ...
class PmcImporter(Protocol):
    def import_batch(versions, *, session_id, run_id, topic_id=None,
                     workers=1) -> tuple[str, list[PmcImportItem]]: ...
class HydrationReport: run_id, candidates, full_texts=0
    def counts(self) -> dict[str, int]: ...
    def as_dict(self) -> dict[str, Any]: ...
def plan_hydration(pool: Pool, corpus: CorpusStore | None,
                   query: HydrationQuery) -> tuple[HydrationCandidate, ...]: ...
def hydrate(planned, *, ingestor: Ingestor, session_id: str,
            topic_id: str | None = None, policy: IngestPolicy | None = None,
            queue: BookmarkQueue | None = None, run_id: str | None = None,
            chunk: int = 50,
            pmc: PmcImporter | None = None) -> HydrationReport: ...
def resume_hydration(queue: BookmarkQueue, run_id: str, *, ingestor: Ingestor,
                     corpus: CorpusStore, policy: IngestPolicy | None = None,
                     chunk: int = 50,
                     artifacts: ArtifactStore | None = None,
                     pmc: PmcImporter | None = None) -> HydrationReport: ...
```

Правила:

- `work_topic` — тема работы по классификатору OpenAlex; это не `topic_id`
  корпуса. В CLI `lise hydrate --topic` привязывает статьи к исследовательской
  нити корпуса (`lise.topics`), а `--work-topic` отбирает строки каталога;
  `Pool.query(topic=...)` остаётся синонимом `work_topic` для старых вызовов;
- порядок кандидатов — порядок `Pool.query` (`best_quartile_rank`, затем
  `cited_by_count`); план не пересортировывает выдачу;
- `work_topic` в каталоге v3 резолвится через справочник тем (запрос находит
  работу по любой из её тем), а без справочника откатывается на подстроку;
- статус кандидата до запроса: `pending`, `known` (корпус уже держит статью по
  любому из идентификаторов через `resolve_paper`), `skipped_retracted`
  (каталог помечает отзыв) или `no_route` (у строки нет ни одного
  идентификатора, который можно запросить);
- после запроса статус кандидата — статус `IngestItem` (`attached`, `enriched`,
  `known`, `skipped`, `not_found`, `error`) без переименований, поэтому отказ
  лицензии и отсутствие тела в отчёте не сливаются;
- `pending`-кандидаты не запрашиваются повторно, если план уже ничего не ждёт:
  пустой `pending` — это не пустой run;
- один идентификатор — один запрос, даже если он стоит у нескольких строк
  каталога; исход записывается каждой строке;
- если пайплайн ничего не сообщил об идентификаторе, кандидат остаётся
  `pending`, а не превращается в выдуманный `error`: о нём просто ничего не
  известно;
- `corpus=None` допустим: так планируют dry-run по корпусу, которого ещё нет,
  не создавая базу;
- **две двери.** Строка, у которой каталог записал версию объекта
  (`fulltext.pmc_version`), идёт в бакет PMC OA через `PmcImporter`, когда он
  передан и `policy.full_text` истинна; остальные строки идут прежним API-путём
  (`Ingestor`). Без импортёра (библиотечный вызов, старая закладка) версия не
  используется и мост ведёт себя как раньше. `plan_hydration` кладёт в
  кандидата только версию, которую `article_version` признал адресом
  (`PMC123.4`); мусор в колонке остаётся `None` и строку не перенаправляет;
- **почему бакет.** Metadata JSON версии несёт `media_urls`, поэтому
  supplementary обнаруживаются в том же прогоне, без повторного `ingest-pmc`.
  Тело берётся ровно той версии, что записана в каталоге, а не «наугад .1»;
  `not_found` на исчезнувший объект — завершённый исход, подмены версии нет;
- **статусы.** Исход бакета переводится в словарь `IngestItem` без новых
  статусов: `attached`/`known`/`not_found`/`error` — как есть, а отказ
  (`skipped_license`, `skipped_retracted`, `skipped_incomplete`) становится
  `skipped` с причиной в `problem`. Поэтому отчёт не сливает «нет тела» с
  «лицензия не пускает», но и не заводит второй словарь статусов. Отказ — это
  завершённый исход, а не `error`: версия объекта неизменяема, и повтор той же
  версии не сделает её полнее или лицензионно чище. Из этого следует осознанное
  расхождение с API-дверью: запись, из которой нельзя собрать статью, пайплайн
  называет `error` (и повторяет по `HYDRATION_REVISITABLE`), а бакет — `skipped`
  (завершено), потому что версия та же самая. Пропавший артефакт повторяем у
  обеих дверей, но называется по-разному: `error` у бакета и `enriched` у
  пайплайна (`attach_paper` не перезаписывает первый артефакт);
- **одна версия — один запрос**, даже если версию называют две строки каталога
  и даже если они попали в разные `chunk`: версии дедуплицируются до нарезки
  (как идентификаторы у API-пути). Исход записывается каждой строке;
- **`full_texts`** считает фактически записанные тексты обеих дверей:
  у бакета — по `PmcImportItem.full_text`, а не по числу запрошенных строк;
- **лицензия.** Политику бакетной двери несёт сам импортёр, мост её не
  переопределяет и не читает: CLI собирает обе двери из одного
  `--allow-non-commercial`, а библиотечный вызывающий обязан согласовать
  `IngestPolicy` и `PmcOaImporter(policy=...)` сам. Иначе строка, которую API
  пустил бы, будет `skipped` только потому, что попала в бакет;
- **отзыв.** Бакетная дверь читает флаг из метаданных версии, как `ingest-pmc`;
  `RetractionWatcher` для неё не запускается (это `refresh`/API-путь), и
  `--no-retraction-check` на неё не влияет. Известное ограничение: уже
  лежащая в корпусе статья, у которой метаданные
  версии объявляют отзыв, этим прогоном не помечается — её флаг ставит
  `refresh` или API-путь.

**Повтор на закладке.** Версия 2 старой закладки гидратации добавила
`items.pmc_version` (повтор после рестарта идёт в ту же дверь — бакет),
версия 3 — `runs.options` (политика прогона). В общей закладке v4 эти поля
живут в `payload` и заголовке прогона (`lise.ingest.bookmark`); `resume` с
другой политикой — `ValueError`, код 2 у `hydrate --resume`.

Правила повтора:

- закладка — не источник истины: перед повтором корпус спрашивается снова,
  потому что крэш между `attach_paper` и записью статуса оставляет закладку
  позади правды;
- план пишется до первого запроса, исходы — батчем на каждый `chunk`
  кандидатов, одной транзакцией; убитый процесс теряет батч, а не прогон;
- id прогона гидратации и id run-манифеста корпуса — разные: каждая пачка
  идёт в `Ingestor` без `run_id` и создаёт свой манифест (он честно говорит
  `requested = размер пачки`), а закладка хранит этот `corpus_run_id` рядом со
  статусом; переиспользовать один манифест на весь прогон нельзя — `add_run`
  игнорирует повтор id, а манифест неизменяем;
- строка закладки — это строка каталога, а ключ — `openalex_id`, не
  идентификатор: один DOI может стоять у двух работ, и ключ по идентификатору
  молча терял вторую. Каждая строка помнит все свои идентификаторы
  (`identifiers`), поэтому повтор спрашивает корпус про doi, pmcid и pmid сразу:
  статья, известная по DOI, не запрашивается заново по PMCID и не заводится
  вторым узлом;
- два кандидата с одним идентификатором — один запрос; исход записывается обеим
  строкам;
- повтор смотрит на `HYDRATION_REVISITABLE` (включая `enriched`), а не только на
  `pending`/`error`: у статьи может пропасть артефакт, и статус «готово» этого
  не скрывает; статья, найденная в корпусе
  **с** `artifact_sha256`, закрывается статусом `attached`/`known` без
  запроса; если передан `ArtifactStore`, наличие digest'а проверяется и по
  файлу — объявленный, но пропавший артефакт делает цитаты непроверяемыми, и
  такая статья повторяется;
- статья без текста запрашивается снова с `enrich_known=True` (иначе пайплайн
  отвечает `known` и текст не появится никогда);
- закрытие по корпусу не увеличивает `attempts`: счётчик значит «мы спрашивали
  источник», иначе бюджет повторов врёт;
- писатель в корпус один: `hydrate` не запускают параллельно с другим пишущим
  процессом в тот же корпус (`BEGIN IMMEDIATE` держит write-lock, второй
  писатель ждёт `busy_timeout` и падает), и сеть никогда не вызывается внутри
  транзакции;
- при `policy.full_text=False` статья без текста не повторяется: текста и не
  просили;
- `resume_hydration` неизвестного `run_id` — `ValueError`, а не пустой прогон.
## Правила провенанса (не ослабляются)

1. Claim без `paper_id`, `locator` и `quote_offsets` — отказ.
2. Paper без идентификатора (`pmid`, `pmcid`, `doi`, `openalex_id`, `arxiv`,
   `local`) — отказ.
3. Claim, указывающий на отозванную статью, — отказ.
4. Evidence принимает только claim; неизвестный id или неизвестный relation — отказ.
5. Supported/refuted требуют ребра нужного relation и перепроверки отзыва статьи
   при закрытии: supported без `supports`, refuted без `refutes` — отказ.
6. Blocked требует `blocked_reason`; не-blocked его не несёт.
7. Версии гипотезы append-only: смена статуса создаёт новую версию, старая
   запись истории не перезаписывается.
8. Payload сущности не больше 4 KiB; объёмные данные живут в артефактах.
9. Дословная проверка по артефакту обязательна по умолчанию: срез
   `artifact[start:end]` совпадает с `quote` символ в символ, а статья без
   `artifact_sha256` — `metadata_only`: поиск, дедупликация и отзывы да,
   evidence нет. Claim на такой статье или без `artifact_store` — отказ;
   `require_artifact=False` существует только для чтения унаследованных
   корпусов и не является способом писать в корпус.
10. `artifact_uri` без `artifact_sha256` — отказ; неизвестное поле lineage — отказ.
11. `attach_paper` не создаёт вторую строку для статьи с тем же каноническим
    идентификатором: уникальный индекс базы, а не соглашение вызывающего.
12. Claim и method неизменяемы: `update_payload` для них — отказ. Исправленная
    цитата — новая claim, связанная с прежней, а не перезапись старой.
13. Гипотеза в `supported` или `refuted` не принимает новых рёбер
    доказательства: сначала `update_hypothesis(status="open")` создаёт новую
    версию, иначе вердикт и `evidence_count` версии расходятся.
14. `is_retracted` ставит только `RetractionWatcher.apply`; флаг источника при
    инжесте — подсказка, а не проверка. `clean` невозможен при сбое хотя бы
    одного опрошенного источника: сбой даёт `unknown`.
15. Установленный отзыв не снимается чистым ответом: watcher возвращает
    действие `kept`, а не переписывает вердикт.
16. Смещения цитат считаются по каноническому тексту артефакта; карта смещений
    (`artifact_map_sha256`) относится к этому тексту и регистрируется в
    кернеле, иначе дословность цитаты не доказать.
17. JATS принимается только как UTF-8 без объявлений сущностей и внутреннего
    DTD-подмножества; иначе `SourceError`, а не «примерно распарсили».
18. Лицензионный гейт симметричен и fail-closed на всех дверях (`Ingestor`,
    `PmcFullTextResolver`, `PmcOaImporter`, `SupplementFetcher`): non-commercial
    запись не входит в корпус без явного `allow_non_commercial`; полный текст и
    вложения с `unknown` не скачиваются и не сохраняются без явного
    `allow_unknown_license`; неизвестная лицензия не считается открытой ни для
    API, ни для S3. Единственное исключение — `ingest_local` с `local:*`: текст
    предоставил сам пользователь, и лицензия там заявлена им же.
19. Инжест идемпотентен: известная статья не перезаписывается и повторно не
    фетчится (кроме `enrich_known`); ошибка одного item не отменяет остальные.
20. Каждое новое ребро `corpus_links` несёт непустые `justification` и `source`:
    триггер `corpus_links_require_provenance` отвергает вставку без них,
    пустой текст обоснования — отказ, а не предупреждение.
21. Изменённые `justification`, `source` или `resolve_method` — новое состояние
    того же ребра: `link` добавляет версию + 1, прежняя запись остаётся в
    `link_versions`.
22. Унаследованные от v3 строки с NULL-провенансом остаются видимыми, но
    никогда не считаются обоснованными: `citecheck(...,
    require_edge_provenance=True)` помечает такие рёбра; мягкий режим по
    умолчанию лишь сохраняет читаемость старых корпусов.
23. Неоднозначное имя или несовпадение CURIE и имени — `EntityConflictError`
    со списком `candidates`; решение принимает человек через `update_payload`,
    а не эвристика резолва.
24. `valid_from`/`valid_to` намеренно отсутствовали в схеме v4: гранулярность
    (дата публикации, срок действия утверждения или время инжеста) тогда ещё
    не была выбрана; в v5 выбор сделан — день публикации (правила 29–30).
25. Производитель графа монотонен: существующее ребро `mentions` не
    переписывается и не версионируется ни `extract_mentions`, ни
    `apply_extract_batch`; повторный прогон считает его в
    `mentions_existing`, а явное изменение ребра остаётся за `link_mention`.
26. Имя, принадлежащее двум типам сущностей, — человеческий гейт: экстрактор
    не выбирает тип эвристикой, а пишет имя и кандидатов в отчёт.
27. Матчинг детерминирован: нормализация имени, границы слова (буква, цифра
    или `_`), самое длинное допустимое имя в позиции, без перекрытий; имена
    короче 3 символов не матчатся.
28. Батч экстрактора — одна транзакция: claim, entity, рёбра и аудит либо
    фиксируются вместе, либо не фиксируются вовсе; неизвестный ключ,
    версия не 1, выход индекса за границу или повтор пары — отказ.
29. Временна́я граница ребра никогда не переписывается на месте: закрытие —
    новая версия с `valid_to`, прежняя остаётся в `link_versions`.
30. Неизвестный `published_at` даёт `valid_from = NULL`, а не сегодняшнюю дату:
    такое ребро остаётся видимым без `as_of`, но не входит ни в один срез.
31. Локальная статья без внешнего идентификатора обязана объявить
    `artifact_sha256`: текст — её единственное доказательство. Повторный импорт
    другого текста под тем же `local_id` — отказ, а не тихая подмена артефакта.

Каждое правило — отказ операции, а не предупреждение; исключение
недопустимо без явного изменения контракта.

## Идентичность и дедупликация

- Канонические идентификаторы: `doi` в нижнем регистре без URL-префиксов,
  `pmid` без префикса `PMID:` (URL PubMed допустим и сводится к номеру),
  `pmcid` с префиксом `PMC` (URL PMC тоже сводится к номеру),
  `openalex_id` без URL в верхнем регистре, `arxiv` без префикса и версии,
  `local` — slug в нижнем регистре без префикса `local:`.
- Ключ идентичности статьи — первый доступный идентификатор в порядке
  `pmid`, `pmcid`, `doi`, `openalex_id`, `arxiv`, `local`. Внешний
  идентификатор всегда сильнее ручного: статья с DOI и `local_id` дедуплицируется
  по DOI.
- Ключ идентичности claim — `citation_token` плюс отпечаток утверждения
  (`claim.text`, нормализованный регистр и пробелы). Один спан может нести два
  разных факта, и это две claim, а не одна: спан адресует цитату, отпечаток
  адресует утверждение. Method и hypothesis естественного ключа не имеют и не
  дедуплицируются.
- `paper_identifiers` хранит все идентификаторы статьи: статья находится по
  любому из них, даже если ключом стала другая схема.
- Ключ идентичности entity — только CURIE: `entity:{type}:{curie}`, где тип
  приведён к нижнему регистру, а CURIE нормализован. Имя (label или алиас)
  не даёт автоматической идентичности: два разных CURIE с одним label — два
  узла, а один CURIE с новым label — тот же узел;
- нормализованные имена уникальны в пределах `type`: таблица
  `corpus_entity_names` имеет первичный ключ `(type, name)`. Одно и то же
  имя под разными `type` остаётся двумя узлами; сохранённые написания в
  payload не меняются;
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

## Миграция схемы

- `SCHEMA_VERSION = 13`; версия хранится в `schema_meta`.
- База версии 1 открывается и мигрирует на месте: добавляются `dedupe_key`,
  `run_id`, `paper_identifiers`, `corpus_artifacts`, `corpus_runs` и колонки
  `run_id` в `audit` и `corpus_hypothesis_versions`.
- База версии 2 мигрирует до 3 тем же путём: `corpus_links` пересобирается в
  append-only таблицу с версиями (старые рёбра становятся версией 1), а
  `corpus_entities.published_at` заполняется из payload;
- версия 3 мигрирует в 4 одним проходом: добавляется `corpus_entity_names`,
  колонки `justification`/`source`/`resolve_method` у `corpus_links` и
  триггер обязательной провенанса. Пересборки таблицы и бэкфилла нет: старые
  рёбра остаются с NULL. Путь v1 → v4 и v2 → v4 выполняется одним проходом
  без промежуточного открытия.
- версия 4 мигрирует в 5 одним проходом: `corpus_links` пересобирается с
  колонками `valid_from`/`valid_to` (CHECK формата `YYYY-MM-DD` и
  `valid_to >= valid_from`), `valid_from` бэкфиллится из `published_at` статьи-
  источника, иначе из статьи по `claim_of`; невалидная дата остаётся `NULL`,
  индекс и триггеры append-only воссоздаются.
- версия 8 мигрирует в 9 одним проходом: создаётся append-only таблица
  `claim_feedback` с индексами по `claim_id`/`run_id` и триггерами, запрещающими
  `UPDATE`/`DELETE`; данные claim'ов не перезаписываются.
- версия 10 мигрирует в 11 одним проходом: создаётся append-only таблица
  `agent_decisions` с FK к `corpus_runs`, уникальным `seq`, индексами и
  триггерами обязательного объяснения; UPDATE/DELETE отвергаются;
- версия 12 мигрирует в 13 одним проходом: `corpus_links` получает колонки
  `certainty` с CHECK закрытого словаря и `certainty_reasons` с JSON-массивом,
  триггер `corpus_links_certainty_rule`; старые рёбра остаются `high` без
  причин, пересборки таблицы нет; триггер монотонности версий вопроса
  восстанавливается в форме `COALESCE(MAX(version), 0) + 1`.
- версия 11 мигрирует в 12 одним проходом: создаются append-only таблицы
  `research_questions` и `question_versions` с FK к `corpus_runs`, индексами
  `(question_id, version)` и `(run_id)`, триггерами запрета UPDATE/DELETE/REPLACE,
  монотонности версии и обязательного `answer_sha256`; старые данные не меняются.
- версия 9 мигрирует в 10 одним проходом: `run_selection_log` переходит в ядро
  с FK к `corpus_runs`, колонкой `version`, индексами и триггерами append-only
  и монотонности версий; таблицу пакета пересобирают под четырёхколоночный
  PRIMARY KEY (старые строки получают `version = 1`), а осиротевшие `run_id`
  восстанавливаются манифестом с пометкой `recovered`; ничего не теряется.
- версия 6 мигрирует в 7 одним проходом: создаются самостоятельные FTS5-таблицы
  `corpus_claims_fts` (`text`, `quote`) и `corpus_papers_fts` (`title`,
  `abstract`) с триггерами на `corpus_entities` и пустые индексы бэкфиллятся
  из уже лежащих claim'ов и статей; внешний контент не используется, поэтому
  удаление строки индекса — обычный `DELETE` по `rowid`;
- Миграция идемпотентна и транзакционна: сбой откатывает её целиком.
- База новее пакета и база 0.1 отвергаются `SchemaError`.

## Агентный слой lise-agents (Заход 17)

`packages/lise-agents` (`lise_agents`) — агентный слой над ядром: MCP-инструменты,
tool-calling цикл, транскрипт и аудит. Пакет зависит только от `lise-core` и
stdlib; ядро не импортирует пакет (AST-граница). Запись идёт через те же сервисы
(`lise.service`, `lise.questions`, `lise.decisions`); MCP-обработчики — тонкие
обёртки, отдельного пути записи нет. `SCHEMA_VERSION` не меняется; словари
`lise.decisions` тоже (их значения закреплены SQL-триггером схемы v11).

### lise_agents.types

```python
@dataclass(frozen=True)
class ToolContext:
    store: LiseStore
    artifacts: ArtifactStore | None = None
    run_id: str = ""
    session_id: str = "agent"
    topic_id: str | None = None
    agent: str = "researcher"
    model: str = ""
    prompt_version: str = ""
    schema_sha256: str = ""
    question: str = ""
    domain: str = "biomed"
    seed: str = ""
    temperature: float = 0.0
    call_digest: str = ""
    response_digest: str = ""
    system_fingerprint: str = ""
    cached: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0

@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    data: Any = None
    error: str = ""

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: Mapping[str, Any]
    handler: Callable[[ToolContext, Mapping[str, Any]], Any]

class ToolProvider(Protocol):
    def tool_specs(self) -> tuple[Mapping[str, Any], ...]: ...
    def call_tool(self, name: str, arguments: Mapping[str, Any], *,
                  context: ToolContext | None = None) -> ToolOutcome: ...
```

### lise_agents.framing и lise_agents.prompts

```python
MARKER_STEM = "LISE_DATA"

@dataclass(frozen=True)
class DataEnvelope:
    nonce: str
    def intro(self) -> str: ...
    def wrap(self, field: str, content: str) -> str: ...

def new_envelope() -> DataEnvelope: ...   # 16 random bytes hex
def neutralise(text: str) -> str: ...

FRAMING_VERSION = "lise.agent/1"
UNTRUSTED_DATA_RULES: str
RESEARCHER_PROMPT: str
def build_system_prompt(role_prompt: str, tool_names: Sequence[str]) -> str: ...
def prompt_version(system_prompt: str,
                   tool_specs: Sequence[Mapping[str, Any]]) -> str: ...
```

- Рамка: `[[LISE_DATA nonce=<nonce> field=<field>]]` … `[[END_LISE_DATA nonce=<nonce>]]`;
  `field` — `[A-Za-z0-9_.:-]+`; `neutralise` заменяет все вхождения `LISE_DATA`
  на `lise-data-marker-removed`; `wrap` применяет его к content. Рамка —
  совещательная граница против prompt injection, не авторизационная.
- `build_system_prompt`: роль (или `RESEARCHER_PROMPT`), строка `Available tools:`,
  затем `UNTRUSTED_DATA_RULES` ровно один раз в конце; вхождения хвоста из
  role_prompt удаляются. `prompt_version` — sha256 канонического
  `{framing, system, tools}`[:12].

### lise_agents.tools

```python
class ToolRegistry:
    def register(self, spec: ToolSpec) -> None: ...
    def list_tools(self) -> tuple[ToolSpec, ...]: ...
    def tool_specs(self) -> tuple[dict[str, Any], ...]: ...  # OpenAI function schemas
    def call_tool(self, name: str, arguments: Mapping[str, Any], *,
                  context: ToolContext | None = None) -> ToolOutcome: ...

def build_registry() -> ToolRegistry: ...
```

19 инструментов: `get_corpus_overview`, `search_corpus`, `search_blocks`,
`get_paper`, `read_paper`, `list_paper_claims`, `get_claim`, `list_conflicts`,
`list_hypotheses`, `get_hypothesis`, `get_question`, `list_run_decisions`,
`record_claim`, `record_coverage`, `record_decision`, `create_hypothesis`,
`add_evidence`, `update_hypothesis`, `record_synthesis`. Схемы закрыты
(`additionalProperties: false`); неизвестный инструмент/аргумент, неверный тип,
доменная ошибка — `ToolOutcome(ok=False, error=...)`; traceback наружу не
выходит. Write-инструменты требуют `ToolContext.run_id`. `record_claim` берёт
дословную цитату, считает offsets через `resolve_quote_offsets` по артефакту и
пишет через `attach_claim`; `record_coverage` заполняет
`artifact_sha256`/`schema_sha256`/`prompt_version`/`model` из контекста;
`record_decision` прокидывает digest'ы вызова и токены из контекста;
`record_synthesis` уходит в авторский слой.

### lise_agents.author

```python
CONFIDENCE_LEVELS = ("high", "moderate", "low")

@dataclass(frozen=True)
class Synthesis:
    text: str
    cited_claim_ids: tuple[str, ...] = ()
    hypothesis_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    confidence: str = "moderate"

def record_synthesis(store: LiseStore, *, question_id: str | None,
                     question_text: str, domain: str, topic_id: str | None,
                     synthesis: Synthesis, run_id: str, session_id: str,
                     config_state: Mapping[str, Any],
                     note: str = "") -> dict[str, Any]: ...
```

Синтез — версия ответа вопроса (`question_versions`), а не evidence.
`cited_claim_ids` обязаны существовать и быть claim'ами; их `citation_token`
идут в `cited_tokens`; `corpus_state` собирается из статей этих claim'ов;
`config_state` — `{model, prompt_version, seed, temperature}`. Ответ:
`{question_id, version, answer_sha256, cited_tokens}`; payload ≤ 4096 байт;
все отказы `append_answer` пробрасываются как `ValidationError`.

### lise_agents.mcp

```python
SUPPORTED_PROTOCOL_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18")
SERVER_INFO = {"name": "lise-agents", "title": "lise agent tools", "version": "0.1.0"}

class McpServer:
    def __init__(self, provider: ToolProvider, context: ToolContext, *,
                 instructions: str = "") -> None: ...
    def handle(self, message: Mapping[str, Any]) -> dict[str, Any] | None: ...
    def serve(self, stdin: TextIO, stdout: TextIO) -> None: ...

class McpError(RuntimeError): ...

class McpClient:  # context manager; subprocess over stdio
    def __init__(self, command: Sequence[str], *,
                 cwd: str | Path | None = None,
                 env: Mapping[str, str] | None = None,
                 timeout: float = 60.0) -> None: ...
    def start(self) -> None: ...
    def close(self) -> None: ...
    def request(self, method: str, params: Mapping[str, Any] | None = None) -> Mapping[str, Any]: ...
    def notify(self, method: str, params: Mapping[str, Any] | None = None) -> None: ...
    def initialize(self) -> Mapping[str, Any]: ...
    def list_tools(self) -> tuple[Mapping[str, Any], ...]: ...
    def tool_specs(self) -> tuple[dict[str, Any], ...]: ...
    def call_tool(self, name: str, arguments: Mapping[str, Any], *,
                  context: ToolContext | None = None) -> ToolOutcome: ...
    def list_resources(self) -> tuple[Mapping[str, Any], ...]: ...
    def read_resource(self, uri: str) -> Mapping[str, Any]: ...

def main(argv: Sequence[str] | None = None) -> int: ...
```

- Транспорт: newline-delimited JSON-RPC 2.0 по stdio; stdout — только MCP-сообщения,
  логи в stderr. Поддерживаются `initialize`/`notifications/initialized` и
  stateless-запросы; `ping`, `tools/list`, `tools/call`, `resources/list`,
  `resources/templates/list`, `resources/read`.
- `tools/call` возвращает `{content: [{type: "text", text: JSON}], isError: bool}`;
  неизвестный инструмент/ресурс и битые параметры — JSON-RPC `-32602`;
  `params._meta` (`call_digest`, `response_digest`, `system_fingerprint`,
  `cached`, `prompt_tokens`, `completion_tokens`) подменяет поля `ToolContext`.
- Ресурсы: `lise://corpus/overview`, `lise://questions`, `lise://paper/{id}`,
  `lise://paper/{id}/text`, `lise://claim/{id}`, `lise://hypothesis/{id}`.
- `python -m lise_agents.mcp --db ... --artifacts ...` поднимает сервер над
  `SqliteKernel`/`FileArtifactStore` и `build_registry()`.

### lise_agents.transcript

```python
TRANSCRIPT_FORMAT = "lise.agent/1"

@dataclass(frozen=True)
class ReplayReport:
    ok: bool
    run_id: str
    status: str
    errors: tuple[str, ...]
    answer: Mapping[str, Any] | None = None

def canonical_json(value: Any) -> str: ...
def write_transcript(store: LiseStore, artifacts: ArtifactStore, run_id: str,
                     transcript: Mapping[str, Any]) -> dict[str, Any]: ...
def load_transcript(store: LiseStore, artifacts: ArtifactStore, run_id: str) -> dict[str, Any]: ...
def verify_run(store: LiseStore, artifacts: ArtifactStore, run_id: str) -> ReplayReport: ...
def replay_run(store: LiseStore, artifacts: ArtifactStore, run_id: str) -> dict[str, Any]: ...
```

Транскрипт (`format`, `run_id`, `brief`, `model`, `prompt_version`,
`tool_schema_sha256`, `messages`, `calls`, `tool_calls`, `synthesis`, `status`,
`usage`, `error`, временные метки) кладётся в `ArtifactStore`; манифест с
`transcript_sha256`, `messages_sha256`, `calls_sha256`, `tool_calls_sha256`,
`answer`, `usage`, `status` — в `corpus_runs.payload`. Финализация пишет якорь в
append-only `agent_decisions` (`transcript_sha256`, `manifest_sha256`); повторный
`write_transcript` для того же рана — `ValidationError`. `verify_run` (audit replay)
не вызывает модель и ничего не пишет: сверяет sha артефакта, хеши разделов, якорь
журнала с манифестом, `calls[].response_digest` с assistant-сообщением, пары
tool call/result и их digest'ы, успешный `record_synthesis`, `synthesis` с
`question_versions` и существование `cited_tokens`. `replay_run` возвращает
записанный ответ, claim'ы и гипотезы после успешной верификации. Якорь и хеши
защищают от переписывания через API и рассогласованной подмены, но это не
криптографическая подпись: администратор БД может переписать и журнал.

### lise_agents.agent

```python
class ChatClient(Protocol):
    def complete_chat(self, request: ChatRequest) -> ChatResponse: ...

@dataclass(frozen=True)
class AgentConfig:
    model: str
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""          # исключён из repr
    temperature: float = 0.0
    seed: int | None = None
    reasoning_effort: str = ""
    timeout: float = 120.0
    max_attempts: int = 3
    max_turns: int = 24
    max_tokens: int = 120_000
    max_seconds: float = 900.0
    max_tool_result_chars: int = 30_000

@dataclass(frozen=True)
class Brief:
    question: str
    domain: str = "biomed"
    topic_id: str | None = None
    constraints: tuple[str, ...] = ()
    notes: str = ""

@dataclass(frozen=True)
class AgentResult:
    run_id: str
    status: str          # completed | incomplete | budget_exhausted | failed
    answer: Mapping[str, Any] | None
    transcript_sha256: str
    usage: Mapping[str, int]
    error: str = ""

class ResearchAgent:
    def __init__(self, store: LiseStore, artifacts: ArtifactStore,
                 client: ChatClient, provider: ToolProvider, *,
                 config: AgentConfig, session_id: str = "agent",
                 role: str = "researcher",
                 role_prompt: str | None = None) -> None: ...
    def run(self, brief: Brief, *, run_id: str | None = None) -> AgentResult: ...
```

- Ран регистрируется в `corpus_runs` до первого вызова модели; `run_id` по
  умолчанию `agent-<16 hex>`, переданный существующий id — `ValidationError`.
  Все модельные строки (content, tool call id/name/arguments, brief) редактируются
  от API-ключа до записи в транскрипт и в tool-сообщения; неожиданная ошибка
  финализирует транскрипт со статусом `failed`.
- Системный промпт — `build_system_prompt(role_prompt or RESEARCHER_PROMPT, ...)`;
  user-сообщение — доверенный operator brief. Результаты инструментов
  оборачиваются в nonce-рамку: один `DataEnvelope` на assistant-turn,
  `intro()` в первом tool-сообщении, `wrap("tool:" + name, JSON)` в каждом.
- Завершение: обязательный `record_synthesis`; финальный текст без синтеза —
  один nudge, затем `incomplete`; исчерпание turns/tokens/seconds —
  `budget_exhausted` (или `completed`, если синтез уже записан); ошибка модели —
  `failed` с вырезанным ключом, транскрипт всё равно пишется.
- CLI: `lise-agents mcp`, `lise-agents run`, `lise-agents replay`; ключ берётся
  из env (`LISE_LLM_API_KEY` по умолчанию) и не печатается.

## Вне контракта

Вне ядра остаются агентский цикл и MCP-слой (они живут в отдельном пакете
`lise-agents`, см. раздел выше), очередь задач, UI, песочница исполнения кода и
внешние сервисы, не перечисленные в L0. Минимальный транспорт модели
(`lise.llm`, включая tool-calling `complete_chat`) входит в ядро как единственный
POST-путь; оркестрация и цикл — нет. Сетевой инжест теперь часть пакета
(`lise.ingest`), но только детерминированный: извлечение claim/method, фасеты и
любые LLM-шаги остаются на хосте.

Не реализовано и не обещается этим контрактом: разбор PDF и HTML полного
текста (детерминированного парсера с картой смещений пока нет — полный текст
берётся из JATS Europe PMC и PMC OA), Semantic Scholar API (CC BY-NC), внешние
KG и лабораторные данные. Появление любого нового источника или парсера
требует изменения контракта.
