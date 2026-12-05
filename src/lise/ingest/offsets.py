"""Provenance map for a normalised full text: which raw bytes became which chars.

A quote is only as trustworthy as the text it was checked against. This map
pins both sides of the normalisation (the raw source bytes and the canonical
text) by digest and records the byte-to-character runs that connect them. A
run is *exact* only when the raw bytes really decode to the emitted string, so
a consumer can tell a verbatim span from one that normalisation rewrote and
refuse to guess a raw citation for it.
"""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA = "lise.fulltext/1"
NORMALIZER = "lise.jats/1"
#: Every normalizer that may stamp a map this schema can carry. A new parser
#: adds its name here with a test; an unknown name stays a hard refusal.
NORMALIZERS = frozenset({NORMALIZER, "lise.tables/1", "lise.latex/1", "lise.external/1"})

__all__ = ["NORMALIZER", "NORMALIZERS", "SCHEMA", "Block", "OffsetMap", "Run"]

_RUN_KEYS = frozenset({"raw_start", "raw_end", "start", "end", "exact"})
_BLOCK_KEYS = frozenset({"locator", "kind", "start", "end", "raw_start", "raw_end"})
_MAP_KEYS = frozenset(
    {
        "schema",
        "normalizer",
        "unicode_version",
        "raw_sha256",
        "text_sha256",
        "chars",
        "runs",
        "blocks",
    }
)


@dataclass(frozen=True)
class Run:
    """One stretch of text copied from a known range of raw bytes."""

    raw_start: int
    raw_end: int
    start: int
    end: int
    exact: bool


@dataclass(frozen=True)
class Block:
    """One addressable unit of the canonical text and its raw extent."""

    locator: str
    kind: str
    start: int
    end: int
    raw_start: int
    raw_end: int


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _check_keys(value: dict[str, Any], expected: frozenset[str], label: str) -> None:
    actual = frozenset(value)
    if actual == expected:
        return
    unknown = sorted(actual - expected)
    if unknown:
        raise ValueError(f"unknown key in {label}: {unknown[0]}")
    raise ValueError(f"missing key in {label}: {sorted(expected - actual)[0]}")


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    return value


