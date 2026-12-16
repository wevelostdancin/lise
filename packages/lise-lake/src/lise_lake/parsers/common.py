"""Shared plumbing for the lake's full-text normalizers."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Sequence
from typing import Any
from xml.sax.saxutils import escape

from lise.artifacts import normalize_text
from lise.ingest.offsets import NORMALIZERS, SCHEMA, Block, OffsetMap, Run
from lise.ingest.pipeline import ParsedFullText

__all__ = ["SpanBuilder", "build_offset_map", "sha256_of_bytes", "verify_offset_map"]


def sha256_of_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_offset_map(
    *,
    raw: bytes,
    text: str,
    normalizer: str,
    runs: Sequence[tuple[int, int, int, int, bool]],
    blocks: Sequence[tuple[str, str, int, int, int, int]],
) -> dict[str, Any]:
    """Build the canonical OffsetMap JSON for one normalized text."""
    if normalizer not in NORMALIZERS:
        raise ValueError(f"unsupported offset map normalizer: {normalizer!r}")
    offset_map = OffsetMap(
        schema=SCHEMA,
        normalizer=normalizer,
        unicode_version=unicodedata.unidata_version,
        raw_sha256=sha256_of_bytes(raw),
        text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        chars=len(text),
        runs=tuple(Run(*run) for run in runs),
        blocks=tuple(Block(*block) for block in blocks),
    )
    result: dict[str, Any] = json.loads(offset_map.to_json())
    return result


def verify_offset_map(raw: bytes, parsed: ParsedFullText) -> None:
    """Refuse a map that does not describe exactly these bytes and this text.

    Beyond the schema check this pins both digests, every text/raw bound and
    every exact run: a one-byte shift of an exact run no longer decodes to the
    text span it claims, so it raises instead of passing.
    """
    offset_map = OffsetMap.from_json(json.dumps(parsed.offset_map))
    text = parsed.text
    if offset_map.chars != len(text):
        raise ValueError(f"map claims {offset_map.chars} chars, text has {len(text)}")
    if offset_map.text_sha256 != hashlib.sha256(text.encode("utf-8")).hexdigest():
        raise ValueError("map text_sha256 does not match the text")
    if offset_map.raw_sha256 != sha256_of_bytes(raw):
        raise ValueError("map raw_sha256 does not match the raw bytes")
    previous_end = 0
    for index, run in enumerate(offset_map.runs):
        if run.start < previous_end:
            raise ValueError(
                f"runs[{index}] is not sorted by text start or overlaps its predecessor"
            )
        previous_end = run.end
        if run.end > len(text) or run.start > run.end:
            raise ValueError(f"runs[{index}] text span is outside the text")
        if run.raw_end > len(raw) or run.raw_start > run.raw_end:
            raise ValueError(f"runs[{index}] raw span is outside the source")
        if run.exact:
            try:
                decoded = raw[run.raw_start : run.raw_end].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"runs[{index}] exact span is not UTF-8") from exc
            if decoded != text[run.start : run.end]:
                raise ValueError(f"runs[{index}] exact span does not match the text")
    previous_block_end = 0
    for index, block in enumerate(offset_map.blocks):
        if block.start < previous_block_end:
            raise ValueError(
                f"blocks[{index}] is not sorted by text start or overlaps its predecessor"
            )
        previous_block_end = block.end
        if block.end > len(text) or block.start > block.end:
            raise ValueError(f"blocks[{index}] text span is outside the text")
        if block.raw_end > len(raw) or block.raw_start > block.raw_end:
            raise ValueError(f"blocks[{index}] raw span is outside the source")


class SpanBuilder:
    """Assemble canonical text while remembering where each piece came from."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.parts: list[str] = []
        self.length = 0
        self.runs: list[tuple[int, int, int, int, bool]] = []
        self.blocks: list[tuple[str, str, int, int, int, int]] = []
        self._cursor = 0

    def _locate(self, needle: str) -> tuple[int, int, bool] | None:
        # Search only forward. A fallback from byte 0 would attribute a second
        # occurrence of a value to the first occurrence's bytes, which turns a
        # wrong raw citation into a plausible-looking one.
        encoded = needle.encode("utf-8")
        index = self.raw.find(encoded, self._cursor)
        if index >= 0:
            self._cursor = index + len(encoded)
            return index, index + len(encoded), True
        escaped = escape(needle).encode("utf-8")
        index = self.raw.find(escaped, self._cursor)
        if index >= 0:
            self._cursor = index + len(escaped)
            return index, index + len(escaped), False
        # JSON exports escape quotes and control characters, not XML entities.
        json_escaped = json.dumps(needle, ensure_ascii=False)[1:-1].encode("utf-8")
        index = self.raw.find(json_escaped, self._cursor)
        if index >= 0:
            self._cursor = index + len(json_escaped)
            return index, index + len(json_escaped), False
        return None

    def emit(self, piece: str, *, source: str | None = None) -> tuple[int, int]:
        """Append one normalized line; return its text span."""
        # The corpus stores NFC text. Normalizing here (rather than after the
        # map is built) keeps every run and block offset aligned with the text
        # the reader will actually see.
        piece = normalize_text(piece)
        if self.parts:
            self.parts.append("\n")
            self.length += 1
        start = self.length
        self.parts.append(piece)
        self.length += len(piece)
        if source is not None:
            self.value_run(start, source)
        return start, self.length

    def value_run(self, line_start: int, value: str) -> None:
        """Record a run for one value inside the emitted line."""
        if not value or not self.parts:
            return
        canonical = normalize_text(value)
        offset = self.parts[-1].find(canonical)
        if offset < 0:
            return
        # Locate the original spelling in the raw source: an NFD value may
        # still be verbatim there even though the stored text is NFC.
        span = self._locate(value)
        if span is None:
            return
        raw_start, raw_end, exact = span
        self.runs.append(
            (
                raw_start,
                raw_end,
                line_start + offset,
                line_start + offset + len(canonical),
                exact and canonical == value,
            )
        )

    def block(self, locator: str, kind: str, start: int, end: int) -> None:
        """Close one addressable unit with the raw extent of its runs."""
        inside = [run for run in self.runs if start <= run[2] and run[3] <= end]
        raw_start = inside[0][0] if inside else 0
        raw_end = inside[-1][1] if inside else 0
        self.blocks.append((locator, kind, start, end, raw_start, raw_end))

    def text(self) -> str:
        return "".join(self.parts)
