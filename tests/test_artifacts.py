"""Tests for content-addressed artifacts and quote verification."""

from __future__ import annotations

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
    path = tmp_path / reference.sha256[:2] / f"{reference.sha256}.txt"
    assert path.exists()
    assert not list(tmp_path.glob("*.tmp"))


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