def _integer(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if value < 0:
        raise ValueError(f"{label} must not be negative")
    return value


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a boolean")
    return value


def _span(start: int, end: int, label: str) -> None:
    if end < start:
        raise ValueError(f"{label} has an inverted span")


@dataclass(frozen=True)
class OffsetMap:
    """An auditable description of one normalised full text."""

    schema: str
    normalizer: str
    unicode_version: str
    raw_sha256: str
    text_sha256: str
    chars: int
    runs: tuple[Run, ...]
    blocks: tuple[Block, ...]
    _run_ends: tuple[int, ...] = field(init=False, repr=False, compare=False, default=())
    _block_starts: tuple[int, ...] = field(init=False, repr=False, compare=False, default=())

    def __post_init__(self) -> None:
        # Runs and blocks are sorted and non-overlapping by construction; the
        # index makes lookups O(log n) instead of scanning a 2 MiB article.
        object.__setattr__(self, "_run_ends", tuple(run.end for run in self.runs))
        object.__setattr__(self, "_block_starts", tuple(block.start for block in self.blocks))

    def to_json(self) -> str:
        """Canonical JSON: stable key order, no whitespace, escaped Unicode."""
        payload = {
            "schema": self.schema,
            "normalizer": self.normalizer,
            "unicode_version": self.unicode_version,
            "raw_sha256": self.raw_sha256,
            "text_sha256": self.text_sha256,
            "chars": self.chars,
            "runs": [asdict(run) for run in self.runs],
            "blocks": [asdict(block) for block in self.blocks],
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @classmethod
    def from_json(cls, payload: str) -> OffsetMap:
        """Rebuild a map, refusing a foreign schema or an unexpected key."""
        data = _mapping(json.loads(payload), "offset map")
        _check_keys(data, _MAP_KEYS, "offset map")
        schema = _string(data["schema"], "schema")
        if schema != SCHEMA:
            raise ValueError(f"unsupported offset map schema: {schema!r}")
        normalizer = _string(data["normalizer"], "normalizer")
        if normalizer not in NORMALIZERS:
            raise ValueError(f"unsupported offset map normalizer: {normalizer!r}")

        runs: list[Run] = []
        for index, item in enumerate(data["runs"]):
            label = f"runs[{index}]"
            entry = _mapping(item, label)
            _check_keys(entry, _RUN_KEYS, label)
            raw_start = _integer(entry["raw_start"], f"{label}.raw_start")
            raw_end = _integer(entry["raw_end"], f"{label}.raw_end")
            start = _integer(entry["start"], f"{label}.start")
            end = _integer(entry["end"], f"{label}.end")
            _span(raw_start, raw_end, f"{label} raw")
            _span(start, end, f"{label} text")
            runs.append(
                Run(raw_start, raw_end, start, end, _boolean(entry["exact"], f"{label}.exact"))
            )

        blocks: list[Block] = []
        for index, item in enumerate(data["blocks"]):
            label = f"blocks[{index}]"
            entry = _mapping(item, label)
            _check_keys(entry, _BLOCK_KEYS, label)
            start = _integer(entry["start"], f"{label}.start")
            end = _integer(entry["end"], f"{label}.end")
            raw_start = _integer(entry["raw_start"], f"{label}.raw_start")
            raw_end = _integer(entry["raw_end"], f"{label}.raw_end")
            _span(start, end, f"{label} text")
            _span(raw_start, raw_end, f"{label} raw")
            blocks.append(
                Block(
                    _string(entry["locator"], f"{label}.locator"),
                    _string(entry["kind"], f"{label}.kind"),
                    start,
                    end,
                    raw_start,
                    raw_end,
                )
            )

        return cls(
            schema=schema,
            normalizer=normalizer,
            unicode_version=_string(data["unicode_version"], "unicode_version"),
            raw_sha256=_string(data["raw_sha256"], "raw_sha256"),
            text_sha256=_string(data["text_sha256"], "text_sha256"),
            chars=_integer(data["chars"], "chars"),
            runs=tuple(runs),
            blocks=tuple(blocks),
        )

    def block_at(self, start: int, end: int) -> Block | None:
        """Return the narrowest block containing the requested text span."""
        if start < 0 or end < start or end > self.chars:
            return None
        index = bisect_right(self._block_starts, start) - 1
        if index < 0:
            return None
        block = self.blocks[index]
        if block.start <= start and end <= block.end:
            return block
        return None

    def raw_span(self, start: int, end: int) -> tuple[int, int] | None:
        """Return the raw bytes for a span provably covered by exact runs.

        A character offset maps by a constant byte delta only when the run has
        one byte per character, or when the whole run is requested. Splitting a
        multibyte run without that guarantee would land inside a character, so
        it is refused instead of guessed.
        """
        if start < 0 or end < start or end > self.chars:
            return None
        if start == end:
            index = bisect_left(self._run_ends, start)
            for run in self.runs[max(0, index - 1) : index + 1]:
                if not run.exact:
                    continue
                if start == run.start:
                    return (run.raw_start, run.raw_start)
                if start == run.end:
                    return (run.raw_end, run.raw_end)
                if run.raw_end - run.raw_start == run.end - run.start:
                    offset = run.raw_start + (start - run.start)
                    return (offset, offset)
            return None

        cursor = start
        raw_start: int | None = None
        raw_end = 0
        index = bisect_right(self._run_ends, start)
        for run in self.runs[index:]:
            if run.start >= end:
                break
            if not run.exact:
                return None
            piece_start = max(run.start, start)
            piece_end = min(run.end, end)
            if piece_start != cursor:
                return None
            one_byte_per_char = run.raw_end - run.raw_start == run.end - run.start
            if piece_start == run.start:
                begin = run.raw_start
            elif one_byte_per_char:
                begin = run.raw_start + (piece_start - run.start)
            else:
                return None
            if piece_end == run.end:
                finish = run.raw_end
            elif one_byte_per_char:
                finish = run.raw_start + (piece_end - run.start)
            else:
                return None
            if raw_start is None:
                raw_start = begin
            elif begin != raw_end:
                return None
            raw_end = finish
            cursor = piece_end
        if raw_start is None or cursor != end:
            return None
        return (raw_start, raw_end)
