"""Content-addressed artifacts: the text every quote is checked against.

A quote is verbatim only if it can be looked up in the text it claims to come
from. The corpus stores the digest and the URI of that text; the bytes live in
an artifact store, on disk or in object storage. Offsets are character offsets
of the normalised text, so normalisation happens once, on the way in.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import unicodedata
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TextIO
from uuid import uuid4

_HEX = frozenset("0123456789abcdef")

__all__ = [
    "MAX_TEXT_CHARS",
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
    """Where normalised full texts live.

    Text and binary payloads share one address space: the digest is always taken
    from the bytes as stored (the canonical text for text, the file itself for a
    supplement), so a digest never means two different things.
    """

    def put(self, text: str) -> ArtifactRef: ...

    def get(self, sha256: str) -> str: ...

    def has(self, sha256: str) -> bool: ...

    def put_bytes(self, data: bytes) -> ArtifactRef: ...

    def get_bytes(self, sha256: str) -> bytes: ...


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
        self._binaries: dict[str, bytes] = {}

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

    def put_bytes(self, data: bytes) -> ArtifactRef:
        digest = hashlib.sha256(data).hexdigest()
        self._binaries[digest] = data
        return ArtifactRef(
            sha256=digest,
            uri=f"memory:{digest}",
            chars=0,
            bytes=len(data),
        )

    def get_bytes(self, sha256: str) -> bytes:
        try:
            return self._binaries[sha256]
        except KeyError:
            raise LookupError(f"binary artifact {sha256} is not in this store") from None


#: The largest text a store will hand out. A paper is well under this; a gzip
#: bomb is not, and decompression must not decide how much memory to spend.
MAX_TEXT_CHARS = 64 * 1024 * 1024


def _read_capped(handle: TextIO, sha256: str) -> str:
    """Read a text artifact, refusing one that decompresses past the cap."""
    text = handle.read(MAX_TEXT_CHARS + 1)
    if len(text) > MAX_TEXT_CHARS:
        raise LookupError(f"artifact {sha256} exceeds {MAX_TEXT_CHARS} characters")
    return text


class FileArtifactStore:
    """A content-addressed directory tree: root/ab/abcdefgh....txt.gz.

    The digest is always taken from the uncompressed canonical text, so the same
    source text has the same address whether it is stored compressed or not and
    whether the compression level changes later. Writes are atomic (temporary
    file plus rename), so a crashed ingest leaves no half-written artifact under
    a digest that claims to be complete.

    Text and binary payloads are addressed by the same digest but stored in
    different forms: the same bytes can be a valid text and a valid file, and one
    form must not make the other look present when it is not.
    """

    def __init__(self, root: str | Path, *, compresslevel: int = 6) -> None:
        if not isinstance(compresslevel, int) or not 0 <= compresslevel <= 9:
            raise ValueError("compresslevel must be an integer between 0 and 9")
        self._root = Path(root)
        self._compresslevel = compresslevel
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """The directory artifacts are stored in."""
        return self._root

    def _base(self, sha256: str) -> Path:
        if len(sha256) != 64 or any(char not in _HEX for char in sha256):
            raise LookupError(f"{sha256!r} is not a sha256 digest")
        return self._root / sha256[:2] / sha256

    def _path(self, sha256: str) -> Path:
        """The compressed path of a text artifact; new texts are always gzipped."""
        return self._base(sha256).with_name(f"{sha256}.txt.gz")

    def _binary_path(self, sha256: str) -> Path:
        """The path of a binary payload stored under its own digest."""
        return self._base(sha256).with_name(f"{sha256}.bin")

    def _existing_text(self, sha256: str) -> Path | None:
        """The text form this digest occupies: compressed, or the legacy file."""
        base = self._base(sha256)
        for name in (f"{sha256}.txt.gz", f"{sha256}.txt"):
            candidate = base.with_name(name)
            if candidate.exists():
                return candidate
        return None

    def _check_shard(self, path: Path) -> None:
        """A symlinked shard directory must not become a second way in.

        O_NOFOLLOW protects the last component; the two-character shard above it
        is a directory, so it needs its own check.
        """
        if path.parent.is_symlink():
            raise LookupError(f"artifact shard {path.parent} is a symlink")

    def put(self, text: str) -> ArtifactRef:
        normalized = normalize_text(text)
        digest = sha256_of(normalized)
        if self._existing_text(digest) is None:
            path = self._path(digest)
            path.parent.mkdir(parents=True, exist_ok=True)
            # A unique temporary name: two agents storing the same text must not
            # race for one file, and a lost race is not an error because the
            # winner wrote the same bytes under the same digest.
            temporary = path.with_name(f"{digest}.{uuid4().hex}.tmp")
            try:
                with (
                    temporary.open("wb") as raw,
                    # mtime=0 and an empty FNAME keep the compressed bytes
                    # reproducible: the digest is of the text, but an identical
                    # file is easier to verify.
                    gzip.GzipFile(
                        filename="",
                        fileobj=raw,
                        mode="wb",
                        compresslevel=self._compresslevel,
                        mtime=0,
                    ) as packed,
                ):
                    packed.write(normalized.encode("utf-8"))
                os.replace(temporary, path)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        return ArtifactRef(
            sha256=digest,
            uri=self._path(digest).resolve().as_uri(),
            chars=len(normalized),
            bytes=len(normalized.encode("utf-8")),
        )

    def put_bytes(self, data: bytes) -> ArtifactRef:
        """Store a binary payload as it is: an xlsx or a pdf is already packed."""
        digest = hashlib.sha256(data).hexdigest()
        path = self._binary_path(digest)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{digest}.{uuid4().hex}.tmp")
            try:
                temporary.write_bytes(data)
                os.replace(temporary, path)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        return ArtifactRef(
            sha256=digest,
            uri=path.resolve().as_uri(),
            chars=0,
            bytes=len(data),
        )

    def get(self, sha256: str) -> str:
        path = self._existing_text(sha256)
        if path is None:
            raise LookupError(f"artifact {sha256} is not in {self._root}")
        self._check_shard(path)
        try:
            # O_NOFOLLOW: a symlink planted at the digest path must not become a
            # way to serve a different file under a valid digest.
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            raise LookupError(f"artifact {sha256} is not in {self._root}") from None
        except OSError as exc:
            raise LookupError(f"artifact {sha256} is not readable: {exc}") from None
        try:
            if path.suffix == ".gz":
                with (
                    os.fdopen(descriptor, "rb") as raw,
                    gzip.open(raw, "rt", encoding="utf-8") as packed,
                ):
                    return _read_capped(packed, sha256)
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                return _read_capped(handle, sha256)
        except (OSError, EOFError, UnicodeDecodeError, zlib.error) as exc:
            # zlib.error is not an OSError: a damaged deflate stream used to
            # escape as a crash instead of a fail-closed "unreadable artifact".
            raise LookupError(f"artifact {sha256} is unreadable: {exc}") from None

    def get_bytes(self, sha256: str) -> bytes:
        path = self._binary_path(sha256)
        self._check_shard(path)
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            raise LookupError(f"binary artifact {sha256} is not in {self._root}") from None
        except OSError as exc:
            raise LookupError(f"binary artifact {sha256} is not readable: {exc}") from None
        with os.fdopen(descriptor, "rb") as handle:
            data = handle.read()
        if hashlib.sha256(data).hexdigest() != sha256:
            # Nothing downstream checks binary payloads, so the store does.
            raise LookupError(f"binary artifact {sha256} does not hash to its digest")
        return data

    def has(self, sha256: str) -> bool:
        try:
            return self._existing_text(sha256) is not None or self._binary_path(sha256).exists()
        except LookupError:
            return False
