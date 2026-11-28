"""Europe PMC adapter: one OR query per chunk, with JATS full text.

Europe PMC is the only L0 source that offers a directly fetchable JATS body in
its search result, and only when the article is in EPMC and has a PMCID. The URL
is carried on the record so the base class can fetch and cache it later.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from lise.ingest.http import HttpResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.ingest.xml import strip_markup

__all__ = ["EuropePmcSource"]

_FULL_TEXT_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
#: NCBI serves the same PMC JATS body and answers in under a second, while the
#: Europe PMC endpoint regularly needs twenty; the fast copy goes first.
_NCBI_PMC_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


def _clause(sid: SourceId) -> str:
    if sid.scheme == "pmid":
        return f"(EXT_ID:{sid.value} AND SRC:MED)"
    if sid.scheme == "pmcid":
        return f"PMCID:{sid.value}"
    return f'DOI:"{sid.value}"'


def _year(hit: Mapping[str, object]) -> int:
    raw = hit.get("pubYear")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw[:4].isdigit():
        return int(raw[:4])
    date = hit.get("firstPublicationDate")
    if isinstance(date, str) and date[:4].isdigit():
        return int(date[:4])
    return 0


class EuropePmcSource(SourceAdapter):
    """Resolve DOI, PMID and PMCID through the Europe PMC search API."""

    name = "europepmc"
    batch_size = 25
    supported_schemes = frozenset({"doi", "pmid", "pmcid"})

    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        supported = [sid for sid in ids if sid.scheme in ("doi", "pmid", "pmcid")]
        if not supported:
            return {}
        response = self.client.get(
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            {
                "query": " OR ".join(_clause(sid) for sid in supported),
                "format": "json",
                "resultType": "core",
                "pageSize": self.batch_size,
            },
        )
        data = response.json()
        result_list = data.get("resultList") if isinstance(data, dict) else None
        results = result_list.get("result", []) if isinstance(result_list, dict) else []
        if not isinstance(results, list):
            return {}
        requested = {sid.key for sid in ids}
        records: dict[str, SourceRecord] = {}
        for hit in results:
            if not isinstance(hit, dict):
                continue
            record = self._map_hit(hit, response)
            if record is None:
                continue
            candidates: list[tuple[str, object]] = [
                ("pmid", hit.get("pmid")),
                ("pmcid", hit.get("pmcid")),
                ("doi", hit.get("doi")),
            ]
            for scheme, value in candidates:
                if not isinstance(value, str) or not value:
                    continue
                try:
                    key = SourceId(scheme, value).key
                except ValueError:
                    continue
                if key in requested:
                    records[key] = record
        return records

    def _full_text_url(self, record: SourceRecord) -> str | None:
        return record.full_text_url or None

    def _full_text_urls(self, record: SourceRecord) -> tuple[str, ...]:
        """NCBI efetch first, Europe PMC as the fallback provider.

        The licence gate stays where the adapter already put it: a record with
        no full-text URL is not open access, and its PMCID alone is not a
        permission to fetch the body.
        """
        url = self._full_text_url(record)
        if not url:
            return ()
        urls: list[str] = []
        pmcid = (record.pmcid or "").strip()
        if pmcid:
            urls.append(f"{_NCBI_PMC_EFETCH}?db=pmc&id={pmcid}&rettype=xml")
        if url not in urls:
            urls.append(url)
        return tuple(urls)

    @staticmethod
    def _map_hit(hit: Mapping[str, object], response: HttpResponse) -> SourceRecord | None:
        pmid_value = hit.get("pmid")
        pmcid_value = hit.get("pmcid")
        doi_value = hit.get("doi")
        pmid = pmid_value if isinstance(pmid_value, str) else None
        pmcid = pmcid_value if isinstance(pmcid_value, str) else None
        doi = doi_value if isinstance(doi_value, str) else None
        identifier = hit.get("id")
        source_id = str(identifier) if identifier is not None else (pmid or doi or "")

        authors: list[str] = []
        author_list = hit.get("authorList")
        if isinstance(author_list, dict):
            raw_authors = author_list.get("author")
            if isinstance(raw_authors, list):
                for author in raw_authors:
                    if isinstance(author, dict) and isinstance(author.get("fullName"), str):
                        authors.append(author["fullName"])
        author_string = hit.get("authorString")
        if not authors and isinstance(author_string, str):
            authors = [name.strip() for name in author_string.split(",") if name.strip()]

        retracted = False
        retraction_notices: list[str] = []
        correction_notices: list[str] = []
        concern_notices: list[str] = []
        corrections = hit.get("commentCorrectionList")
        if isinstance(corrections, dict):
            entries = corrections.get("commentCorrection")
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    kind = entry.get("type")
                    notice = entry.get("id")
                    if not isinstance(notice, str) or not notice:
                        continue
                    if kind == "Retraction in":
                        retraction_notices.append(notice)
                        retracted = True
                    elif kind in ("Erratum in", "Correction"):
                        correction_notices.append(notice)
                    elif kind == "Expression of concern in":
                        concern_notices.append(notice)

        is_open_access = hit.get("isOpenAccess") == "Y"
        full_text_url = ""
        if hit.get("inEPMC") == "Y" and is_open_access and pmcid:
            full_text_url = f"{_FULL_TEXT_BASE}{pmcid}/fullTextXML"

        abstract = hit.get("abstractText")
        published = hit.get("firstPublicationDate")
        return SourceRecord(
            source="europepmc",
            source_id=source_id,
            title=str(hit.get("title") or ""),
            authors=tuple(authors),
            year=_year(hit),
            abstract=strip_markup(abstract) if isinstance(abstract, str) else "",
            doi=doi,
            pmid=pmid,
            pmcid=pmcid,
            published_at=published if isinstance(published, str) else "",
            license=str(hit.get("license") or ""),
            is_open_access=is_open_access,
            is_retracted=retracted,
            retraction_notices=tuple(retraction_notices),
            correction_notices=tuple(correction_notices),
            concern_notices=tuple(concern_notices),
            full_text_url=full_text_url,
            full_text_kind="jats" if full_text_url else "",
            source_url=response.url,
            raw_sha256=response.sha256,
            retrieved_at=response.fetched_at,
        )
