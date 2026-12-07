"""SQLite kernel: one durable connection, schema migrations and lock discipline."""

from __future__ import annotations

import contextlib
import json
import math
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from lise.matching import CorpusNames
from lise.models import canonical_identifiers, identity_key

if TYPE_CHECKING:
    from lise.store import CorpusStore

__all__ = [
    "MIGRATIONS",
    "SCHEMA_VERSION",
    "DuplicateKeyError",
    "LiseStore",
    "SchemaError",
    "SqliteKernel",
]

SCHEMA_VERSION = 13

#: One step of a migration: a statement, or Python work the SQL cannot express.
MigrationStep = str | Callable[[sqlite3.Connection], None]


class SchemaError(RuntimeError):
    """The database schema is incompatible with this version of lise."""


class DuplicateKeyError(RuntimeError):
    """An entity with the same canonical identity already exists.

    The store raises this instead of the driver exception, so the service layer
    does not have to know whether it sits on SQLite or Postgres.
    """


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def _amount(value: float) -> float:
    """A spend amount: finite and non-negative, because NaN lands in SQLite as NULL."""
    amount = float(value)
    if not math.isfinite(amount) or amount < 0:
        raise ValueError(f"spend must be a finite non-negative number, got {value!r}")
    return amount


#: The one projection every run reader decodes, so list and get cannot drift.
_RUN_COLUMNS = "id, created_at, model, prompt_version, knowledge_cutoff, seed, spend_usd, payload"


def _run_row(row: sqlite3.Row) -> dict[str, Any]:
    """Decode one corpus_runs row into the run record both readers return."""
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "model": row["model"],
        "prompt_version": row["prompt_version"],
        "knowledge_cutoff": row["knowledge_cutoff"],
        "seed": row["seed"],
        "spend_usd": float(row["spend_usd"]),
        "payload": json.loads(row["payload"]),
    }


