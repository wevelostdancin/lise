"""Stream local snapshots into the lake: JSONL, PubMed XML, PMC CSV.

Every loader reads its file incrementally (a baseline dump is gigabytes) and
upserts in batches. A record is merged into an existing work when one of its
identifiers already names that work, so an OpenAlex row and a PubMed row about
the same paper become one work instead of two.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from lise.models import ValidationError, normalize_identifier
from lise_lake.store import LakeStore

__all__ = [
    "IngestReport",
    "ingest_arxiv",
    "ingest_openalex",
    "ingest_pmc_inventory",
    "ingest_pubmed_xml",
    "ingest_vectors",
]

BATCH = 2_000


@dataclass(frozen=True)
class IngestReport:
    """What one snapshot pass wrote; unknown references are counted, not refused."""

    works: int = 0
    citations: int = 0
    vectors: int = 0
    unknown_references: int = 0
    skipped: int = 0


def _identifier(scheme: str, value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return normalize_identifier(scheme, value)


def _openalex_id(value: Any) -> str | None:
    return _identifier("openalex_id", value)


def _abstract_from_inverted(index: Any) -> str:
    if not isinstance(index, Mapping):
        return ""
    positions: list[tuple[int, str]] = []
    for word, spots in index.items():
        if not isinstance(spots, Sequence) or isinstance(spots, (str, bytes)):
            continue
        for spot in spots:
            if isinstance(spot, int):
                positions.append((spot, str(word)))
    positions.sort()
    return " ".join(word for _, word in positions)


def _openalex_identifiers(row: Mapping[str, Any]) -> dict[str, str]:
    raw = row.get("ids") if isinstance(row.get("ids"), Mapping) else {}
    found: dict[str, str] = {}
    for scheme in ("doi", "pmid", "pmcid"):
        value = raw.get(scheme) if isinstance(raw, Mapping) else None
        if value is None and scheme == "doi":
            value = row.get("doi")
        normalized = _identifier(scheme, value)
        if normalized is not None:
            found[scheme] = normalized
    return found


def _pending_key(identifiers: Mapping[str, str]) -> tuple[str, str] | None:
    for scheme in ("doi", "pmid", "pmcid"):
        value = identifiers.get(scheme)
        if value is not None:
            return scheme, value
    return None


def _register_pending(
    pending: dict[tuple[str, str], str], identifiers: Mapping[str, str], work_id: str
) -> None:
    for scheme, value in identifiers.items():
        pending[(scheme, value)] = work_id


def _resolve_known(
    pending: Mapping[tuple[str, str], str],
    identifiers: Mapping[str, str],
    store: LakeStore,
    native: str | None,
) -> str | None:
    key = _pending_key(identifiers)
    if key is not None and key in pending:
        return pending[key]
    known = store.find_work_id(
        doi=identifiers.get("doi"),
        pmid=identifiers.get("pmid"),
        pmcid=identifiers.get("pmcid"),
        arxiv_id=identifiers.get("arxiv"),
    )
    if known is None and native is not None:
        known = store.resolve_alias(native)
    return known


def _openalex_work(
    row: Mapping[str, Any], store: LakeStore, *, known: str | None = None
) -> dict[str, Any] | None:
    identifiers = _openalex_identifiers(row)
    native = _openalex_id(row.get("id"))
    if known is None:
        known = _resolve_known({}, identifiers, store, native)
    work_id = known or native
    if work_id is None:
        doi = identifiers.get("doi")
        work_id = f"doi:{doi}" if doi else None
    if work_id is None:
        return None
    access = row.get("open_access") if isinstance(row.get("open_access"), Mapping) else {}
    primary = (
        row.get("primary_location") if isinstance(row.get("primary_location"), Mapping) else {}
    )
    best = row.get("best_oa_location") if isinstance(row.get("best_oa_location"), Mapping) else {}
    license_name = primary.get("license") if isinstance(primary, Mapping) else ""
    oa_url = best.get("pdf_url") if isinstance(best, Mapping) else None
    oa_url = oa_url or (access.get("oa_url") if isinstance(access, Mapping) else None)
    year = row.get("publication_year")
    return {
        "work_id": work_id,
        "doi": identifiers.get("doi", ""),
        "pmid": identifiers.get("pmid", ""),
        "pmcid": identifiers.get("pmcid", ""),
        "title": str(row.get("title") or ""),
        "abstract": _abstract_from_inverted(row.get("abstract_inverted_index")),
        "year": int(year) if isinstance(year, int) else None,
        "published_day": str(row.get("publication_date") or "")[:10],
        "is_oa": bool(access.get("is_oa")) if isinstance(access, Mapping) else False,
        "license": str(license_name or ""),
        "is_retracted": bool(row.get("is_retracted")),
        "cited_by_count": int(row.get("cited_by_count") or 0),
        "oa_body_uri": str(oa_url or ""),
        "best_quartile_rank": "",
    }


def _iter_jsonl(path: Path) -> Iterator[Mapping[str, Any]]:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except ValueError as exc:
                raise ValidationError(f"{path}: a snapshot line is not JSON: {exc}") from exc
            if not isinstance(row, Mapping):
                raise ValidationError(f"{path}: a snapshot line is not an object")
            yield row


def ingest_openalex(path: Path, store: LakeStore, *, batch: int = BATCH) -> IngestReport:
    """Load an OpenAlex works JSONL: rows, referenced works, and their edges.

    Identifiers seen in the current batch resolve to the same work, so a dump
    that repeats a DOI does not produce two rows; references are staged on disk
    and resolved after the whole file, so a baseline-sized dump never holds the
    citation list in memory.
    """
    works = 0
    buffer: list[dict[str, Any]] = []
    pending: dict[tuple[str, str], str] = {}
    edges: list[tuple[str, str]] = []
    aliases: list[tuple[str, str]] = []
    for row in _iter_jsonl(path):
        identifiers = _openalex_identifiers(row)
        native = _openalex_id(row.get("id"))
        known = _resolve_known(pending, identifiers, store, native)
        record = _openalex_work(row, store, known=known)
        if record is None:
            continue
        work_id = str(record["work_id"])
        buffer.append(record)
        _register_pending(pending, identifiers, work_id)
        if known is not None and native is not None and native != known:
            # The row merged into a work keyed by another source: keep the
            # native id as an alias, or later references to it become unknown.
            aliases.append((native, known))
        for raw in row.get("referenced_works") or ():
            cited = _openalex_id(raw)
            if cited is not None:
                edges.append((work_id, cited))
        if len(buffer) >= batch:
            works += store.upsert_works(buffer)
            for alias, target in aliases:
                store.add_alias(alias, target)
            store.buffer_citations(edges)
            buffer.clear()
            edges.clear()
            aliases.clear()
    if buffer:
        works += store.upsert_works(buffer)
        for alias, target in aliases:
            store.add_alias(alias, target)
        aliases.clear()
    if edges:
        store.buffer_citations(edges)
    citations, unknown = store.resolve_buffered_citations()
    return IngestReport(works=works, citations=citations, unknown_references=unknown)


def _element_text(element: Any) -> str:
    """All text of an element, including text nested in inline markup."""
    return " ".join("".join(element.itertext()).split())


def _pubmed_year(body: Any) -> int | None:
    year_text = body.findtext("Journal/JournalIssue/PubDate/Year")
    if year_text and year_text.strip().isdigit():
        return int(year_text.strip())
    medline_date = body.findtext("Journal/JournalIssue/PubDate/MedlineDate")
    if medline_date:
        match = re.search(r"(\d{4})", medline_date)
        if match is not None:
            return int(match.group(1))
    return None


def _pubmed_record(article: Any, store: LakeStore) -> dict[str, Any] | None:
    citation = article.find("MedlineCitation")
    if citation is None:
        return None
    pmid = citation.findtext("PMID") or ""
    identifiers: dict[str, str] = {}
    pmid_value = _identifier("pmid", pmid)
    if pmid_value is not None:
        identifiers["pmid"] = pmid_value
    body = citation.find("Article")
    doi = ""
    pmcid = ""
    if body is not None:
        for item in body.findall("ELocationID"):
            if item.get("EIdType") == "doi" and item.text:
                doi = _identifier("doi", item.text) or ""
    pubmed_data = article.find("PubmedData")
    if pubmed_data is not None:
        for item in pubmed_data.findall("ArticleIdList/ArticleId"):
            kind = item.get("IdType")
            if kind == "doi" and item.text and not doi:
                doi = _identifier("doi", item.text) or ""
            elif kind == "pmc" and item.text:
                pmcid = _identifier("pmcid", item.text) or ""
    if doi:
        identifiers["doi"] = doi
    if pmcid:
        identifiers["pmcid"] = pmcid
    work_id = store.find_work_id(**identifiers)
    if work_id is None:
        work_id = f"pmid:{pmid_value}" if pmid_value else (f"doi:{doi}" if doi else None)
    if work_id is None:
        return None
    title = ""
    abstract = ""
    year: int | None = None
    if body is not None:
        title_element = body.find("ArticleTitle")
        if title_element is not None:
            title = _element_text(title_element)
        abstract = " ".join(
            _element_text(node) for node in body.findall("Abstract/AbstractText")
        ).strip()
        year = _pubmed_year(body)
    return {
        "work_id": work_id,
        "doi": doi,
        "pmid": identifiers.get("pmid", ""),
        "pmcid": pmcid,
        "title": title,
        "abstract": abstract,
        "year": year,
        "is_retracted": False,
    }


def ingest_pubmed_xml(path: Path, store: LakeStore, *, batch: int = BATCH) -> IngestReport:
    """Load a PubMed baseline/daily XML file incrementally."""
    works = 0
    buffer: list[dict[str, Any]] = []
    with open(path, "rb") as handle:
        root: Any = None
        for event, element in ElementTree.iterparse(handle, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = element
                continue
            if element.tag != "PubmedArticle":
                continue
            record = _pubmed_record(element, store)
            if record is not None:
                buffer.append(record)
            element.clear()
            if root is not None:
                # Without clearing the root, iterparse retains every emptied
                # article and a baseline dump grows with the file.
                root.clear()
            if len(buffer) >= batch:
                works += store.upsert_works(buffer)
                buffer.clear()
    if buffer:
        works += store.upsert_works(buffer)
    return IngestReport(works=works)


def ingest_pmc_inventory(path: Path, store: LakeStore, *, batch: int = BATCH) -> IngestReport:
    """Mark works open-access from the PMC OA inventory CSV, in batches."""
    works = 0
    skipped = 0
    updates: list[dict[str, Any]] = []
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            pmcid = _identifier("pmcid", row.get("Accession ID"))
            pmid = _identifier("pmid", row.get("PMID"))
            work_id = store.find_work_id(pmcid=pmcid, pmid=pmid)
            if work_id is None:
                skipped += 1
                continue
            updates.append(
                {
                    "work_id": work_id,
                    "pmcid": pmcid or "",
                    "pmid": pmid or "",
                    "is_oa": True,
                    "license": str(row.get("License") or ""),
                    "oa_body_uri": str(row.get("OA File Location") or ""),
                }
            )
            if len(updates) >= batch:
                works += store.upsert_works(updates)
                updates.clear()
    if updates:
        works += store.upsert_works(updates)
    return IngestReport(works=works, skipped=skipped)


def ingest_arxiv(path: Path, store: LakeStore) -> IngestReport:
    """Load an arXiv metadata JSONL dump, merging rows that carry a known DOI."""
    works = 0
    buffer: list[dict[str, Any]] = []
    pending: dict[tuple[str, str], str] = {}
    for row in _iter_jsonl(path):
        arxiv_id = _identifier("arxiv", row.get("id"))
        doi = _identifier("doi", row.get("doi"))
        if arxiv_id is None and doi is None:
            continue
        identifiers: dict[str, str] = {}
        if arxiv_id is not None:
            identifiers["arxiv"] = arxiv_id
        if doi is not None:
            identifiers["doi"] = doi
        known = _resolve_known(pending, identifiers, store, None)
        work_id = known or (f"arxiv:{arxiv_id}" if arxiv_id else f"doi:{doi}")
        _register_pending(pending, identifiers, work_id)
        published = str(row.get("published") or "")
        year = int(published[:4]) if published[:4].isdigit() else None
        buffer.append(
            {
                "work_id": work_id,
                "arxiv_id": arxiv_id or "",
                "doi": doi or "",
                "title": str(row.get("title") or ""),
                "abstract": str(row.get("abstract") or ""),
                "year": year,
                "published_day": published[:10],
                "license": str(row.get("license") or ""),
                "is_oa": True,
            }
        )
        if len(buffer) >= BATCH:
            works += store.upsert_works(buffer)
            buffer.clear()
    if buffer:
        works += store.upsert_works(buffer)
    return IngestReport(works=works)


def ingest_vectors(path: Path, store: LakeStore, *, batch: int = BATCH) -> IngestReport:
    """Load pre-computed embeddings; the store quantizes them to sign bits."""
    vectors = 0
    buffer: list[tuple[str, Sequence[float]]] = []
    for row in _iter_jsonl(path):
        work_id = row.get("work_id")
        embedding = row.get("vector")
        if (
            not isinstance(work_id, str)
            or not isinstance(embedding, Sequence)
            or isinstance(embedding, (str, bytes))
        ):
            raise ValidationError(f"{path}: a vector line needs work_id and a numeric vector")
        buffer.append((work_id, [float(value) for value in embedding]))
        if len(buffer) >= batch:
            vectors += store.upsert_vectors(buffer)
            buffer.clear()
    if buffer:
        vectors += store.upsert_vectors(buffer)
    return IngestReport(vectors=vectors)
