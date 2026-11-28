"""Tests for content-addressed artifacts and quote verification."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from lise.artifacts import (
    FileArtifactStore,
    InMemoryArtifactStore,
    check_quote,
    normalize_text,
    sha256_of,
)


def test_normalize_text_unifies_line_endings_and_composes_unicode() -> None:
    assert normalize_text("a\r\nb\rc") == "a\nb\nc"
    assert normalize_text("e\u0301") == "\u00e9"


def test_sha256_is_stable_and_content_addressed() -> None:
    assert sha256_of("abc") == sha256_of("abc")
    assert sha256_of("abc") != sha256_of("abd")
    assert len(sha256_of("abc")) == 64


def test_check_quote_accepts_the_exact_span() -> None:
    text = "ROCK inhibition raised phagocytosis in RPE cells."
    assert check_quote(text, (0, 35), text[0:35]) is None


def test_check_quote_rejects_a_quote_of_the_right_length() -> None:
    text = "ROCK inhibition raised phagocytosis in RPE cells."
    forged = "ROCK inhibition RAISED phagocytosis"
    assert len(forged) == 35
    problem = check_quote(text, (0, 35), forged)
    assert problem is not None
    assert "does not read" in problem


def test_check_quote_rejects_a_span_outside_the_text() -> None:
    problem = check_quote("short", (0, 40), "x" * 40)
    assert problem is not None
    assert "outside the artifact" in problem


def test_file_store_put_is_idempotent_and_content_addressed(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path)
    first = store.put("Full text of the paper.")
    second = store.put("Full text of the paper.")
    assert first.sha256 == second.sha256
    assert first.chars == len("Full text of the paper.")
    assert store.get(first.sha256) == "Full text of the paper."
    assert store.has(first.sha256)
    assert first.uri.startswith("file://")


def test_file_store_normalises_before_hashing(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path)
    reference = store.put("line one\r\nline two")
    assert store.get(reference.sha256) == "line one\nline two"


def test_file_store_missing_artifact_raises_lookup_error(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path)
    with pytest.raises(LookupError, match="not in"):
        store.get("0" * 64)


def test_file_store_layout_is_two_level(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path)
    reference = store.put("payload")
    path = tmp_path / reference.sha256[:2] / f"{reference.sha256}.txt.gz"
    assert path.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_file_store_stores_compressed_but_returns_the_text(tmp_path: Path) -> None:
    """Compression is a storage detail: the digest and the text are unchanged."""
    store = FileArtifactStore(tmp_path)
    payload = "The same sentence, repeated. " * 500

    reference = store.put(payload)

    assert reference.sha256 == sha256_of(payload)
    assert reference.bytes == len(payload.encode("utf-8"))
    stored = tmp_path / reference.sha256[:2] / f"{reference.sha256}.txt.gz"
    assert stored.stat().st_size < len(payload.encode("utf-8")) // 2
    assert store.get(reference.sha256) == payload
    assert store.has(reference.sha256) is True


def test_file_store_reads_an_uncompressed_legacy_artifact(tmp_path: Path) -> None:
    """A store written before compression keeps working."""
    store = FileArtifactStore(tmp_path)
    payload = "Legacy text"
    digest = sha256_of(payload)
    legacy = tmp_path / digest[:2] / f"{digest}.txt"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(payload, encoding="utf-8")

    assert store.has(digest) is True
    assert store.get(digest) == payload


def test_file_store_reports_a_corrupt_artifact(tmp_path: Path) -> None:
    """A truncated gzip file is a lookup problem, not a silent empty text."""
    store = FileArtifactStore(tmp_path)
    reference = store.put("text that will be truncated")
    path = tmp_path / reference.sha256[:2] / f"{reference.sha256}.txt.gz"
    path.write_bytes(path.read_bytes()[:10])

    with pytest.raises(LookupError, match="unreadable"):
        store.get(reference.sha256)


def test_file_store_refuses_a_key_that_is_not_a_digest(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path)
    with pytest.raises(LookupError, match="not a sha256 digest"):
        store.get("../../etc/passwd")
    assert store.has("../..") is False


def test_memory_store_round_trip() -> None:
    store = InMemoryArtifactStore()
    reference = store.put("text")
    assert store.has(reference.sha256)
    assert store.get(reference.sha256) == "text"
    assert not store.has("f" * 64)


def test_file_store_keeps_binary_payloads_apart_from_text(tmp_path: Path) -> None:
    """A supplement is stored byte for byte under its own digest."""
    store = FileArtifactStore(tmp_path)
    payload = b"\x50\x4b\x03\x04 binary payload" * 100

    reference = store.put_bytes(payload)

    assert reference.sha256 == hashlib.sha256(payload).hexdigest()
    assert reference.bytes == len(payload)
    assert store.get_bytes(reference.sha256) == payload
    assert store.has(reference.sha256) is True
    path = tmp_path / reference.sha256[:2] / f"{reference.sha256}.bin"
    assert path.exists()
    with pytest.raises(LookupError, match="binary"):
        store.get(reference.sha256)


def test_memory_store_keeps_binary_payloads(tmp_path: Path) -> None:
    """The in-memory store answers the same protocol as the file store."""
    store = InMemoryArtifactStore()

    reference = store.put_bytes(b"\x00\x01\x02")

    assert store.get_bytes(reference.sha256) == b"\x00\x01\x02"
    with pytest.raises(LookupError, match="binary artifact"):
        store.get_bytes("f" * 64)


def test_the_same_digest_can_be_stored_as_text_and_as_bytes(tmp_path: Path) -> None:
    """One digest, two forms: storing the bytes must not hide the text."""
    store = FileArtifactStore(tmp_path)
    payload = "text that is also bytes"
    raw = payload.encode("utf-8")

    as_bytes = store.put_bytes(raw)
    as_text = store.put(payload)

    assert as_bytes.sha256 == as_text.sha256
    assert store.get(as_bytes.sha256) == payload
    assert store.get_bytes(as_bytes.sha256) == raw
    assert (tmp_path / as_bytes.sha256[:2] / f"{as_bytes.sha256}.bin").exists()
    assert (tmp_path / as_bytes.sha256[:2] / f"{as_bytes.sha256}.txt.gz").exists()


def test_the_compressed_bytes_are_reproducible(tmp_path: Path) -> None:
    """Two stores produce identical gzip bytes for the same text."""
    payload = "A long enough text to compress. " * 200

    first = FileArtifactStore(tmp_path / "a").put(payload)
    second = FileArtifactStore(tmp_path / "b").put(payload)

    one = (tmp_path / "a" / first.sha256[:2] / f"{first.sha256}.txt.gz").read_bytes()
    two = (tmp_path / "b" / second.sha256[:2] / f"{second.sha256}.txt.gz").read_bytes()
    assert one == two
    assert first.sha256 == second.sha256


def test_get_bytes_detects_a_swapped_binary(tmp_path: Path) -> None:
    """A binary payload that does not hash to its digest is refused by the store."""
    store = FileArtifactStore(tmp_path)
    reference = store.put_bytes(b"the real payload")
    path = tmp_path / reference.sha256[:2] / f"{reference.sha256}.bin"
    path.write_bytes(b"a different payload")

    with pytest.raises(LookupError, match="does not hash"):
        store.get_bytes(reference.sha256)


def test_a_corrupted_text_artifact_is_a_lookup_error(tmp_path: Path) -> None:
    """A disk error or a flipped byte must not escape as a decompression crash."""
    store = FileArtifactStore(tmp_path / "artifacts")
    reference = store.put("The text the quotes were checked against.")
    path = next((tmp_path / "artifacts").rglob(reference.sha256 + ".txt.gz"))
    packed = path.read_bytes()
    # Keep the gzip header and trailer, break the deflate stream: that raises
    # zlib.error, which is not an OSError and used to escape the store.
    path.write_bytes(packed[:10] + b"\xff" * 20 + packed[-8:])

    with pytest.raises(LookupError, match="unreadable"):
        store.get(reference.sha256)


def test_compresslevel_must_be_an_integer(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="integer"):
        FileArtifactStore(tmp_path, compresslevel=2.5)  # type: ignore[arg-type]


def test_a_symlinked_shard_is_refused(tmp_path: Path) -> None:
    """A shard directory replaced by a symlink must not serve another file."""
    root = tmp_path / "store"
    outside = tmp_path / "outside"
    outside.mkdir()
    payload = "secret text"
    digest = sha256_of(payload)
    (outside / f"{digest}.txt").write_text(payload, encoding="utf-8")
    root.mkdir()
    (root / digest[:2]).symlink_to(outside, target_is_directory=True)

    store = FileArtifactStore(root)

    with pytest.raises(LookupError, match="symlink"):
        store.get(digest)
