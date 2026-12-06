# Shared implementation contract — Заходы 5 и 6 (2026-12-06)

This note is the single source of truth for the parallel implementation of
`packages/lise-bio` and `packages/lise-web`. It fixes public names, JSON
shapes, write scopes and gates so that three agents can work in three
worktrees without renegotiating interfaces. It is a working note, not a
contract with users: the user-facing contract is `CONTRACT.md` (core) plus the
roadmap section of the corresponding заход.

Если факты в дереве расходятся с этой запиской — правда в дереве; расхождение
фиксируется в §6 роадмапа и в этом файле одним коммитом.

## 0. Правила работы

- Каждый исполнитель работает **только в своём git worktree** под
  `.worktrees/`; главное дерево не трогать. Свой коммит — conventional
  commit на английском, один заход = один-два коммита.
- Общие файлы уже подготовлены лидом и НЕ меняются исполнителями:
  `pyproject.toml`, `AGENTS.md`, `.gitignore`,
  `tests/test_architecture_boundaries.py`, `uv.lock`, роадмап, `CONTRACT.md`.
  Если без правки не обойтись — сначала сообщить лиду, не менять молча.
- Сеть разрешена только на этапе подготовки фикстур (скачать и заморозить
  открытые ответы API). В тестах и в демо-стенде сети быть не должно.
- TDD: сначала падающий тест, затем минимальная реализация; каждое новое
  правило отказа покрыто негативным тестом.
- Гейты обязаны быть зелёными в worktree:
  `ruff check`, `ruff format --check`, `mypy <свой src>`,
  `pytest <свои tests>`. Для фронтенда: `npx tsc --noEmit`, `npm run build`.
- Отчёт исполнителя: что сделано, точные команды гейтов и их вывод, известные
  ограничения, commit hash. Без «выглядит правильно».

## 1. Заход 5 — `lise-bio`

### 1.1. Публичные имена (стабильные, их ждёт Заход 6)

```python
# lise_bio.models
LICENSE_ALLOWLIST: frozenset[str]
SOURCE_DBS: frozenset[str]           # uniprot, pdb_alphafold, ensembl_orthologs, chembl
FACET_KINDS: frozenset[str]          # protein_domains, structure_confidence,
                                     # ortholog_conservation, bioactivity_panel
CURIE_PATTERN: re.Pattern[str]
class DbFact:                        # frozen dataclass, exact fields below
    subject_curie: str
    source_db: str
    source_release: str
    record_uri: str
    record_sha256: str
    license: str
    facet_kind: str
    summary: str
    structured_data: Mapping[str, Any]
    def as_dict(self) -> dict[str, Any]
    @property
    def fact_key(self) -> str        # f"{source_db}:{record_sha256}:{facet_kind}"
class WetLabRiskFlag:                # frozen dataclass
    severity: str                    # "high" | "medium" | "info"
    kind: str
    summary: str
    supporting_claims: tuple[str, ...] = ()
    supporting_db_facts: tuple[str, ...] = ()
    def as_dict(self) -> dict[str, Any]
class LicenseError(ValidationError): ...
class RecordIntegrityError(ValidationError): ...

# lise_bio.transport
class BioTransport(Protocol):
    def fetch(self, source_db: str, curie: str) -> bytes: ...
class DirectoryTransport:            # read-only frozen fixtures under <root>/<source_db>/<file>
    def __init__(self, root: Path) -> None
class MappingTransport:              # in-memory: {(source_db, curie): bytes}
    def __init__(self, records: Mapping[tuple[str, str], bytes]) -> None
def fixture_root() -> Path           # package data dir with frozen records

# lise_bio.adapters.{uniprot,structure,orthologs,chembl}
class UniProtAdapter:      source_db="uniprot";          facet_kind="protein_domains"
class StructureAdapter:    source_db="pdb_alphafold";    facet_kind="structure_confidence"
class OrthologAdapter:     source_db="ensembl_orthologs";facet_kind="ortholog_conservation"
class ChEMBLAdapter:       source_db="chembl";           facet_kind="bioactivity_panel"
# Each adapter: __init__(transport, *, release: str | None = None)
#   .curie_prefixes: tuple[str, ...]
#   .record(curie) -> RawRecord      # envelope parsed, digest verified
#   .facts(curie) -> tuple[DbFact, ...]
class RawRecord:                     # frozen dataclass
    source_db: str; source_release: str; license: str; record_uri: str
    sha256: str; payload: Mapping[str, Any]; raw: bytes

# lise_bio.bus
class BioDbBus:
    def __init__(self, sources: Sequence[BioSource] | None = None, *,
                 transport: BioTransport | None = None,
                 artifact_store: ArtifactStore | None = None,
                 cache_dir: Path | None = None) -> None
    def enrich_entities(self, curies: Sequence[str]) -> tuple[DbFact, ...]

# lise_bio.auditor
class PreWetLabAuditor:
    def audit(self, store: LiseStore, *, topic_id: str | None = None,
              target_organism: str = "NCBITaxon:9606",
              db_facts: Sequence[DbFact]) -> tuple[WetLabRiskFlag, ...]
```

