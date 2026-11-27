"""PubMed adapter: efetch XML with per-article retraction direction.

PubMed ships one XML document for a whole PMID batch, but the notices inside
it describe individual articles. A "RetractionIn" comment targets this article;
"RetractionOf" means this article *is* the notice and must not be flagged.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping, Sequence

from lise.ingest.http import HttpResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.ingest.xml import local_name, parse_xml, text_of

__all__ = ["PubMedSource"]

_MONTHS = {
    "jan": "01",
    "feb": "02",
    "mar": "03",
    "apr": "04",
    "may": "05",
    "jun": "06",
    "jul": "07",
    "aug": "08",
    "sep": "09",
    "oct": "10",
    "nov": "11",
    "dec": "12",
}


def _children(element: ET.Element | None, name: str) -> Iterator[ET.Element]:
    if element is None:
        return
    for child in element:
        if local_name(child.tag) == name:
            yield child


def _first(element: ET.Element | None, *names: str) -> ET.Element | None:
    current = element
    for name in names:
        current = next(_children(current, name), None)
    return current


def _all(element: ET.Element | None, *names: str) -> list[ET.Element]:
    parent = _first(element, *names[:-1]) if len(names) > 1 else element
    return list(_children(parent, names[-1]))


def _month_number(value: str) -> str:
    if value.isdigit() and 1 <= int(value) <= 12:
        return f"{int(value):02d}"
    return _MONTHS.get(value[:3].lower(), "")


def _publication_date(pubdate: ET.Element | None, year: int) -> str:
    if pubdate is None:
        return str(year) if year else ""
    month = text_of(_first(pubdate, "Month"))
    number = _month_number(month)
    day = text_of(_first(pubdate, "Day"))
    if not number:
        return str(year) if year else ""
    if day.isdigit():
        return f"{year:04d}-{number}-{int(day):02d}"
    return f"{year:04d}-{number}"


def _year(pubdate: ET.Element | None) -> int:
    if pubdate is None:
        return 0
    year = text_of(_first(pubdate, "Year"))
    if year[:4].isdigit():
        return int(year[:4])
    medline = text_of(_first(pubdate, "MedlineDate"))
    return int(medline[:4]) if medline[:4].isdigit() else 0


class PubMedSource(SourceAdapter):
    """Resolve PMIDs through a single efetch request per chunk."""

    name = "pubmed"
    batch_size = 200
    supported_schemes = frozenset({"pmid"})

    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        pmids = [sid.value for sid in ids if sid.scheme == "pmid"]
        if not pmids:
            return {}
        params: dict[str, str] = {
            "db": "pubmed",
            "id": ",".join(pmids),
            "retmode": "xml",
            "rettype": "abstract",
            "tool": "lise",
        }
        if self.client.contact:
            params["email"] = self.client.contact
        response = self.client.get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi", params
        )
        root = parse_xml(response.body)
        records: dict[str, SourceRecord] = {}
        for article in root.iter():
            if local_name(article.tag) != "PubmedArticle":
                continue
            record = self._map_article(article, response)
            if record is None:
                continue
            try:
                key = SourceId("pmid", record.source_id).key
            except ValueError:
                continue
            records[key] = record
        return records

    @staticmethod
    def _map_article(article: ET.Element, response: HttpResponse) -> SourceRecord | None:
        citation = _first(article, "MedlineCitation")
        pmid = text_of(_first(citation, "PMID"))
        if not pmid:
            return None
        pubmed_data = _first(article, "PubmedData")

        title = text_of(_first(citation, "Article", "ArticleTitle"))
        authors: list[str] = []
        for author in _all(citation, "Article", "AuthorList", "Author"):
            last = text_of(_first(author, "LastName"))
            initials = text_of(_first(author, "Initials"))
            collective = text_of(_first(author, "CollectiveName"))
            name = f"{last} {initials}".strip() if last else collective
            if name:
                authors.append(name)

        abstract_parts: list[str] = []
        for node in _all(citation, "Article", "Abstract", "AbstractText"):
            body = text_of(node)
            label = node.get("Label", "")
            abstract_parts.append(f"{label}: {body}" if label else body)
        abstract = "\n\n".join(abstract_parts)

        pubdate = _first(citation, "Article", "Journal", "JournalIssue", "PubDate")
        year = _year(pubdate)
        published_at = _publication_date(pubdate, year)

        doi = ""
        pmcid = ""
        for identifier in _all(pubmed_data, "ArticleIdList", "ArticleId"):
            kind = identifier.get("IdType")
            value = text_of(identifier)
            if kind == "doi":
                doi = value
            elif kind == "pmc":
                pmcid = value

        retracted = False
        retraction_notices: list[str] = []
        correction_notices: list[str] = []
        concern_notices: list[str] = []
        for comment in _all(citation, "CommentsCorrectionsList", "CommentsCorrections"):
            kind = comment.get("RefType", "")
            notice = text_of(_first(comment, "PMID"))
            if not notice:
                continue
            if kind == "RetractionIn":
                # "RetractionOf" means this record is the notice: its target is
                # not a notice of this paper, so it must not enter the tuple.
                retraction_notices.append(notice)
                retracted = True
            elif kind == "ErratumIn":
                correction_notices.append(notice)
            elif kind == "ExpressionOfConcernIn":
                concern_notices.append(notice)

        for publication_type in _all(citation, "Article", "PublicationTypeList", "PublicationType"):
            if text_of(publication_type) == "Retracted Publication":
                retracted = True

        return SourceRecord(
            source="pubmed",
            source_id=pmid,
            title=title,
            authors=tuple(authors),
            year=year,
            abstract=abstract,
            doi=doi or None,
            pmid=pmid,
            pmcid=pmcid or None,
            published_at=published_at,
            is_retracted=retracted,
            retraction_notices=tuple(retraction_notices),
            correction_notices=tuple(correction_notices),
            concern_notices=tuple(concern_notices),
            source_url=response.url,
            raw_sha256=response.sha256,
            retrieved_at=response.fetched_at,
        )