# Every statement is idempotent, so opening a database twice is a no-op. The
# corpus tables and the FTS5 index/triggers follow the external-content layout:
# FTS5 keys on an integer rowid, while entity ids are TEXT uuids.
V1_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS schema_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  version INTEGER NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  session_id TEXT,
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS session_facts (
  session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  revision INTEGER NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (session_id, kind, revision)
)""",
    """CREATE TABLE IF NOT EXISTS corpus_topics (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  question TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS corpus_entities (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  topic_id TEXT,
  session_id TEXT,
  created_at TEXT NOT NULL,
  payload TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_topic ON corpus_entities (topic_id)",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_session ON corpus_entities (session_id)",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_kind ON corpus_entities (kind)",
    """CREATE TABLE IF NOT EXISTS corpus_links (
  src_id TEXT NOT NULL REFERENCES corpus_entities(id),
  dst_id TEXT NOT NULL REFERENCES corpus_entities(id),
  rel TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  reviewer_id TEXT NOT NULL DEFAULT 'agent',
  created_at TEXT NOT NULL,
  PRIMARY KEY (src_id, dst_id, rel)
)""",
    """CREATE TABLE IF NOT EXISTS corpus_hypothesis_versions (
  hypothesis_id TEXT NOT NULL REFERENCES corpus_entities(id),
  version INTEGER NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  evidence_count INTEGER NOT NULL DEFAULT 0,
  actor TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (hypothesis_id, version)
)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS corpus_entities_fts USING fts5(
  payload,
  content='corpus_entities',
  content_rowid='rowid',
  tokenize="unicode61 remove_diacritics 2"
)""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_ai AFTER INSERT ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(rowid, payload) VALUES (new.rowid, new.payload);
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_ad AFTER DELETE ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(corpus_entities_fts, rowid, payload) VALUES('delete', old.rowid, old.payload);
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_au AFTER UPDATE ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(corpus_entities_fts, rowid, payload) VALUES('delete', old.rowid, old.payload);
  INSERT INTO corpus_entities_fts(rowid, payload) VALUES (new.rowid, new.payload);
END""",
)


def _backfill_v2(conn: sqlite3.Connection) -> None:
    """Key the rows written before schema v2 and index their identifiers.

    An older database may already hold duplicates of the same paper. The first
    row keeps the dedupe key, the rest stay unkeyed so a human can merge them;
    nothing is deleted and no quote is touched.
    """
    rows = conn.execute("SELECT id, kind, payload FROM corpus_entities").fetchall()
    for row in rows:
        payload = json.loads(row["payload"])
        key = identity_key(row["kind"], payload)
        if key is not None:
            # A pre-v2 database may already hold duplicates: the first row keeps
            # the key, the rest stay unkeyed until a human merges them.
            with contextlib.suppress(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE corpus_entities SET dedupe_key = ? WHERE id = ?", (key, row["id"])
                )
        if row["kind"] == "paper":
            for scheme, value in canonical_identifiers(payload).items():
                conn.execute(
                    "INSERT OR IGNORE INTO paper_identifiers"
                    " (scheme, value, paper_id, created_at) VALUES (?, ?, ?, ?)",
                    (scheme, value, row["id"], _now()),
                )


# Schema v2 closes the provenance and identity holes of the embedded core:
# a quote can be checked against a content-addressed artifact, a paper is
# identified by a canonical key instead of a fresh uuid, and every run that
# produced knowledge leaves a manifest behind.
V2_STATEMENTS: tuple[MigrationStep, ...] = (
    "ALTER TABLE corpus_entities ADD COLUMN dedupe_key TEXT",
    "ALTER TABLE corpus_entities ADD COLUMN run_id TEXT",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_corpus_entities_dedupe
  ON corpus_entities (dedupe_key) WHERE dedupe_key IS NOT NULL""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_run ON corpus_entities (run_id)",
    """CREATE TABLE IF NOT EXISTS paper_identifiers (
  scheme TEXT NOT NULL,
  value TEXT NOT NULL,
  paper_id TEXT NOT NULL REFERENCES corpus_entities(id),
  created_at TEXT NOT NULL,
  PRIMARY KEY (scheme, value)
)""",
    "CREATE INDEX IF NOT EXISTS idx_paper_identifiers_paper ON paper_identifiers (paper_id)",
    """CREATE TABLE IF NOT EXISTS corpus_artifacts (
  sha256 TEXT PRIMARY KEY,
  uri TEXT NOT NULL,
  chars INTEGER NOT NULL,
  bytes INTEGER NOT NULL,
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS corpus_runs (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  prompt_version TEXT NOT NULL DEFAULT '',
  knowledge_cutoff TEXT NOT NULL DEFAULT '',
  seed TEXT NOT NULL DEFAULT '',
  spend_usd REAL NOT NULL DEFAULT 0,
  payload TEXT NOT NULL DEFAULT '{}'
)""",
    "ALTER TABLE audit ADD COLUMN run_id TEXT",
    "ALTER TABLE corpus_hypothesis_versions ADD COLUMN run_id TEXT",
    _backfill_v2,
)


def _backfill_published_at(conn: sqlite3.Connection) -> None:
    """Copy the ISO date out of each payload; anything else is an unknown date."""
    conn.execute(
        "UPDATE corpus_entities SET published_at = CASE"
        " WHEN json_valid(payload)"
        " AND date(substr(json_extract(payload, '$.published_at'), 1, 10))"
        " = substr(json_extract(payload, '$.published_at'), 1, 10)"
        " THEN substr(json_extract(payload, '$.published_at'), 1, 10)"
        " ELSE NULL END"
        " WHERE published_at IS NULL"
    )


# Schema v3 makes a link a fact with a history: a later judgement appends a
# version instead of overwriting the one before it, and the database itself
# refuses to rewrite or drop a row.
V3_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE corpus_links_v3 (
  src_id TEXT NOT NULL REFERENCES corpus_entities(id),
  dst_id TEXT NOT NULL REFERENCES corpus_entities(id),
  rel TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  reviewer_id TEXT NOT NULL DEFAULT 'agent',
  run_id TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (src_id, dst_id, rel, version)
)""",
    """INSERT INTO corpus_links_v3
  (src_id, dst_id, rel, version, confidence, reviewer_id, run_id, created_at)
SELECT src_id, dst_id, rel, 1, confidence, reviewer_id, NULL, created_at
FROM corpus_links""",
    "DROP TABLE corpus_links",
    "ALTER TABLE corpus_links_v3 RENAME TO corpus_links",
    """CREATE INDEX IF NOT EXISTS idx_corpus_links_dst
  ON corpus_links (dst_id, src_id, rel, version)""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_no_update
BEFORE UPDATE ON corpus_links BEGIN
  SELECT RAISE(ABORT, 'corpus_links is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_no_delete
BEFORE DELETE ON corpus_links BEGIN
  SELECT RAISE(ABORT, 'corpus_links is append-only: delete');
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_no_duplicate_version
BEFORE INSERT ON corpus_links
WHEN EXISTS (
  SELECT 1 FROM corpus_links
  WHERE src_id = NEW.src_id AND dst_id = NEW.dst_id AND rel = NEW.rel
    AND version = NEW.version
)
BEGIN
  SELECT RAISE(ABORT, 'corpus_links is append-only: version exists');
END""",
    "ALTER TABLE corpus_entities ADD COLUMN published_at TEXT",
    _backfill_published_at,
    """CREATE INDEX IF NOT EXISTS idx_corpus_entities_kind_published
  ON corpus_entities (kind, published_at)""",
)

# Schema v4 gives every new edge a reason and a provenance pointer. Legacy
# rows keep NULL: no backfill can honestly reconstruct why they were written.
V4_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE IF NOT EXISTS corpus_entity_names (
  type TEXT NOT NULL,
  name TEXT NOT NULL,
  node_id TEXT NOT NULL REFERENCES corpus_entities(id),
  created_at TEXT NOT NULL,
  PRIMARY KEY (type, name)
)""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entity_names_node ON corpus_entity_names (node_id)",
    "ALTER TABLE corpus_links ADD COLUMN justification TEXT",
    "ALTER TABLE corpus_links ADD COLUMN source TEXT",
    "ALTER TABLE corpus_links ADD COLUMN resolve_method TEXT",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_require_provenance
BEFORE INSERT ON corpus_links
WHEN NEW.justification IS NULL OR trim(NEW.justification) = ''
  OR NEW.source IS NULL OR trim(NEW.source) = ''
BEGIN
  SELECT RAISE(ABORT, 'corpus_links requires non-empty justification and source');
END""",
)

# Schema v5 dates an edge by the paper that asserted it. The bounds live on
# links because an assertion, not a canonical entity, has a lifetime. The
# backfill prefers the edge's source, then the claim's claim_of paper for rows
# written before the source column existed; an unusable date stays NULL.
V5_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE corpus_links_v5 (
  src_id TEXT NOT NULL REFERENCES corpus_entities(id),
  dst_id TEXT NOT NULL REFERENCES corpus_entities(id),
  rel TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  reviewer_id TEXT NOT NULL DEFAULT 'agent',
  run_id TEXT,
  created_at TEXT NOT NULL,
  justification TEXT,
  source TEXT,
  resolve_method TEXT,
  valid_from TEXT CHECK (valid_from IS NULL OR valid_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  valid_to TEXT CHECK (valid_to IS NULL OR valid_to GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  PRIMARY KEY (src_id, dst_id, rel, version),
  CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from)
)""",
    """INSERT INTO corpus_links_v5
  (src_id, dst_id, rel, version, confidence, reviewer_id, run_id, created_at,
   justification, source, resolve_method, valid_from, valid_to)
SELECT l.src_id, l.dst_id, l.rel, l.version, l.confidence, l.reviewer_id,
       l.run_id, l.created_at, l.justification, l.source, l.resolve_method,
       COALESCE(
         (SELECT p.published_at FROM corpus_entities AS p
           WHERE p.id = l.source
             AND p.published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
         (SELECT p.published_at FROM corpus_links AS co
            JOIN corpus_entities AS p ON p.id = co.dst_id
          WHERE co.src_id IN (l.src_id, l.dst_id) AND co.rel = 'claim_of'
            AND p.published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
          ORDER BY co.version DESC LIMIT 1)
       ),
       NULL
FROM corpus_links AS l""",
    "DROP TABLE corpus_links",
    "ALTER TABLE corpus_links_v5 RENAME TO corpus_links",
    """CREATE INDEX IF NOT EXISTS idx_corpus_links_dst
  ON corpus_links (dst_id, src_id, rel, version)""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_no_update
BEFORE UPDATE ON corpus_links BEGIN
  SELECT RAISE(ABORT, 'corpus_links is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_no_delete
BEFORE DELETE ON corpus_links BEGIN
  SELECT RAISE(ABORT, 'corpus_links is append-only: delete');
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_no_duplicate_version
BEFORE INSERT ON corpus_links
WHEN EXISTS (
  SELECT 1 FROM corpus_links
  WHERE src_id = NEW.src_id AND dst_id = NEW.dst_id AND rel = NEW.rel
    AND version = NEW.version
)
BEGIN
  SELECT RAISE(ABORT, 'corpus_links is append-only: version exists');
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_require_provenance
BEFORE INSERT ON corpus_links
WHEN NEW.justification IS NULL OR trim(NEW.justification) = ''
  OR NEW.source IS NULL OR trim(NEW.source) = ''
BEGIN
  SELECT RAISE(ABORT, 'corpus_links requires non-empty justification and source');
END""",
)


#: Supplements: an article can ship tables, spreadsheets and images next to the
#: text. Bytes are optional and fetched on request; the row exists so the corpus
#: knows what was promised, under which licence, and what happened to it.
V6_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE IF NOT EXISTS paper_supplements (
  paper_id TEXT NOT NULL REFERENCES corpus_entities(id),
  filename TEXT NOT NULL,
  source_url TEXT NOT NULL,
  media_type TEXT NOT NULL DEFAULT '',
  license TEXT NOT NULL DEFAULT '',
  allowed_use TEXT NOT NULL DEFAULT 'unknown'
    CHECK (allowed_use IN ('open', 'non_commercial', 'unknown')),
  status TEXT NOT NULL DEFAULT 'discovered'
    CHECK (status IN ('discovered', 'fetched', 'skipped_license', 'error')),
  artifact_sha256 TEXT,
  bytes INTEGER CHECK (bytes IS NULL OR bytes >= 0),
  retrieved_at TEXT,
  run_id TEXT,
  problem TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (paper_id, filename)
)""",
    """CREATE INDEX IF NOT EXISTS idx_paper_supplements_status
  ON paper_supplements (status)""",
)


# Schema v7 gives the corpus a lexical door of its own: a claim is found by its
# verified text and quote, a paper by its title and abstract. Both indexes are
# standalone FTS5 tables keyed by the entity rowid, so a corpus written before
# v7 needs one backfill; triggers keep them current afterwards.
def _backfill_text_index(conn: sqlite3.Connection) -> None:
    """Index the claims and papers that were written before schema v7."""
    conn.execute(
        "INSERT INTO corpus_claims_fts (rowid, text, quote)"
        " SELECT rowid, json_extract(payload, '$.text'), json_extract(payload, '$.quote')"
        " FROM corpus_entities WHERE kind = 'claim'"
    )
    conn.execute(
        "INSERT INTO corpus_papers_fts (rowid, title, abstract)"
        " SELECT rowid, json_extract(payload, '$.title'), json_extract(payload, '$.abstract')"
        " FROM corpus_entities WHERE kind = 'paper'"
    )


V7_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE VIRTUAL TABLE IF NOT EXISTS corpus_claims_fts USING fts5(
  text, quote, tokenize="porter unicode61 remove_diacritics 2"
)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS corpus_papers_fts USING fts5(
  title, abstract, tokenize="porter unicode61 remove_diacritics 2"
)""",
    """CREATE TRIGGER IF NOT EXISTS corpus_claims_fts_ai AFTER INSERT ON corpus_entities
WHEN new.kind = 'claim' BEGIN
  INSERT INTO corpus_claims_fts (rowid, text, quote)
  VALUES (new.rowid, json_extract(new.payload, '$.text'),
          json_extract(new.payload, '$.quote'));
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_claims_fts_ad AFTER DELETE ON corpus_entities
WHEN old.kind = 'claim' BEGIN
  DELETE FROM corpus_claims_fts WHERE rowid = old.rowid;
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_claims_fts_au AFTER UPDATE ON corpus_entities
WHEN old.kind = 'claim' OR new.kind = 'claim' BEGIN
  DELETE FROM corpus_claims_fts WHERE rowid = old.rowid;
  INSERT INTO corpus_claims_fts (rowid, text, quote)
  SELECT new.rowid, json_extract(new.payload, '$.text'),
         json_extract(new.payload, '$.quote')
  WHERE new.kind = 'claim';
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_papers_fts_ai AFTER INSERT ON corpus_entities
WHEN new.kind = 'paper' BEGIN
  INSERT INTO corpus_papers_fts (rowid, title, abstract)
  VALUES (new.rowid, json_extract(new.payload, '$.title'),
          json_extract(new.payload, '$.abstract'));
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_papers_fts_ad AFTER DELETE ON corpus_entities
WHEN old.kind = 'paper' BEGIN
  DELETE FROM corpus_papers_fts WHERE rowid = old.rowid;
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_papers_fts_au AFTER UPDATE ON corpus_entities
WHEN old.kind = 'paper' OR new.kind = 'paper' BEGIN
  DELETE FROM corpus_papers_fts WHERE rowid = old.rowid;
  INSERT INTO corpus_papers_fts (rowid, title, abstract)
  SELECT new.rowid, json_extract(new.payload, '$.title'),
         json_extract(new.payload, '$.abstract')
  WHERE new.kind = 'paper';
END""",
    _backfill_text_index,
)


# Schema v8 turns the corpus into a substrate the platform can slice and resume:
# a claim index for cluster reads, an explicit coverage ledger of what was read
# from which artifact, a block index for section-level zoom-in, and a names
# epoch so a cached NameIndex knows when the corpus vocabulary changed.
def _backfill_claim_index(conn: sqlite3.Connection) -> None:
    """Index the claims that were written before schema v8."""
    conn.execute(
        """INSERT OR REPLACE INTO claim_index
  (claim_id, paper_id, domain, outcome_class, direction, study_type, evidence_tier, published_day)
  SELECT e.id,
         COALESCE(json_extract(e.payload, '$.paper_id'), ''),
         COALESCE((SELECT t.domain FROM corpus_topics AS t WHERE t.id = e.topic_id), 'biomed'),
         json_extract(e.payload, '$.facets.outcome_class'),
         json_extract(e.payload, '$.facets.direction'),
         json_extract(e.payload, '$.facets.study_type'),
         COALESCE(json_extract(e.payload, '$.evidence_tier'), 'full_text'),
         (SELECT substr(json_extract(p.payload, '$.published_at'), 1, 10)
            FROM corpus_entities AS p
           WHERE p.id = json_extract(e.payload, '$.paper_id'))
    FROM corpus_entities AS e
   WHERE e.kind = 'claim'"""
    )


V8_STATEMENTS: tuple[MigrationStep, ...] = (
    """ALTER TABLE corpus_topics ADD COLUMN domain TEXT NOT NULL DEFAULT 'biomed'""",
    """CREATE TABLE IF NOT EXISTS claim_index (
  claim_id TEXT PRIMARY KEY REFERENCES corpus_entities(id) ON DELETE CASCADE,
  paper_id TEXT NOT NULL,
  domain TEXT NOT NULL DEFAULT 'biomed',
  outcome_class TEXT,
  direction TEXT,
  study_type TEXT,
  evidence_tier TEXT NOT NULL DEFAULT 'full_text',
  published_day TEXT
)""",
    """CREATE INDEX IF NOT EXISTS idx_claim_index_cluster
  ON claim_index (domain, outcome_class, study_type, published_day)""",
    """CREATE INDEX IF NOT EXISTS idx_claim_index_paper ON claim_index (paper_id)""",
    """CREATE TRIGGER IF NOT EXISTS claim_index_ai AFTER INSERT ON corpus_entities
WHEN new.kind = 'claim' BEGIN
  INSERT OR REPLACE INTO claim_index
    (claim_id, paper_id, domain, outcome_class, direction, study_type, evidence_tier, published_day)
  SELECT new.id,
         COALESCE(json_extract(new.payload, '$.paper_id'), ''),
         COALESCE((SELECT t.domain FROM corpus_topics AS t WHERE t.id = new.topic_id), 'biomed'),
         json_extract(new.payload, '$.facets.outcome_class'),
         json_extract(new.payload, '$.facets.direction'),
         json_extract(new.payload, '$.facets.study_type'),
         COALESCE(json_extract(new.payload, '$.evidence_tier'), 'full_text'),
         (SELECT substr(json_extract(p.payload, '$.published_at'), 1, 10)
            FROM corpus_entities AS p
           WHERE p.id = json_extract(new.payload, '$.paper_id'));
END""",
    """CREATE TRIGGER IF NOT EXISTS claim_index_ad AFTER DELETE ON corpus_entities
WHEN old.kind = 'claim' BEGIN
  DELETE FROM claim_index WHERE claim_id = old.id;
END""",
    """CREATE TRIGGER IF NOT EXISTS claim_index_au AFTER UPDATE ON corpus_entities
WHEN old.kind = 'claim' OR new.kind = 'claim' BEGIN
  DELETE FROM claim_index WHERE claim_id = old.id;
  INSERT OR REPLACE INTO claim_index
    (claim_id, paper_id, domain, outcome_class, direction, study_type, evidence_tier, published_day)
  SELECT new.id,
         COALESCE(json_extract(new.payload, '$.paper_id'), ''),
         COALESCE((SELECT t.domain FROM corpus_topics AS t WHERE t.id = new.topic_id), 'biomed'),
         json_extract(new.payload, '$.facets.outcome_class'),
         json_extract(new.payload, '$.facets.direction'),
         json_extract(new.payload, '$.facets.study_type'),
         COALESCE(json_extract(new.payload, '$.evidence_tier'), 'full_text'),
         (SELECT substr(json_extract(p.payload, '$.published_at'), 1, 10)
            FROM corpus_entities AS p
           WHERE p.id = json_extract(new.payload, '$.paper_id'))
   WHERE new.kind = 'claim';
END""",
    """CREATE TABLE IF NOT EXISTS paper_coverage (
  paper_id TEXT NOT NULL REFERENCES corpus_entities(id) ON DELETE CASCADE,
  artifact_sha256 TEXT NOT NULL,
  pass_kind TEXT NOT NULL,
  scope_key TEXT NOT NULL,
  domain TEXT NOT NULL DEFAULT 'biomed',
  schema_sha256 TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  model TEXT NOT NULL,
  claims_written INTEGER NOT NULL DEFAULT 0,
  truncated INTEGER NOT NULL DEFAULT 0,
  omitted_locators TEXT NOT NULL DEFAULT '[]',
  run_id TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (paper_id, artifact_sha256, pass_kind, scope_key, domain)
)""",
    """CREATE INDEX IF NOT EXISTS idx_paper_coverage_paper ON paper_coverage (paper_id)""",
    """CREATE TABLE IF NOT EXISTS paper_blocks (
  paper_id TEXT NOT NULL REFERENCES corpus_entities(id) ON DELETE CASCADE,
  locator TEXT NOT NULL,
  kind TEXT NOT NULL,
  start INTEGER NOT NULL,
  end INTEGER NOT NULL CHECK (end > start),
  body TEXT NOT NULL,
  PRIMARY KEY (paper_id, locator, kind, start)
)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS paper_blocks_fts USING fts5(
  body, tokenize="porter unicode61 remove_diacritics 2"
)""",
    """CREATE TRIGGER IF NOT EXISTS paper_blocks_fts_ai AFTER INSERT ON paper_blocks BEGIN
  INSERT INTO paper_blocks_fts (rowid, body) VALUES (new.rowid, new.body);
END""",
    """CREATE TRIGGER IF NOT EXISTS paper_blocks_fts_ad AFTER DELETE ON paper_blocks BEGIN
  DELETE FROM paper_blocks_fts WHERE rowid = old.rowid;
END""",
    """CREATE TRIGGER IF NOT EXISTS paper_blocks_fts_au AFTER UPDATE ON paper_blocks BEGIN
  DELETE FROM paper_blocks_fts WHERE rowid = old.rowid;
  INSERT INTO paper_blocks_fts (rowid, body) VALUES (new.rowid, new.body);
END""",
    """CREATE TABLE IF NOT EXISTS corpus_meta (
  key TEXT PRIMARY KEY,
  value INTEGER NOT NULL
)""",
    """INSERT OR IGNORE INTO corpus_meta (key, value) VALUES ('entity_names_epoch', 0)""",
    _backfill_claim_index,
)


# Schema v9 gives the researcher a durable verdict on each claim. Feedback is
# an audit of the corpus, not a mutable field on the claim: a second verdict
# appends a row, and the database itself refuses to rewrite or drop the first.
V9_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE IF NOT EXISTS claim_feedback (
  id TEXT PRIMARY KEY,
  claim_id TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (verdict IN ('wrong','quote_mismatch','ok')),
  note TEXT,
  run_id TEXT,
  created_at TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_claim_feedback_claim ON claim_feedback (claim_id)",
    "CREATE INDEX IF NOT EXISTS idx_claim_feedback_run ON claim_feedback (run_id)",
    """CREATE TRIGGER IF NOT EXISTS claim_feedback_no_update
BEFORE UPDATE ON claim_feedback BEGIN
  SELECT RAISE(ABORT, 'claim_feedback is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS claim_feedback_no_delete
BEFORE DELETE ON claim_feedback BEGIN
  SELECT RAISE(ABORT, 'claim_feedback is append-only: delete');
END""",
)


# Schema v10 moves the PRISMA selection log into the kernel. A decision is an
# audit record: a later wave appends a new version instead of rewriting the
# first, and SQLite itself refuses to update or drop any row of the log.
_SELECTION_LOG_TABLE = """CREATE TABLE IF NOT EXISTS run_selection_log (
  run_id TEXT NOT NULL REFERENCES corpus_runs(id),
  paper_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  score REAL NOT NULL DEFAULT 0,
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  PRIMARY KEY (run_id, paper_id, stage, version)
)"""


_RECOVERED_RUN_PAYLOAD = '{"recovered":"selection log without a run row"}'


def _migrate_selection_log(conn: sqlite3.Connection) -> None:
    """Adopt the PRISMA table the swarm package used to create at runtime.

    Legacy rows become version 1 in a table rebuilt with the versioned primary
    key, so a later decision can still be appended. Decisions whose run was
    never registered get a recovered manifest: the foreign key stays honest
    without dropping any provenance.
    """
    existing = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'run_selection_log'"
    ).fetchone()
    if existing is None:
        conn.execute(_SELECTION_LOG_TABLE)
        return

    # A package-written log predates run registration. Stamp each orphan run
    # from its earliest decision instead of loosening the FK or losing rows.
    conn.execute(
        "INSERT INTO corpus_runs (id, created_at, model, payload)"
        " SELECT l.run_id, MIN(l.created_at), '', ?"
        " FROM run_selection_log AS l"
        " WHERE NOT EXISTS (SELECT 1 FROM corpus_runs AS r WHERE r.id = l.run_id)"
        " GROUP BY l.run_id",
        (_RECOVERED_RUN_PAYLOAD,),
    )

    columns = {row[1] for row in conn.execute("PRAGMA table_info(run_selection_log)")}
    if "version" in columns:
        return

    # Rebuild, not ALTER: the old three-column primary key would reject the
    # second version of a decision. Indexes and triggers follow below.
    conn.execute("ALTER TABLE run_selection_log RENAME TO run_selection_log_v9")
    conn.execute(_SELECTION_LOG_TABLE)
    conn.execute(
        "INSERT INTO run_selection_log"
        " (run_id, paper_id, stage, version, score, reason, created_at)"
        " SELECT run_id, paper_id, stage, 1, score, reason, created_at"
        " FROM run_selection_log_v9"
    )
    conn.execute("DROP TABLE run_selection_log_v9")


V10_STATEMENTS: tuple[MigrationStep, ...] = (
    _migrate_selection_log,
    "CREATE INDEX IF NOT EXISTS idx_run_selection_log_run ON run_selection_log (run_id)",
    """CREATE INDEX IF NOT EXISTS idx_run_selection_log_run_stage
  ON run_selection_log (run_id, stage)""",
    """CREATE TRIGGER IF NOT EXISTS run_selection_log_no_update
BEFORE UPDATE ON run_selection_log BEGIN
  SELECT RAISE(ABORT, 'run_selection_log is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS run_selection_log_no_delete
BEFORE DELETE ON run_selection_log BEGIN
  SELECT RAISE(ABORT, 'run_selection_log is append-only: delete');
END""",
    """CREATE TRIGGER IF NOT EXISTS run_selection_log_version_monotonic
BEFORE INSERT ON run_selection_log
WHEN new.version <= (
  SELECT MAX(version) FROM run_selection_log
  WHERE run_id = new.run_id AND paper_id = new.paper_id AND stage = new.stage
)
BEGIN
  SELECT RAISE(ABORT, 'run_selection_log is append-only: version must increase');
END""",
)


# Schema v11 records why an agent did what it did. A decision is an audit
# row: the service fills the reason, the caller's identity and the model-call
# digests, and SQLite refuses to rewrite or drop any of it.
V11_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE IF NOT EXISTS agent_decisions (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES corpus_runs(id),
  seq INTEGER NOT NULL,
  stage TEXT NOT NULL,
  subject_kind TEXT NOT NULL,
  subject_id TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  reason TEXT NOT NULL,
  reason_code TEXT NOT NULL DEFAULT '',
  citation_token TEXT NOT NULL DEFAULT '',
  call_digest TEXT NOT NULL DEFAULT '',
  response_digest TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  system_fingerprint TEXT NOT NULL DEFAULT '',
  cached INTEGER NOT NULL DEFAULT 0 CHECK (cached IN (0,1)),
  prompt_tokens INTEGER NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
  completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
  payload TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  UNIQUE (run_id, seq)
)""",
    "CREATE INDEX IF NOT EXISTS idx_agent_decisions_run ON agent_decisions (run_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_agent_decisions_stage ON agent_decisions (run_id, stage)",
    "CREATE INDEX IF NOT EXISTS idx_agent_decisions_citation ON agent_decisions (citation_token)",
    """CREATE TRIGGER IF NOT EXISTS agent_decisions_no_update
BEFORE UPDATE ON agent_decisions BEGIN
  SELECT RAISE(ABORT, 'agent_decisions is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS agent_decisions_no_delete
BEFORE DELETE ON agent_decisions BEGIN
  SELECT RAISE(ABORT, 'agent_decisions is append-only: delete');
END""",
    """CREATE TRIGGER IF NOT EXISTS agent_decisions_require_reason
BEFORE INSERT ON agent_decisions
WHEN length(trim(NEW.reason, char(9)||char(10)||char(13)||' ')) = 0
  OR NEW.stage NOT IN ('retrieve','screen','rank','extract','verify','select')
  OR NEW.subject_kind NOT IN ('paper','claim','hypothesis','query')
  OR NEW.action NOT IN ('candidate','selected','rejected','ranked','verified')
  OR length(CAST(NEW.payload AS BLOB)) > 4096
BEGIN
  SELECT RAISE(ABORT, 'agent_decisions needs a reason, a known kind and a bounded payload');
END""",
    """CREATE TRIGGER IF NOT EXISTS agent_decisions_no_replace
BEFORE INSERT ON agent_decisions
WHEN EXISTS (
  SELECT 1 FROM agent_decisions
  WHERE id = NEW.id OR (run_id = NEW.run_id AND seq = NEW.seq)
)
BEGIN
  SELECT RAISE(ABORT, 'agent_decisions is append-only: id or seq exists');
END""",
)


# Schema v12 makes the research question a first-class object. Its identity is
# a hash of the normalised question, domain and topic; a rephrasing is a new
# question, not a version. Answers append versions: SQLite refuses to rewrite,
# drop, replace or regress any of them.
V12_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE IF NOT EXISTS research_questions (
  id TEXT PRIMARY KEY,
  question_key TEXT NOT NULL UNIQUE,
  text TEXT NOT NULL,
  domain TEXT NOT NULL DEFAULT 'biomed',
  topic_id TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL DEFAULT 'agent'
)""",
    """CREATE TABLE IF NOT EXISTS question_versions (
  id TEXT PRIMARY KEY,
  question_id TEXT NOT NULL REFERENCES research_questions(id),
  version INTEGER NOT NULL,
  run_id TEXT REFERENCES corpus_runs(id),
  answer_sha256 TEXT NOT NULL,
  answer_chars INTEGER NOT NULL CHECK (answer_chars >= 0),
  answer TEXT NOT NULL DEFAULT '{}',
  cited_tokens TEXT NOT NULL DEFAULT '[]',
  corpus_state TEXT NOT NULL DEFAULT '[]',
  config_state TEXT NOT NULL DEFAULT '{}',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE (question_id, version)
)""",
    "CREATE INDEX IF NOT EXISTS idx_question_versions_question ON question_versions (question_id, version)",
    "CREATE INDEX IF NOT EXISTS idx_question_versions_run ON question_versions (run_id)",
    """CREATE TRIGGER IF NOT EXISTS research_questions_no_update
BEFORE UPDATE ON research_questions BEGIN
  SELECT RAISE(ABORT, 'research_questions is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS research_questions_no_delete
BEFORE DELETE ON research_questions BEGIN
  SELECT RAISE(ABORT, 'research_questions is append-only: delete');
END""",
    """CREATE TRIGGER IF NOT EXISTS research_questions_no_replace
BEFORE INSERT ON research_questions
WHEN EXISTS (
  SELECT 1 FROM research_questions WHERE id = NEW.id OR question_key = NEW.question_key
)
BEGIN
  SELECT RAISE(ABORT, 'research_questions is append-only: id or key exists');
END""",
    """CREATE TRIGGER IF NOT EXISTS question_versions_no_update
BEFORE UPDATE ON question_versions BEGIN
  SELECT RAISE(ABORT, 'question_versions is append-only: update');
END""",
    """CREATE TRIGGER IF NOT EXISTS question_versions_no_delete
BEFORE DELETE ON question_versions BEGIN
  SELECT RAISE(ABORT, 'question_versions is append-only: delete');
END""",
    """CREATE TRIGGER IF NOT EXISTS question_versions_require_answer_sha256
BEFORE INSERT ON question_versions
WHEN length(trim(NEW.answer_sha256)) = 0
BEGIN
  SELECT RAISE(ABORT, 'question_versions needs a non-empty answer_sha256');
END""",
    """CREATE TRIGGER IF NOT EXISTS question_versions_version_monotonic
BEFORE INSERT ON question_versions
WHEN NEW.version != COALESCE((
  SELECT MAX(version) FROM question_versions WHERE question_id = NEW.question_id
), 0) + 1
BEGIN
  SELECT RAISE(ABORT, 'question_versions is append-only: version must increase');
END""",
    """CREATE TRIGGER IF NOT EXISTS question_versions_no_replace
BEFORE INSERT ON question_versions
WHEN EXISTS (
  SELECT 1 FROM question_versions
  WHERE id = NEW.id OR (question_id = NEW.question_id AND version = NEW.version)
)
BEGIN
  SELECT RAISE(ABORT, 'question_versions is append-only: id or version exists');
END""",
)


# Schema v13 adds a GRADE-lite axis to evidence edges. The database enforces
# the closed level vocabulary; the service enforces that a downgrade always
# carries at least one named reason, so certainty is never an unexplained flag.
def _migrate_certainty(conn: sqlite3.Connection) -> None:
    """Add the certainty axis, even if a legacy test rewound schema_meta.

    A database whose version was rolled back keeps its columns: re-running
    the migration must not fail on a duplicate name.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(corpus_links)")}
    if "certainty" not in columns:
        conn.execute(
            "ALTER TABLE corpus_links ADD COLUMN certainty TEXT NOT NULL DEFAULT 'high'"
            " CHECK (certainty IN ('high','moderate','low','very_low'))"
        )
    if "certainty_reasons" not in columns:
        conn.execute(
            "ALTER TABLE corpus_links ADD COLUMN certainty_reasons TEXT NOT NULL DEFAULT '[]'"
        )

    # A database already on v12 may still carry the old <= monotonicity check,
    # which allowed a version gap. Repair it on the way through v13.
    conn.execute("DROP TRIGGER IF EXISTS question_versions_version_monotonic")
    conn.execute(
        """CREATE TRIGGER question_versions_version_monotonic
BEFORE INSERT ON question_versions
WHEN NEW.version != COALESCE((
  SELECT MAX(version) FROM question_versions WHERE question_id = NEW.question_id
), 0) + 1
BEGIN
  SELECT RAISE(ABORT, 'question_versions is append-only: version must increase');
END"""
    )


V13_STATEMENTS: tuple[MigrationStep, ...] = (
    _migrate_certainty,
    """CREATE TRIGGER IF NOT EXISTS corpus_links_certainty_rule
BEFORE INSERT ON corpus_links
WHEN NEW.certainty NOT IN ('high','moderate','low','very_low')
  OR NOT json_valid(NEW.certainty_reasons)
  OR (NEW.certainty = 'high' AND NEW.certainty_reasons <> '[]')
  OR (NEW.certainty <> 'high' AND (
       json_array_length(CASE WHEN json_valid(NEW.certainty_reasons)
                              THEN NEW.certainty_reasons ELSE '[]' END) IS NULL
       OR json_array_length(CASE WHEN json_valid(NEW.certainty_reasons)
                                 THEN NEW.certainty_reasons ELSE '[]' END) = 0
     ))
BEGIN
  SELECT RAISE(ABORT, 'corpus_links needs valid certainty and explained reasons');
END""",
)

MIGRATIONS: dict[int, tuple[MigrationStep, ...]] = {
    1: V1_STATEMENTS,
    2: V2_STATEMENTS,
    3: V3_STATEMENTS,
    4: V4_STATEMENTS,
    5: V5_STATEMENTS,
    6: V6_STATEMENTS,
    7: V7_STATEMENTS,
    8: V8_STATEMENTS,
    9: V9_STATEMENTS,
    10: V10_STATEMENTS,
    11: V11_STATEMENTS,
    12: V12_STATEMENTS,
    13: V13_STATEMENTS,
}


class LiseStore(Protocol):
    """The durable connection the corpus layer depends on.

    The protocol carries the semantic operations, never raw SQL: the corpus and
    the topic layer call these methods, so a Postgres or a remote backend can
    replace SQLite without touching the domain code.
    """

    def locked(self) -> contextlib.AbstractContextManager[sqlite3.Connection]: ...

    def write_transaction(self) -> contextlib.AbstractContextManager[sqlite3.Connection]: ...

    def add_audit(
        self,
        actor: str,
        action: str,
        session_id: str | None,
        detail: str,
        run_id: str | None = None,
    ) -> None: ...

    def audit_page(self, limit: int = 20) -> list[dict[str, Any]]: ...

    def audit_by_action(self, action: str, limit: int | None = None) -> list[dict[str, Any]]: ...

    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None: ...

    def corpus(self) -> CorpusStore: ...

    def names_snapshot(self) -> CorpusNames: ...

    def put_artifact(self, sha256: str, *, uri: str, chars: int, size: int) -> None: ...

    def get_artifact(self, sha256: str) -> dict[str, Any] | None: ...

    def add_run(
        self,
        run_id: str,
        *,
        model: str = "",
        prompt_version: str = "",
        knowledge_cutoff: str = "",
        seed: str = "",
        spend_usd: float = 0.0,
        payload: Mapping[str, Any] | None = None,
    ) -> None: ...

    def get_run(self, run_id: str) -> dict[str, Any] | None: ...

    def list_runs(self, *, limit: int = 200) -> list[dict[str, Any]]: ...


class SqliteKernel:
    """One SQLite connection guarded by one reentrant lock.

    locked() yields the shared connection for reads; write_transaction() takes
    BEGIN IMMEDIATE and commits or rolls back exactly once for the outermost
    block. Nested blocks use SAVEPOINTs so an inner failure can be caught
    without discarding the work of the outer block.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._depth = 0
        self._corpus: CorpusStore | None = None
        self._names_snapshot: CorpusNames | None = None
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._migrate()

    def _migrate(self) -> None:
        """Bring the database to SCHEMA_VERSION inside a single transaction."""
        with self.write_transaction() as conn:
            legacy = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
            ).fetchone()
            if legacy is not None:
                raise SchemaError(
                    "incompatible lise 0.1 database: the old schema_version table is present; "
                    "start a new database or export the old one before migrating"
                )

            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
            ).fetchone()
            if table is None:
                current = 0
            else:
                row = conn.execute("SELECT version FROM schema_meta WHERE id = 1").fetchone()
                current = int(row["version"]) if row is not None else 0
            if current > SCHEMA_VERSION:
                raise SchemaError(
                    f"database schema version {current} is newer than this package "
                    f"(supports {SCHEMA_VERSION})"
                )

            migrated = current < SCHEMA_VERSION
            for version in range(current + 1, SCHEMA_VERSION + 1):
                for step in MIGRATIONS[version]:
                    if callable(step):
                        step(conn)
                    else:
                        conn.execute(step)
            conn.execute(
                "INSERT INTO schema_meta (id, version) VALUES (1, ?)"
                " ON CONFLICT(id) DO UPDATE SET version = excluded.version",
                (SCHEMA_VERSION,),
            )
            if migrated:
                # Only a migration can leave rows that predate the index. On
                # every open a rebuild would cost O(corpus) while the triggers
                # already keep the index current.
                conn.execute(
                    "INSERT INTO corpus_entities_fts(corpus_entities_fts) VALUES('rebuild')"
                )

    @property
    def schema_version(self) -> int:
        """The version recorded in schema_meta, or 0 when the table is absent."""
        with self.locked() as conn:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
            ).fetchone()
            if table is None:
                return 0
            row = conn.execute("SELECT version FROM schema_meta WHERE id = 1").fetchone()
        return int(row["version"]) if row is not None else 0

    @contextlib.contextmanager
    def locked(self) -> Iterator[sqlite3.Connection]:
        """Hold the store lock and yield the shared connection for reads."""
        with self._lock:
            yield self._conn

    @contextlib.contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Serialize one write transaction, with SAVEPOINTs for nested blocks."""
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                savepoint = f"lise_sp_{self._depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield self._conn
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute(f"ROLLBACK TO {savepoint}")
                        self._conn.execute(f"RELEASE {savepoint}")
                    self._depth -= 1
                    raise
                else:
                    try:
                        self._conn.execute(f"RELEASE {savepoint}")
                    finally:
                        self._depth -= 1
                return

            # A transaction left open by an earlier failure must never be
            # committed by an unrelated later writer.
            if self._conn.in_transaction:
                self._conn.rollback()
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield self._conn
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._depth = 0

    def corpus(self) -> CorpusStore:
        """The typed corpus facade over this connection, created once."""
        with self._lock:
            if self._corpus is None:
                from lise.store import SqliteCorpusStore

                self._corpus = SqliteCorpusStore(self)
            return self._corpus

    def names_snapshot(self) -> CorpusNames:
        """One immutable vocabulary per entity_names_epoch, cached per store.

        The epoch and the names are read under the same store lock as every
        write, so a name change can never be split across the two reads. All
        corpus SQL stays in lise.store; this method only caches its result.
        """
        with self._lock:
            corpus = self.corpus()
            epoch = corpus.entity_names_epoch()
            cached = self._names_snapshot
            if cached is not None and cached.epoch == epoch:
                return cached
            snapshot = CorpusNames.from_names(epoch, corpus.all_entity_names())
            self._names_snapshot = snapshot
            return snapshot

    def add_audit(
        self,
        actor: str,
        action: str,
        session_id: str | None,
        detail: str,
        run_id: str | None = None,
    ) -> None:
        """Append one attributed action to the audit journal."""
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO audit (actor, action, session_id, detail, run_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (actor, action, session_id, detail, run_id, _now()),
            )

    def audit_page(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the latest audit rows, newest first."""
        with self.locked() as conn:
            rows = conn.execute(
                "SELECT created_at, actor, action, detail, run_id FROM audit"
                " ORDER BY id DESC LIMIT ?",
                (max(0, limit),),
            ).fetchall()
        return [dict(row) for row in rows]

    def audit_by_action(self, action: str, limit: int | None = None) -> list[dict[str, Any]]:
        """Return the rows of one action, newest first; None means all of them.

        The audit journal is append-only, so a caller that records an action and
        later looks it up sees the same rows; an unbounded read is how a record
        checks it does not add a duplicate.
        """
        query = (
            "SELECT created_at, actor, action, detail, run_id FROM audit"
            " WHERE action = ? ORDER BY id DESC"
        )
        params: list[Any] = [action]
        if limit is not None:
            query += " LIMIT ?"
            params.append(max(0, limit))
        with self.locked() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None:
        """Append a new revision of one session fact; older revisions stay."""
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO session_facts (session_id, kind, revision, payload, created_at)"
                " VALUES (?, ?, (SELECT COALESCE(MAX(revision), 0) + 1"
                "                 FROM session_facts WHERE session_id = ? AND kind = ?), ?, ?)",
                (session_id, kind, session_id, kind, text, _now()),
            )

    def put_artifact(self, sha256: str, *, uri: str, chars: int, size: int) -> None:
        """Record one content-addressed artifact; the first registration wins.

        A digest names one text, so a second registration cannot disagree about
        the bytes; keeping the first URI means one caller cannot re-point an
        artifact another caller already depends on.
        """
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO corpus_artifacts (sha256, uri, chars, bytes, created_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(sha256) DO NOTHING",
                (sha256, uri, chars, size, _now()),
            )

    def get_artifact(self, sha256: str) -> dict[str, Any] | None:
        """Return one artifact record, or None when it was never registered."""
        with self.locked() as conn:
            row = conn.execute(
                "SELECT sha256, uri, chars, bytes, created_at FROM corpus_artifacts"
                " WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
        if row is None:
            return None
        return {
            "sha256": row["sha256"],
            "uri": row["uri"],
            "chars": int(row["chars"]),
            "bytes": int(row["bytes"]),
            "created_at": row["created_at"],
        }

    def add_run(
        self,
        run_id: str,
        *,
        model: str = "",
        prompt_version: str = "",
        knowledge_cutoff: str = "",
        seed: str = "",
        spend_usd: float = 0.0,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """Register a run manifest once; a repeated id keeps the first record."""
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO corpus_runs"
                " (id, created_at, model, prompt_version, knowledge_cutoff, seed, spend_usd, payload)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO NOTHING",
                (
                    run_id,
                    _now(),
                    model,
                    prompt_version,
                    knowledge_cutoff,
                    seed,
                    _amount(spend_usd),
                    json.dumps(dict(payload or {}), ensure_ascii=False, sort_keys=True),
                ),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one run manifest with its decoded payload, or None."""
        with self.locked() as conn:
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM corpus_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return None if row is None else _run_row(row)

    def list_runs(self, *, limit: int = 200) -> list[dict[str, Any]]:
        """Return the newest run manifests first; the restart history reads this.

        Created_at has second resolution, so rowid breaks ties: two runs
        finished in the same second must still come back in reverse insertion
        order, or the history would reorder itself across a restart.
        """
        if limit <= 0:
            return []
        with self.locked() as conn:
            rows = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM corpus_runs"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [_run_row(row) for row in rows]

    def close(self) -> None:
        """Close the shared connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SqliteKernel:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