`__init__.py` re-exports `DbFact`, `WetLabRiskFlag`, `BioDbBus`,
`PreWetLabAuditor`, `LicenseError`, `RecordIntegrityError`.

### 1.2. Замороженные записи

The record is the **fixture file bytes**; its sha256 is `record_sha256` and the
bus stores exactly those bytes in the `ArtifactStore` under that digest. The
`DbFact.record_uri` stays the upstream database URI from the envelope (a
reviewer needs it); the artifact address is the digest itself. Envelope:

```json
{
  "source_db": "uniprot",
  "source_release": "2026_05",
  "license": "CC-BY-4.0",
  "record_uri": "https://rest.uniprot.org/uniprotkb/P23804.json",
  "fetched_at": "2026-12-06T00:00:00Z",
  "upstream_sha256": "...",
  "payload": { }
}
```

Fixtures live under `packages/lise-bio/src/lise_bio/data/fixtures/<source_db>/`
(one JSON per curie, file name = curie with `:` replaced by `_`), with
`SOURCES.json` listing every file: upstream URL, fetched_at, upstream_sha256,
release, licence, and a one-line note on what was trimmed. Every file must be
listed and its sha256 equal to the file's bytes. Never invent API data:
download it, trim it, keep `SOURCES.json` honest.

Minimum fixture set for the gate scenario (mouse → human transfer):
- UniProt: mouse `P23804` (Mdm2) and human `Q00987` (MDM2) — domains,
  active/binding sites, PTMs, subcellular location.
- AlphaFold/PDB: human `AF-Q00987-F1` + an experimental MDM2 structure
  (e.g. `1YCR`), resolution and pLDDT at the p53-binding site.
- Ensembl orthologs: `ENSMUSG00000020184` ↔ `ENSG00000135679` with both
  protein sequences, source/target taxon, percent identity; the adapter
  computes site conservation itself with a deterministic global alignment
  (Needleman–Wunsch or equivalent, no external deps).
- ChEMBL: a small molecule from the MDM2 literature (Nutlin-3 family or an
  equally well-documented MDM2 inhibitor) with Kd/Ki/IC50 values against
  MDM2 and at least one off-target (MDM4) measured in the same assay panel.

### 1.3. Валидация и лицензионный гейт

`DbFact` refuses (all `ValidationError`): empty subject/release/uri/summary;
sha256 not 64 lowercase hex; unknown `source_db`/`facet_kind`; licence not in
`LICENSE_ALLOWLIST`; non-JSON-serialisable `structured_data`; payload over
4 KiB when canonicalised (bulk data stays in the artifact store, not in the
fact). Allowed licences: at minimum `CC0-1.0`, `CC-BY-4.0`, `CC-BY-SA-3.0`,
`CC-BY-SA-4.0`, `Public Domain`, `Ensembl-No-Restriction`; `unknown`,
`proprietary`, `CC-BY-NC-*` are refused with
`LicenseError`. The gate runs in `BioDbBus.enrich_entities` **before** any
fact is returned, and the negative tests feed a closed licence and a broken
digest through the bus.

