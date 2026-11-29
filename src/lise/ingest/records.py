"""What a source returns, before it becomes a corpus paper.

A SourceRecord is the narrow waist of the ingestion layer: every adapter
normalises its response into this one shape, and only this shape is cached,
mapped to a Paper and handed to the service layer. Keeping it separate from
Paper is deliberate: a record may carry facts the corpus payload cannot hold
(referenced works, the raw response digest, the full-text URL), and Paper stays
small enough for the 4 KiB budget.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from lise.models import (
    LOCAL_ID_PATTERN,
    MAX_ABSTRACT_CHARS,
    Paper,
    canonical_identifiers,
    normalize_identifier,
)

__all__ = [
    "NETWORK_ID_SCHEMES",
    "SOURCE_ID_SCHEMES",
    "SourceId",
    "SourceRecord",
    "parse_source_id",
]

#: Schemes an ingestion request may name. The first four are corpus identity
#: schemes; arxiv is a preprint identity that a paper may carry until it gains
#: a DOI. "local" is a hand-supplied identity: it is never fetched over a network.
SOURCE_ID_SCHEMES: tuple[str, ...] = ("doi", "pmid", "pmcid", "openalex_id", "arxiv", "local")

#: The subset an adapter may resolve: a local id names no fetchable source.
NETWORK_ID_SCHEMES: tuple[str, ...] = tuple(
    scheme for scheme in SOURCE_ID_SCHEMES if scheme != "local"
)

#: What a value may look like after normalisation. These are not just identity
#: checks: a value goes into a query string or a filter expression, so a pipe,
#: quote or comma in it could rewrite the request the adapter sends.
_VALUE_PATTERNS: dict[str, re.Pattern[str]] = {
    "doi": re.compile(r'10\.[0-9]{4,9}/[^\s"|,<>]+'),
    "pmid": re.compile(r"[0-9]+"),
    "pmcid": re.compile(r"PMC[0-9]+"),
    "openalex_id": re.compile(r"W[0-9]+"),
    "arxiv": re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z.-]*/[0-9]{7})"),
    "local": LOCAL_ID_PATTERN,
}


def _canonical(scheme: str, value: str) -> str:
    normalised = normalize_identifier(scheme, value)
    if not normalised:
        raise ValueError(f"empty {scheme} identifier")
    return normalised


@dataclass(frozen=True)
class SourceId:
    """One canonical identifier a source can look up."""

    scheme: str
    value: str

    def __post_init__(self) -> None:
        if self.scheme not in SOURCE_ID_SCHEMES:
            raise ValueError(
                f"unknown identifier scheme {self.scheme!r}: expected one of {SOURCE_ID_SCHEMES}"
            )
        canonical = _canonical(self.scheme, self.value)
        if _VALUE_PATTERNS[self.scheme].fullmatch(canonical) is None:
            raise ValueError(f"malformed {self.scheme} identifier {canonical!r}")
        object.__setattr__(self, "value", canonical)

    @property
    def key(self) -> str:
        """The cache key and dictionary key of this identifier."""
        return f"{self.scheme}:{self.value}"

    def __str__(self) -> str:
        return self.key


#: Hosts that own a DOI link. A substring test would accept
#: "https://evil.example/?next=doi.org/10.1/x" as a DOI, so the host is parsed.
_DOI_HOSTS = frozenset({"doi.org", "dx.doi.org", "www.doi.org"})


def _doi_path_from_url(text: str) -> str | None:
    """The DOI path of a link on a DOI host, with or without a scheme.

    Returns None for any other host, so "https://evil.example/?next=doi.org/..."
    is not read as a DOI.
    """
    candidate = text if "://" in text else f"https://{text}"
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    if (parts.hostname or "").lower() not in _DOI_HOSTS:
        return None
    path = parts.path.strip("/")
    return path or None


def parse_source_id(text: str) -> SourceId:
    """Parse a user-facing identifier such as doi:10.1/x, PMID:42 or 2101.00001.

    An explicit scheme prefix always wins; without one the shape decides. The
    heuristics are deliberately narrow: guessing wrong here would fetch a
    different paper than the user asked for.
    """
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("an identifier cannot be empty")
    prefix, separator, rest = cleaned.partition(":")
    if separator and prefix.lower() in SOURCE_ID_SCHEMES and rest.strip():
        return SourceId(prefix.lower(), rest)
    lowered = cleaned.lower()
    if lowered.startswith("10."):
        return SourceId("doi", cleaned)
    doi_path = _doi_path_from_url(cleaned)
    if doi_path is not None:
        return SourceId("doi", doi_path)
    if cleaned.upper().startswith("PMC") and cleaned[3:].isdigit():
        return SourceId("pmcid", cleaned)
    if cleaned.isdigit():
        return SourceId("pmid", cleaned)
    if cleaned.upper().startswith("W") and cleaned[1:].isdigit():
        return SourceId("openalex_id", cleaned)
    if _looks_like_arxiv(cleaned):
        return SourceId("arxiv", cleaned)
    raise ValueError(
        f"cannot tell what kind of identifier {text!r} is;"
        " use a scheme prefix such as doi:, pmid:, pmcid:, openalex_id:, arxiv: or local:"
    )


def _looks_like_arxiv(text: str) -> bool:
    if "/" in text:
        archive, _, number = text.partition("/")
        return archive.replace("-", "").isalpha() and number.isdigit()
    head, _, tail = text.partition(".")
    return head.isdigit() and tail.isdigit()


@dataclass(frozen=True)
class SourceRecord:
    """One normalised record as a source stated it."""

    source: str
    #: The source's own identifier of the item, e.g. an OpenAlex work id.
    source_id: str
    title: str
    authors: tuple[str, ...]
    year: int
    abstract: str = ""
    doi: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    openalex_id: str | None = None
    arxiv_id: str | None = None
    #: Publication date as the source stated it, ISO-8601 when possible.
    published_at: str = ""
    #: The licence statement exactly as the source stated it.
    license: str = ""
    #: The source's own open-access verdict; None means the source did not say.
    is_open_access: bool | None = None
    #: The source's own retraction flag; the watcher cross-checks it.
    is_retracted: bool = False
    retraction_checked_at: str | None = None
    #: Identifiers of retraction notices the source named (DOI, PMID, URL).
    retraction_notices: tuple[str, ...] = ()
    #: Identifiers of corrections/errata the source named.
    correction_notices: tuple[str, ...] = ()
    #: Identifiers of expressions of concern the source named.
    concern_notices: tuple[str, ...] = ()
    #: Works this one cites, in the source's canonical ids (citation graph).
    referenced_works: tuple[str, ...] = ()
    #: Where the full text of this record can be fetched, when the source offers it.
    full_text_url: str = ""
    #: How that full text is encoded; "jats" is the only kind L0 parses.
    full_text_kind: str = ""
    #: The URL of the response that produced this record (provenance).
    source_url: str = ""
    #: Digest of the raw response that produced this record.
    raw_sha256: str = ""
    #: When the record was fetched, ISO-8601 UTC.
    retrieved_at: str = ""

    def identifiers(self) -> dict[str, str]:
        """The canonical corpus identifiers this record carries."""
        return canonical_identifiers(
            {
                "doi": self.doi,
                "pmid": self.pmid,
                "pmcid": self.pmcid,
                "openalex_id": self.openalex_id,
                "arxiv_id": self.arxiv_id,
            }
        )

    def paper(self, *, allowed_use: str = "unknown") -> Paper:
        """Map the record to a Paper, refusing records that cannot be looked up.

        A record without a title, an author, a year or an external identifier is
        not evidence; failing here with the reason lets the pipeline report the
        item instead of attaching an anonymous row.
        """
        title = self.title.strip()
        if not title:
            raise ValueError("the record has no title")
        if not self.authors:
            raise ValueError("the record has no authors")
        identifiers = self.identifiers()
        if not identifiers:
            raise ValueError("the record has no external identifier")
        year = self.year if 1500 <= self.year <= 2100 else _year_from_date(self.published_at)
        if year is None:
            raise ValueError("the record has no usable year")
        return Paper(
            title=title,
            authors=tuple(self.authors),
            year=year,
            abstract=self.abstract[:MAX_ABSTRACT_CHARS],
            pmid=identifiers.get("pmid"),
            pmcid=identifiers.get("pmcid"),
            doi=identifiers.get("doi"),
            openalex_id=identifiers.get("openalex_id"),
            arxiv_id=identifiers.get("arxiv"),
            source=self.source,
            retrieved_at=self.retrieved_at,
            published_at=self.published_at,
            license=self.license,
            allowed_use=allowed_use,
            # A source flag is not a check: only RetractionWatcher may set these,
            # because it also records when and against which sources it looked.
            is_retracted=False,
            retraction_checked_at=None,
        )

    def to_json(self) -> str:
        """Serialise canonically, so a cached record has a stable digest."""
        return json.dumps(
            {"v": 1, **asdict(self)},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )

    @classmethod
    def from_json(cls, payload: str) -> SourceRecord:
        """Decode a cached record; unknown versions and shapes are refused."""
        data = json.loads(payload)
        if not isinstance(data, dict) or data.get("v") != 1:
            raise ValueError("unsupported cached record version")
        data.pop("v", None)
        try:
            return cls(
                source=str(data["source"]),
                source_id=str(data["source_id"]),
                title=str(data["title"]),
                authors=tuple(data["authors"]),
                year=int(data["year"]),
                abstract=str(data.get("abstract", "")),
                doi=data.get("doi"),
                pmid=data.get("pmid"),
                pmcid=data.get("pmcid"),
                openalex_id=data.get("openalex_id"),
                arxiv_id=data.get("arxiv_id"),
                published_at=str(data.get("published_at", "")),
                license=str(data.get("license", "")),
                is_open_access=data.get("is_open_access"),
                is_retracted=bool(data.get("is_retracted", False)),
                retraction_checked_at=data.get("retraction_checked_at"),
                retraction_notices=tuple(data.get("retraction_notices", ())),
                correction_notices=tuple(data.get("correction_notices", ())),
                concern_notices=tuple(data.get("concern_notices", ())),
                referenced_works=tuple(data.get("referenced_works", ())),
                full_text_url=str(data.get("full_text_url", "")),
                full_text_kind=str(data.get("full_text_kind", "")),
                source_url=str(data.get("source_url", "")),
                raw_sha256=str(data.get("raw_sha256", "")),
                retrieved_at=str(data.get("retrieved_at", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"malformed cached record: {exc}") from exc


def _year_from_date(value: str) -> int | None:
    """The first four digits of an ISO-ish date, when they look like a year."""
    head = value.strip()[:4]
    if len(head) == 4 and head.isdigit():
        year = int(head)
        if 1500 <= year <= 2100:
            return year
    return None
