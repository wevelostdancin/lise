"""Crossref adapter: DOI-addressed records with directional update notices.

The direction of an update matters: "updated-by" describes notices attached to
this article, while "update-to" describes this article as the notice itself.
Only retraction/withdrawal/removal types mark this record as retracted; a
correction does not.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from urllib.parse import quote

from lise.ingest.errors import HttpNotFound
from lise.ingest.http import HttpResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.ingest.xml import strip_markup

__all__ = ["CrossrefSource"]

_RETRACTING_TYPES = frozenset({"retraction", "withdrawal", "removal"})
_DATE_FIELDS = ("issued", "published", "published-print")


def _date_parts(message: Mapping[str, object]) -> tuple[int, int, int]:
    for field in _DATE_FIELDS:
        value = message.get(field)
        if not isinstance(value, dict):
            continue
        parts = value.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list):
            sequence = parts[0]
            if sequence and isinstance(sequence[0], int):
                year = sequence[0]
                month = sequence[1] if len(sequence) > 1 and isinstance(sequence[1], int) else 1
                day = sequence[2] if len(sequence) > 2 and isinstance(sequence[2], int) else 1
                return year, month, day
    return 0, 1, 1


def _iso_date(parts: tuple[int, int, int]) -> str:
    year, month, day = parts
    if not year:
        return ""
    return f"{year:04d}-{month:02d}-{day:02d}"


class CrossrefSource(SourceAdapter):
    """Resolve DOI records one request at a time."""

    name = "crossref"
    batch_size = 1
    supported_schemes = frozenset({"doi"})

    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        records: dict[str, SourceRecord] = {}
        for sid in ids:
            if sid.scheme != "doi":
                continue
            url = f"https://api.crossref.org/works/{quote(sid.value, safe='')}"
            params = {"mailto": self.client.contact} if self.client.contact else None
            try:
                response = self.client.get(url, params)
            except HttpNotFound:
                # One missing DOI must not discard the records already fetched.
                continue
            data = response.json()
            message = data.get("message") if isinstance(data, dict) else None
            if not isinstance(message, dict):
                continue
            record = self._map_message(message, response)
            if record is None:
                continue
            try:
                key = SourceId("doi", record.source_id).key
            except ValueError:
                continue
            records[key] = record
        return records

    @staticmethod
    def _map_message(message: Mapping[str, object], response: HttpResponse) -> SourceRecord | None:
        raw_doi = message.get("DOI")
        if not isinstance(raw_doi, str) or not raw_doi:
            return None
        titles = message.get("title")
        title = (
            titles[0] if isinstance(titles, list) and titles and isinstance(titles[0], str) else ""
        )

        authors: list[str] = []
        raw_authors = message.get("author")
        if isinstance(raw_authors, list):
            for author in raw_authors:
                if not isinstance(author, dict):
                    continue
                name = author.get("name")
                if isinstance(name, str) and name:
                    authors.append(name)
                    continue
                family = author.get("family") if isinstance(author.get("family"), str) else ""
                given = author.get("given") if isinstance(author.get("given"), str) else ""
                joined = f"{family} {given}".strip()
                if joined:
                    authors.append(joined)

        retracted = False
        retraction_notices: list[str] = []
        correction_notices: list[str] = []
        concern_notices: list[str] = []
        updated_by = message.get("updated-by")
        if isinstance(updated_by, list):
            for update in updated_by:
                if not isinstance(update, dict):
                    continue
                notice = update.get("DOI")
                kind = update.get("type")
                if not isinstance(notice, str) or not notice:
                    continue
                kind_text = kind.lower() if isinstance(kind, str) else ""
                if kind_text in _RETRACTING_TYPES:
                    retracted = True
                    retraction_notices.append(notice)
                elif kind_text in ("correction", "erratum"):
                    correction_notices.append(notice)
                elif kind_text in ("expression-of-concern", "expression_of_concern", "concern"):
                    concern_notices.append(notice)

        licenses = message.get("license")
        license_text = ""
        if isinstance(licenses, list):
            for entry in licenses:
                if isinstance(entry, dict) and isinstance(entry.get("URL"), str):
                    license_text = entry["URL"]
                    break

        references = message.get("reference")
        referenced = (
            tuple(
                item["DOI"]
                for item in references
                if isinstance(item, dict) and isinstance(item.get("DOI"), str)
            )
            if isinstance(references, list)
            else ()
        )
        abstract = message.get("abstract")
        parts = _date_parts(message)
        return SourceRecord(
            source="crossref",
            source_id=raw_doi,
            title=title,
            authors=tuple(authors),
            year=parts[0],
            abstract=strip_markup(abstract) if isinstance(abstract, str) else "",
            doi=raw_doi,
            published_at=_iso_date(parts),
            license=license_text,
            is_retracted=retracted,
            retraction_notices=tuple(retraction_notices),
            correction_notices=tuple(correction_notices),
            concern_notices=tuple(concern_notices),
            referenced_works=referenced,
            source_url=response.url,
            raw_sha256=response.sha256,
            retrieved_at=response.fetched_at,
        )