Cache: `cache_dir` stores `<source_db>/<curie>.json` envelopes. A cache hit
re-verifies both the wrapper digest and the envelope's own `record_sha256`; a
corrupt cache raises `RecordIntegrityError` (never silently refetches, because
that hides corruption). A missing cache entry is fetched, verified, stored in
the artifact store, then cached as an envelope. Every parsed payload must
identify the entity that was requested: when the payload's primary accession
(or molecule id) differs from the requested CURIE, the record is refused with
`RecordIntegrityError` — a record of the mouse protein must never become a fact
about the human one.
`enrich_entities` deduplicates curies preserving input order, returns facts in
`(adapter order, curie order, facet_kind)` order, and skips curies whose prefix
no adapter claims (documented; no exception for foreign CURIEs).

### 1.4. Аудитор (детерминированные правила, без модели)

`PreWetLabAuditor.audit` reads the corpus once (claims + contexts + entities of
the topic/run scope), derives the model organism from `StudyContext.system`
(mouse/Mus musculus → `NCBITaxon:10090`, rat → 10116, zebrafish → 7955; human →
9606), and raises flags only when source taxon ≠ `target_organism`:

| kind | severity | rule |
|---|---|---|
| `ortholog_site_mismatch` | high | an ortholog fact has a residue that differs at an annotated active/binding site (UniProt features) |
| `ortholog_domain_divergence` | medium | the functional domain/region that carries the target pocket is not fully conserved (annotated domain/region residues differ; the real MDM2 mouse→human case) |
| `off_target_activity` | high if Kd/Ki/IC50/EC50 ≤ working concentration; medium if ≤ 10× working concentration | a ChEMBL assay names a target different from the audited target and is active in the working dose window; only measurements with relation `=` count, and the rule is skipped when the intended target's UniProt facts are absent (the on-target cannot be excluded) |
| `dosage_not_comparable` | info | the regime is a mass-per-kg dose, not a concentration; no selectivity verdict is drawn from it |
| `unreachable_localization` | medium | target's subcellular location is inaccessible to the inferred modality (an antibody/peptide against a strictly intracellular target) |
| `low_structure_confidence` | medium | pLDDT < 70 in a window around the target site |
| `no_experimental_structure` | info | only an AlphaFold model is available |
| `ortholog_missing` | info | no ortholog record for a species pair |

Working concentration comes from `StudyContext.dosage_regime` (nM/µM/mM;
`µ`/`u` both accepted). When several numeric concentrations exist, the auditor
uses the maximum one (worst-case exposure) rather than lexicographic order; a
test pins that rule. A mass-per-kg dose is not silently compared with an
in-vitro concentration: it yields an `info` note, not a selectivity verdict.
Ortholog facts whose target taxon is not the requested target organism are not
used for a transfer flag; taxon ids are compared as integers.
Every flag carries the claim ids and fact keys it rests on; sorting is stable
(severity high→medium→info, then kind, then summary).

### 1.5. Ворота и тесты Захода 5

- `ruff check`, `ruff format --check`, `mypy packages/lise-bio/src`.
- `pytest packages/lise-bio/tests -q` — at least 45 tests, including:
  model validation (each refusal), licence gate, digest tamper, cache tamper,
  each adapter against a fixture, alignment/site conservation, concentration
  parsing, all auditor rules (positive and negative), end-to-end mouse→human
  scenario that verifies every `record_sha256` against the artifact store, and
  a socket guard proving zero network calls during the suite.
- Report `docs/reports/2026-12-06-z5-bio-bus.md` by `docs/reports/TEMPLATE.md`
  with honest `mode: offline_replay`, `n=1 deterministic scenario`, counts of
  fixtures/facts/flags and the exact gate commands. No invented medians.
