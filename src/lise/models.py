"""Typed corpus entities and their provenance rules.

The corpus is the research memory of a topic: papers, the claims read out of
them, the methods they document and the hypotheses built on top. Each entity is
a small typed JSON payload; anything bulky (PDFs, full texts, dumps) is an
artifact on disk and only a path plus a digest enters the corpus.

Rules enforced here, and in lise.service:

* a paper names at least one identifier (pmid, pmcid, doi, openalex_id) -- a
  paper nobody can look up is not evidence;
* a claim names the paper, the locator and the exact quote, with the character
  offsets of that quote in the source, and carries a citation token;
* a method names the paper and the locator that documents it;
* the payload stays within MAX_PAYLOAD_BYTES -- the database holds metadata,
  never bulk data.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

__all__ = [
    "ALLOWED_USE",
    "ENTITY_MODELS",
    "EVIDENCE_RELATIONS",
    "HYPOTHESIS_STATUSES",
    "MAX_ABSTRACT_CHARS",
    "MAX_PAYLOAD_BYTES",
    "MAX_QUOTE_CHARS",
    "SOURCE_KINDS",
    "Claim",
    "CorpusEntity",
    "EntityKind",
    "Hypothesis",
    "Method",
    "Paper",
    "ValidationError",
    "canonical_payload",
    "citation_token",
    "payload_size",
]

EntityKind = Literal["paper", "claim", "method", "hypothesis"]

#: Upper bound on the JSON payload of one entity (bytes, UTF-8).
MAX_PAYLOAD_BYTES = 4 * 1024

#: A quote is a sentence or a paragraph, not a section: the budget stays small.
MAX_QUOTE_CHARS = 2000

#: An abstract is stored for retrieval, not for full-text search of the article.
MAX_ABSTRACT_CHARS = 3000

#: Where a paper record came from. "manual" is a hand-entered record.
SOURCE_KINDS = frozenset(
    {
        "pubmed",
        "europepmc",
        "openalex",
        "crossref",
        "biorxiv",
        "medrxiv",
        "unpaywall",
        "manual",
    }
)

#: What the source license allows. "unknown" is honest, not permissive.
ALLOWED_USE = frozenset({"open", "non_commercial", "unknown"})

#: Statuses a hypothesis can carry. blocked is a question for a human, not a
#: verdict: it waits with a reason instead of concluding.
HYPOTHESIS_STATUSES = frozenset({"open", "supported", "refuted", "blocked"})

#: How a piece of evidence bears on a hypothesis.
EVIDENCE_RELATIONS = frozenset({"supports", "refutes", "neutral"})


class ValidationError(ValueError):
    """An entity would lose its provenance or exceed the payload budget."""


@dataclass(frozen=True)
class Paper:
    """A publication, with the identifiers and the freshness of its record."""

    title: str
    authors: tuple[str, ...]
    year: int
    abstract: str = ""
    pmid: str | None = None
    pmcid: str | None = None
    doi: str | None = None
    openalex_id: str | None = None
    #: Adapter that produced the record; "manual" for a hand-entered one.
    source: str = "manual"
    #: When the record was fetched, ISO-8601 UTC.
    retrieved_at: str = ""
    #: When the article was published, ISO-8601 date (may differ from year).
    published_at: str = ""
    #: The license as the source stated it (SPDX id, "cc-by-nc-4.0", ...).
    license: str = ""
    #: What that license allows; "unknown" is not a synonym for open.
    allowed_use: str = "unknown"
    is_retracted: bool = False
    #: When retraction was last checked. Required once is_retracted is set.
    retraction_checked_at: str | None = None


@dataclass(frozen=True)
class Claim:
    """One factual sentence read out of a paper at a citable locator."""

    text: str
    paper_id: str
    locator: str
    #: The quote verbatim, as it appears in the source.
    quote: str
    #: Character offsets (start, end) of that quote in the source text; the
    #: length must equal len(quote), so a quote cannot drift from its span.
    quote_offsets: tuple[int, int]
    #: What the model prints instead of a DOI: resolved by the renderer, so a
    #: hallucinated identifier cannot survive into a report.
    citation_token: str = ""


@dataclass(frozen=True)
class Method:
    """A method or protocol and the paper that documents it."""

    description: str
    paper_id: str
    locator: str


@dataclass(frozen=True)
class Hypothesis:
    """A hypothesis and the version of its status."""

    text: str
    status: str = "open"
    #: Append-only history: every status change is a new version, never an edit.
    version: int = 1
    #: One line saying what decided this version.
    note: str | None = None
    #: Why the hypothesis is blocked (only for status "blocked").
    blocked_reason: str | None = None


#: The dataclass that types the payload of each entity kind.
ENTITY_MODELS: dict[str, type[Any]] = {
    "paper": Paper,
    "claim": Claim,
    "method": Method,
    "hypothesis": Hypothesis,
}


def payload_size(payload: Mapping[str, Any]) -> int:
    """Size of a payload as stored: canonical JSON, UTF-8 bytes."""
    return len(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def citation_token(paper_id: str, offsets: tuple[int, int], quote: str) -> str:
    """A short, stable token for one quoted span of one paper.

    Deterministic on purpose: the same span of the same paper gets the same
    token, so a repeated quote is recognisable and a report can be re-rendered
    without the corpus. The token carries no meaning beyond identity.
    """
    material = f"{paper_id}|{offsets[0]}|{offsets[1]}|{quote}".encode()
    return "c" + hashlib.sha256(material).hexdigest()[:12]


def _text(value: object, field: str, *, limit: int | None = None) -> str:
    """A required non-blank string, optionally bounded."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    text = value.strip()
    if limit is not None and len(text) > limit:
        raise ValidationError(f"{field} is {len(text)} characters; the limit is {limit}")
    return text


