"""Schema and connections of the compact offline ontology index."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: Bumped whenever the index layout changes; older databases are refused.
SCHEMA_VERSION = 1

SCHEMA: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS ontology_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS ontology_terms (
  form TEXT NOT NULL,
  label TEXT NOT NULL,
  curie TEXT NOT NULL,
  ontology TEXT NOT NULL DEFAULT '',
  entity_type TEXT NOT NULL DEFAULT '',
  organism TEXT NOT NULL DEFAULT '',
  synonym INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (form, curie)
)""",
    "CREATE INDEX IF NOT EXISTS idx_ontology_terms_form ON ontology_terms (form)",
    "CREATE INDEX IF NOT EXISTS idx_ontology_terms_curie ON ontology_terms (curie)",
)


def _readonly_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def connect_ontology(path: Path) -> sqlite3.Connection:
    """Open an existing index read-only; the grounder must never write it.

    The connection is opened with `check_same_thread=False` because the grounder
    is shared across the threads that need it: the web layer runs its handlers in
    a threadpool and the swarm calls `build_verdict_proofs` through
    `asyncio.to_thread`. The access stays read-only and serialized by the GIL
    around one statement at a time, so no writer can interleave.
    """
    connection = sqlite3.connect(_readonly_uri(path), uri=True, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


@contextmanager
def open_ontology(path: Path) -> Iterator[sqlite3.Connection]:
    """The connect_ontology connection as a context manager."""
    connection = connect_ontology(path)
    try:
        yield connection
    finally:
        connection.close()


@contextmanager
def write_ontology(path: Path) -> Iterator[sqlite3.Connection]:
    """Create a fresh index and apply the schema in one transaction."""
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            for statement in SCHEMA:
                connection.execute(statement)
            connection.execute(
                "INSERT OR REPLACE INTO ontology_meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        yield connection
    finally:
        connection.close()