- Package README and a short `docs/notes/2026-12-06-z5-bio-notes.md` with the
  upstream retrieval recipe and limits.

## 2. Заход 6 — `lise-web`

### 2.1. Раскладка

```
packages/lise-web/
  pyproject.toml            # lead already created; backend may edit deps only with lead
  src/lise_web/             # backend (owner: web-be)
    app.py                  # create_app(services) -> FastAPI
    services.py             # WebServices: store, artifacts, swarm, bio, demo flag
    runs.py                 # run registry + SSE event bus
    views.py                # read models (matrix, contexts, prisma, excerpt)
    demo.py                 # demo stand CLI (seeds the deterministic corpus)
    demo_data/              # deterministic demo corpus + bio records
  tests/                    # pytest + TestClient (owner: web-be)
  frontend/                 # Vite + React + TS (owner: web-fe)
    src/, index.html, package.json, tsconfig.json, vite.config.ts
    e2e/                    # Playwright spec + config (owner: web-fe)
```

Backend only exposes JSON/SSE/bytes; it never renders HTML except serving the
built `frontend/dist` at `/` when present. The client never computes
contradictions, evidence filters or offsets.

### 2.2. HTTP/SSE контракт

All errors are JSON `{"detail": ...}`; `404` for unknown run/paper/topic,
`400` for an invalid span, `409` for an artifact whose digest does not match,
`422` for invalid bodies (FastAPI default is accepted).

- `GET /api/health` → `{"status":"ok","version":"0.1.0","demo":bool}`.
- `GET /api/demo` → `{"question": str, "topic_id": str, "paper_ids": [str],
  "bio_curies": [str], "target_organism": str}`; 404 in non-demo mode.
- `POST /api/runs` body: `question` (1..2000 chars), `domain` (default
  `biomed`), `year_from`/`year_to` (int|null), `max_abstracts` (1..300),
  `max_fulltexts` (1..40), `token_budget` (1_000..500_000), optional
  `paper_ids`. → `201 {"run_id","status":"running","plan":{...}}`.
- `GET /api/runs` → `{"runs":[{run_id,question,status,created_at}]}`, newest first.
- `GET /api/runs/{run_id}` → run summary: `run_id,status,question,plan,
  created_at,finished_at,error,prisma,spend,counters,topic_id,manifest_sha256`.
  `prisma` carries the derived funnel `identified,screened,eligible,included`
  (server-derived from run_selection_log: identified = pool size, screened =
  identified minus retracted/year exclusions, eligible = abstract_triage +
  deep_read + section_zoom, included = papers with at least one claim) plus
  `stages` = raw `{stage: count}` map and `summary` = same raw counts.
- `GET /api/runs/{run_id}/events` → `text/event-stream`; frames:
  `id: <seq>` + `event: wave` + `data: {"stage":...,"message":...,"counters":{...}}`
  for Wave 0/1/2, then `event: done` with `{"status":"completed","run_id":...}`
  (or `event: error`). A client may connect late: all past frames replay first
  and support `Last-Event-ID`. Heartbeat comment every 15 s while waiting.
- `GET /api/runs/{run_id}/matrix?evidence=all|full_text` →
  `{"run_id","evidence","tiers":{"full_text":n,"abstract":n},
  "summary":{verdict:count},"pairs":[{verdict,axes:[str],reason,
  "a":ClaimRef,"b":ClaimRef,"proof":ProofRef|null}]}`.
  `ClaimRef = {claim_id,citation_token,quote,quote_offsets:[start,end],text,
  locator,evidence_tier,facets,context_id,
  paper:{paper_id,title,year,doi,pmid,pmcid,is_retracted}}`.
  `summary` keys are the actual conflict verdicts (`contradiction`,
  `conditional_divergence`) plus `"pairs"` (total); each pair also carries an
  optional `group` string computed on the server (system · outcome · study
  type). `proof` is exactly `{a_citation,b_citation,verdict,axes:{axis:"a | b"},
  chain:[[axisSide,kind,curie],...],evidence_tiers:[...]}` or null.
  Filtering by `full_text` keeps pairs where both tiers are full text; the
  filtering happens on the server.