def _optional_text(value: object) -> str | None:
    """An optional identifier: blank becomes None, never an empty string."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("an identifier must be a string")
    text = value.strip()
    return text or None


def _validate_paper(body: dict[str, Any]) -> dict[str, Any]:
    body["title"] = _text(body.get("title"), "title")
    authors = body.get("authors")
    if not isinstance(authors, (list, tuple)) or not authors:
        raise ValidationError("a paper needs at least one author")
    clean_authors = [_text(author, "author") for author in authors]
    for name in ("pmid", "pmcid", "doi", "openalex_id"):
        body[name] = _optional_text(body.get(name))
    if not any(body[name] for name in ("pmid", "pmcid", "doi", "openalex_id")):
        raise ValidationError(
            "a paper needs at least one identifier (pmid, pmcid, doi or openalex_id)"
        )
    year = body.get("year")
    if isinstance(year, bool) or not isinstance(year, int):
        raise ValidationError("year must be an integer")
    if not 1500 <= year <= 2100:
        raise ValidationError(f"year {year} is outside 1500..2100")
    abstract = body.get("abstract") or ""
    if not isinstance(abstract, str):
        raise ValidationError("abstract must be a string")
    if len(abstract) > MAX_ABSTRACT_CHARS:
        raise ValidationError(
            f"abstract is {len(abstract)} characters; the limit is {MAX_ABSTRACT_CHARS}"
        )
    source = body.get("source") or "manual"
    if source not in SOURCE_KINDS:
        raise ValidationError(f"unknown source {source!r}: expected one of {sorted(SOURCE_KINDS)}")
    allowed_use = body.get("allowed_use") or "unknown"
    if allowed_use not in ALLOWED_USE:
        raise ValidationError(
            f"unknown allowed_use {allowed_use!r}: expected one of {sorted(ALLOWED_USE)}"
        )
    retracted = bool(body.get("is_retracted"))
    checked = _optional_text(body.get("retraction_checked_at"))
    if retracted and not checked:
        raise ValidationError("a retracted paper needs retraction_checked_at")
    return {
        **body,
        "authors": clean_authors,
        "source": source,
        "allowed_use": allowed_use,
        "abstract": abstract,
        "is_retracted": retracted,
        "retraction_checked_at": checked,
        "retrieved_at": str(body.get("retrieved_at") or ""),
        "published_at": str(body.get("published_at") or ""),
        "license": str(body.get("license") or ""),
    }


def _validate_claim(body: dict[str, Any]) -> dict[str, Any]:
    body["text"] = _text(body.get("text"), "text")
    body["paper_id"] = _text(body.get("paper_id"), "paper_id")
    body["locator"] = _text(body.get("locator"), "locator")
    quote = body.get("quote")
    if not isinstance(quote, str) or not quote:
        raise ValidationError("a claim needs the quote it was read from")
    if len(quote) > MAX_QUOTE_CHARS:
        raise ValidationError(f"quote is {len(quote)} characters; the limit is {MAX_QUOTE_CHARS}")
    raw = body.get("quote_offsets")
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValidationError("quote_offsets must be a (start, end) pair")
    start, end = raw
    for value in (start, end):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError("quote_offsets must be integers")
    if start < 0 or end <= start:
        raise ValidationError(f"quote_offsets ({start}, {end}) are not a forward span")
    if end - start != len(quote):
        raise ValidationError(
            f"quote_offsets ({start}, {end}) span {end - start} characters, "
            f"but the quote is {len(quote)}: the quote must be verbatim"
        )
    offsets = (start, end)
    return {
        **body,
        "quote": quote,
        "quote_offsets": list(offsets),
        "citation_token": citation_token(body["paper_id"], offsets, quote),
    }


def _validate_method(body: dict[str, Any]) -> dict[str, Any]:
    return {
        **body,
        "description": _text(body.get("description"), "description"),
        "paper_id": _text(body.get("paper_id"), "paper_id"),
        "locator": _text(body.get("locator"), "locator"),
    }


def _validate_hypothesis(body: dict[str, Any]) -> dict[str, Any]:
    status = body.get("status") or "open"
    if status not in HYPOTHESIS_STATUSES:
        raise ValidationError(
            f"unknown hypothesis status {status!r}: expected one of {sorted(HYPOTHESIS_STATUSES)}"
        )
    version = body.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValidationError("version must be a positive integer")
    reason = _optional_text(body.get("blocked_reason"))
    if status == "blocked" and not reason:
        raise ValidationError("a blocked hypothesis needs a blocked_reason")
    if status != "blocked" and reason:
        raise ValidationError("only a blocked hypothesis carries a blocked_reason")
    note = body.get("note")
    if note is not None and not isinstance(note, str):
        raise ValidationError("note must be a string")
    return {
        **body,
        "text": _text(body.get("text"), "text"),
        "status": status,
        "version": version,
        "note": note,
        "blocked_reason": reason,
    }


_VALIDATORS = {
    "paper": _validate_paper,
    "claim": _validate_claim,
    "method": _validate_method,
    "hypothesis": _validate_hypothesis,
}


def canonical_payload(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a payload against the model and the rules of its kind.

    The single entry point of payload validation: shape (the dataclass) first,
    then the provenance rules of the kind, then the size budget. The result is
    JSON-native (lists, not tuples) and safe to store.

    Raises:
        ValidationError: Unknown kind, a payload that does not match its model,
            a broken provenance rule, or one larger than MAX_PAYLOAD_BYTES.
    """
    model = ENTITY_MODELS.get(kind)
    if model is None:
        raise ValidationError(f"unknown corpus entity kind {kind!r}")
    try:
        entity = model(**dict(payload))
    except TypeError as exc:
        raise ValidationError(f"{kind} payload does not match its model: {exc}") from exc
    body = _VALIDATORS[kind](asdict(entity))
    size = payload_size(body)
    if size > MAX_PAYLOAD_BYTES:
        raise ValidationError(
            f"{kind} payload is {size} bytes; the corpus budget is {MAX_PAYLOAD_BYTES}"
            " (bulk data belongs in an artifact)"
        )
    return body


@dataclass(frozen=True)
class CorpusEntity:
    """One stored corpus row: typed payload plus where it came from."""

    id: str
    kind: str
    topic_id: str | None
    session_id: str | None
    created_at: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if self.kind not in ENTITY_MODELS:
            raise ValidationError(f"unknown corpus entity kind {self.kind!r}")
        size = payload_size(self.payload)
        if size > MAX_PAYLOAD_BYTES:
            raise ValidationError(
                f"{self.kind} payload is {size} bytes; the corpus budget is {MAX_PAYLOAD_BYTES}"
            )
