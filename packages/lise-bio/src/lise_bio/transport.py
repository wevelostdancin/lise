"""Read-only transports over frozen JSON envelopes.

No transport opens a socket: the production path reads package data and the
test path reads a temporary directory or an in-memory mapping. Fetching and
trimming upstream responses happens once, when fixtures are prepared, and is
documented in docs/notes/2026-12-06-z5-bio-notes.md.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, runtime_checkable

from lise_bio.models import SOURCE_DBS

__all__ = ["BioTransport", "DirectoryTransport", "MappingTransport", "fixture_root"]

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(:[A-Za-z0-9][A-Za-z0-9._-]*)?$")


@runtime_checkable
class BioTransport(Protocol):
    """Byte-level access to one frozen database record."""

    def fetch(self, source_db: str, curie: str) -> bytes: ...


def _check_key(source_db: str, curie: str) -> str:
    """Validate the two path components before any lookup."""
    if source_db not in SOURCE_DBS:
        raise ValueError(f"unknown source_db {source_db!r}")
    if not isinstance(curie, str) or not _SAFE_NAME.fullmatch(curie):
        raise ValueError(f"unsafe curie {curie!r}")
    return curie.replace(":", "_")


class DirectoryTransport:
    """Frozen fixtures under root/source_db/curie-with-underscore.json."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def fetch(self, source_db: str, curie: str) -> bytes:
        filename = _check_key(source_db, curie)
        path = self._root / source_db / f"{filename}.json"
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise LookupError(f"no frozen record for {source_db}:{curie}") from None


class MappingTransport:
    """An in-memory transport for tests and for embedded demo data."""

    def __init__(self, records: Mapping[tuple[str, str], bytes]) -> None:
        self._records = dict(records)

    def fetch(self, source_db: str, curie: str) -> bytes:
        _check_key(source_db, curie)
        try:
            return self._records[(source_db, curie)]
        except KeyError:
            raise LookupError(f"no record for {source_db}:{curie}") from None


def fixture_root() -> Path:
    """The package data directory holding the frozen upstream snapshots."""
    return Path(__file__).resolve().parent / "data" / "fixtures"