- `GET /api/runs/{run_id}/contexts` → `{"contexts":[StudyContextRef]}` with
  `context_id,paper,name,system,study_type,intervention,comparator,
  dosage_regime,assay_method,sample_size,pitfalls,locator,quote,quote_offsets`.
- `GET /api/runs/{run_id}/falsification` → `{"available":bool, ...stored payload}`
  where the stored payload is exactly `lise.falsify.report_falsification`:
  `hypothesis_id,hypothesis,model,prompt_version,claims_seen,
  counterexamples:[{claim_id,citation_token,relation,text,justification}],
  limitation:str|null,test:str`; `available:false` carries no invented fields,
  but a `reason` string is allowed when the server honestly explains an empty
  state (for example, no claims match the hypothesis).
- `GET /api/runs/{run_id}/prisma` → `{"summary":{stage:count},"rows":[
  {paper_id,title,year,stage,reason,score}]}`.
- `GET /api/runs/{run_id}/bio` → `{"enabled":bool,"target_organism":str,
  "curies":[str],"facts":[DbFact.as_dict()],"flags":[WetLabRiskFlag.as_dict()]}`.
- `GET /api/papers/{paper_id}/excerpt?start=&end=&pad=160` →
  `{"paper":{paper_id,title,year,doi,pmid,pmcid,license,allowed_use,
  is_retracted,retraction_checked_at,artifact_sha256},
  "start","end","quote","context_start","context_end","context_text",
  "artifact_chars","locator","claims":[ClaimRef]}`.
  Strict: integers, `0 <= start < end <= artifact_chars`, `quote ==
  text[start:end]`, artifact bytes hash to `paper.artifact_sha256`; otherwise
  400/404/409. `pad` is clamped to `0..2000`. The drawer highlights exactly
  `[start,end]` inside `context_text`; the only client arithmetic is
  `start-context_start`, and the client asserts `quote == claim.quote` before
  rendering a highlight.
- `GET /api/topics/{topic_id}/bibtex` → `text/plain; charset=utf-8`.
- `GET /api/topics/{topic_id}/pack` → `application/gzip`, attachment
  `<topic_id>.lise-pack.tar.gz`.
- CORS: only `http://localhost:5173` and `http://127.0.0.1:5173`.
- Static: `/` and any non-`/api` path serve `frontend/dist/index.html`
  (SPA fallback) when the build exists; otherwise `/` returns a small JSON hint.

Run registry: one asyncio task per run, events kept in memory (bounded), replay
from the first event for late clients, no duplicate completion frames, graceful
error frame. Concurrent runs allowed; identical questions get the swarm's own
unique run ids.

### 2.3. Демо-стенд (обязателен для E2E)

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo --host 127.0.0.1 --port 8765 \
  --workdir .lise-web-demo [--no-browser] [--reset]
```

- Deterministic, offline, no LLM key: seeds a `SqliteKernel` + `FileArtifactStore`
  from `src/lise_web/demo_data/` and runs the real `ResearchSwarm` with a
  deterministic in-process extractor/falsifier (prepared JSON, quotes matched
  to the seeded artifacts). Reset by default so every launch starts clean.
- Demo corpus: 8 papers (one retracted, one outside the year window, one
  abstract-length, a support/refute pair for the matrix, a mouse study with
  `StudyContext` and dosage), a topic, entity CURIEs for the bio tab, and bio
  records via `lise_bio` `MappingTransport` (facts + at least one high flag).
- `GET /api/demo` returns the question/topic/curies; the frontend prefills it.
- Prints exactly one line `LISE_WEB_READY http://127.0.0.1:<port>` after the
  server is accepting requests; exits cleanly on SIGINT/SIGTERM.

### 2.4. Frontend (Vite + React + TS)

