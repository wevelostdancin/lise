"""Content-addressed artifacts: the text every quote is checked against.

A quote is verbatim only if it can be looked up in the text it claims to come
from. The corpus stores the digest and the URI of that text; the bytes live in
an artifact store, on disk or in object storage. Offsets are character offsets
of the normalised text, so normalisation happens once, on the way in.
"""

from __future__ import annotations

import hashlib
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

_HEX = frozenset("0123456789abcdef")

__all__ = [
    "ArtifactRef",
    "ArtifactStore",
    "FileArtifactStore",
    "InMemoryArtifactStore",
    "check_quote",
    "normalize_text",
    "sha256_of",
]


@dataclass(frozen=True)
class ArtifactRef:
    """One stored text: its digest, where it lives, and its size."""

    sha256: str
    uri: str
    chars: int
    bytes: int


class ArtifactStore(Protocol):
    """Where normalised full texts live."""

    def put(self, text: str) -> ArtifactRef: ...

    def get(self, sha256: str) -> str: ...

    def has(self, sha256: str) -> bool: ...


def normalize_text(text: str) -> str:
    """Canonical form of a source text, so offsets are reproducible.

    Unicode is composed and line endings are unified. Both can change the
    length of the string, so an offset computed on the raw text may no longer
    point at the same character: offsets must be computed on the normalised
    text, which is what the corpus stores. The function is idempotent, so
    normalising an already normalised text is a no-op.
    """
    composed = unicodedata.normalize("NFC", text)
    return composed.replace("\r\n", "\n").replace("\r", "\n")


def sha256_of(text: str) -> str:
    """The lowercase sha256 digest of a text, UTF-8 encoded."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_quote(text: str, offsets: tuple[int, int], quote: str) -> str | None:
    """Return why a quote does not match its span, or None when it does.

    The offsets are checked against the real text, not against the length of
    the quote: a hallucinated quote of the right length lands on different
    characters and is refused here.
    """
    start, end = offsets
    if start < 0 or end > len(text):
        return f"span ({start}, {end}) is outside the artifact ({len(text)} characters)"
    if text[start:end] != quote:
        return f"span ({start}, {end}) of the artifact does not read {quote!r}"
    return None


class InMemoryArtifactStore:
    """An artifact store for tests and for short-lived corpora."""

    def __init__(self) -> None:
        self._texts: dict[str, str] = {}

    def put(self, text: str) -> ArtifactRef:
        normalized = normalize_text(text)
        digest = sha256_of(normalized)
        self._texts[digest] = normalized
        return ArtifactRef(
            sha256=digest,
            uri=f"memory:{digest}",
            chars=len(normalized),
            bytes=len(normalized.encode("utf-8")),
        )

    def get(self, sha256: str) -> str:
        try:
            return self._texts[sha256]
        except KeyError:
            raise LookupError(f"artifact {sha256} is not in this store") from None

    def has(self, sha256: str) -> bool:
        return sha256 in self._texts


class FileArtifactStore:
    """A content-addressed directory tree: root/ab/abcdef...txt.

    Writes are atomic (temporary file plus rename), so a crashed ingest leaves
    no half-written artifact under a digest that claims to be complete.
    """

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """The directory artifacts are stored in."""
        return self._root

    def _path(self, sha256: str) -> Path:
        if len(sha256) != 64 or any(char not in _HEX for char in sha256):
            raise LookupError(f"{sha256!r} is not a sha256 digest")
        return self._root / sha256[:2] / f"{sha256}.txt"

    def put(self, text: str) -> ArtifactRef:
        normalized = normalize_text(text)
        digest = sha256_of(normalized)
        path = self._path(digest)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            # A unique temporary name: two agents storing the same text must not
            # race for one file, and a lost race is not an error because the
            # winner wrote the same bytes under the same digest.
            temporary = path.with_name(f"{digest}.{uuid4().hex}.tmp")
            temporary.write_text(normalized, encoding="utf-8")
            try:
                os.replace(temporary, path)
            except FileNotFoundError:
                temporary.unlink(missing_ok=True)
        return ArtifactRef(
            sha256=digest,
            uri=path.resolve().as_uri(),
            chars=len(normalized),
            bytes=len(normalized.encode("utf-8")),
        )

    def get(self, sha256: str) -> str:
        path = self._path(sha256)
        try:
            # O_NOFOLLOW: a symlink planted at the digest path must not become a
            # way to serve a different file under a valid digest.
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            raise LookupError(f"artifact {sha256} is not in {self._root}") from None
        except OSError as exc:
            raise LookupError(f"artifact {sha256} is not readable: {exc}") from None
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            return handle.read()

    def has(self, sha256: str) -> bool:
        try:
            return self._path(sha256).exists()
        except LookupError:
            return False