- UI copy is Russian (the product language); scientific identifiers, DOIs,
  gene/protein names and standard assay terms stay in English. No UI
  framework, no router, no state library, no fetch wrapper dependency:
  React + TS + plain CSS + `@playwright/test` (dev only). `strict` TS.
- Layout: top bar (lowercase `lise` wordmark, run state, paper/void theme
  toggle); left rail 320–360 px with the question form, wave telemetry, PRISMA
  funnel, spend/resume/rejections, run history; right workspace with tabs
  `Дельта-матрица`, `Pre-Wet-Lab & BioDB`, `Фальсификатор`, `PRISMA & Экспорт`.
- Matrix: grouped rows by system × outcome × study type, verdict as a coloured
  left rule + text, axes as small chips, evidence badges (`full_text` /
  `abstract`), server-side filter `all|full_text`, click opens the drawer.
- Pre-Wet-Lab: `StudyContext` cards (model, dose, assay, pitfalls) and
  `WetLabRiskFlag` groups; facts table with release, licence, short sha and a
  verified badge; a DB fact is never styled as a claim.
- Falsifier: counterexamples + decisive test; explicit unavailable state.
- PRISMA: funnel counts + full inclusion/exclusion table with reasons; BibTeX
  and pack downloads.
- Provenance Drawer: right sheet, renders `context_text` with the exact
  `quote` span highlighted (offsets are server-provided), claim quote, offsets,
  citation token, paper metadata, retraction state, context card and proof
  chain. Escape closes, focus returns to the trigger, focus is trapped inside.
- A11y: WCAG AA (≥ 4.5:1 for text, ≥ 3:1 for large text/graphics) verified by a
  checked token table or automated contrast test; keyboard-only path through
  tabs, matrix rows and drawer; visible focus ring; `aria-live` for telemetry;
  `prefers-reduced-motion` respected; 44×44 px pointer targets.
- States: empty, loading (skeleton, no spinner-only), error with a next action,
  disconnected SSE with retry; no horizontal scrolling at 1280/1440 and a
  single-column fallback below 1100 px.
- Brand: follow the established lise identity (lowercase wordmark, Instrument
  Sans / Switzer, paper default, void option, one signal accent; green=supports,
  red=refutes, neutral grey). Vendor OFL font files into `frontend/src/assets`
  (no runtime font CDN) or use the documented fallback stack. The design must
  be its own lab workbench, not a copy of `ui/app.html` (local mock).
- E2E (Playwright, against the demo server serving the production build):
  submit question → Wave 1 telemetry appears → matrix renders → tab Pre-Wet-Lab
  shows a high risk flag → click a pair opens the drawer and the highlighted
  text equals the claim quote (read `data-quote` and compare with API data) →
  filter switches counts → keyboard: Tab/Enter opens, Escape closes, focus
  returns → no `console.error`/`pageerror`, no 5xx responses. Store
  screenshots under `frontend/e2e/artifacts/` (gitignored) and report paths.

### 2.5. Ворота Захода 6

- `pytest packages/lise-web/tests -q` — backend: every endpoint, SSE replay,
  strict excerpt validation (bad span, tampered artifact, unknown paper),
  matrix filter equivalence, pack/bibtex downloads, 404/400/409 paths.
- `npx tsc --noEmit`, `npm run build`, `npx playwright test` (all green,
  zero console errors, zero 5xx).
- Live stand check by the lead: demo server + browser + all edge cases; the
  final report records the exact URL, viewport sizes and screenshots.

## 3. Порядок и зависимости

1. Lead: scaffolding (done) → spawn bio + frontend research.
2. Bio lands → lead merges → spawn web backend (bio fixtures available).
3. Frontend develops in parallel against this contract (mock data allowed,
   removed before merge) → lead merges backend + frontend.
4. Lead runs live E2E, fixes UI/UX, then reviews: Hy4 Flash max on a clean
   context, Mimo V2.6 Pro max (both read-only, narrow diff + gates).
5. Fix passes → full Contour A across the workspace → roadmap/CONTRACT/reports
   → final commit.
