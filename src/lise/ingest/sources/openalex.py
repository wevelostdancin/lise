"""OpenAlex adapter: one OR-filter request per identifier scheme.

OpenAlex cannot OR different identifier schemes in a single filter, and an arXiv
id is only reachable through its DOI alias. Grouping a chunk by scheme keeps one
request per group while still resolving a mixed chunk; each record carries the
digest and URL of the group response that produced it, so provenance stays exact.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

from lise.ingest.http import HttpResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter

__all__ = ["OpenAlexSource"]

_OPENALEX_SCHEMES: dict[str, str] = {
    "doi": "doi",
    "pmid": "pmid",
    "pmcid": "pmcid",
    "openalex_id": "openalex",
    "arxiv": "doi",
}
_ARXIV_DOI_PREFIX = "10.48550/arxiv."


def _last_path_part(value: str) -> str:
    """The final URL path segment, which is the bare identifier for PubMed/PMC."""
    return urlsplit(value).path.rstrip("/").rsplit("/", 1)[-1]


def _abstract_from_index(index: object) -> str:
    """Rebuild an abstract by position; OpenAlex ships words out of order.

    A non-contiguous or duplicated position means the index is damaged. Joining
    the words anyway would invent a sentence the paper never wrote, so such an
    index yields no abstract instead.
    """
    if not isinstance(index, dict):
        return ""
    by_position: dict[int, str] = {}
    for word, positions in index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            return ""
        for position in positions:
            if not isinstance(position, int) or position < 0 or position in by_position:
                return ""
            by_position[position] = word
    if not by_position or set(by_position) != set(range(len(by_position))):
        return ""
    return " ".join(by_position[position] for position in range(len(by_position)))


def _year(work: Mapping[str, object]) -> int:
    raw = work.get("publication_year")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw[:4].isdigit():
        return int(raw[:4])
    date = work.get("publication_date")
    if isinstance(date, str) and date[:4].isdigit():
        return int(date[:4])
    return 0


class OpenAlexSource(SourceAdapter):
    """Resolve works through the OpenAlex works endpoint."""

    name = "openalex"
    batch_size = 50
    supported_schemes = frozenset({"doi", "pmid", "pmcid", "openalex_id", "arxiv"})

    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        groups: dict[str, list[tuple[SourceId, str]]] = {}
        for sid in ids:
            scheme = _OPENALEX_SCHEMES.get(sid.scheme)
            if scheme is None:
                continue
            value = (
                f"{_ARXIV_DOI_PREFIX}{sid.value.lower()}" if sid.scheme == "arxiv" else sid.value
            )
            groups.setdefault(scheme, []).append((sid, value))

        records: dict[str, SourceRecord] = {}
        params: dict[str, str | int] = {"per-page": self.batch_size}
        if self.client.contact:
            params["mailto"] = self.client.contact
        for scheme, members in groups.items():
            allowed = {sid.key for sid, _ in members}
            values = [value for _, value in members]
            response = self.client.get(
                "https://api.openalex.org/works",
                {**params, "filter": f"{scheme}:{'|'.join(values)}"},
            )
            data = response.json()
            works = data.get("results", []) if isinstance(data, dict) else []
            if not isinstance(works, list):
                continue
            for work in works:
                if not isinstance(work, dict):
                    continue
                record = self._map_work(work, response)
                if record is None:
                    continue
                for key in self._candidate_keys(work):
                    if key in allowed:
                        records[key] = record
        return records

    @staticmethod
    def _map_work(work: Mapping[str, object], response: HttpResponse) -> SourceRecord | None:
        raw_id = work.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            return None
        source_id = raw_id.rsplit("/", 1)[-1].upper()
        title = work.get("title") or work.get("display_name") or ""
        authors: list[str] = []
        authorships = work.get("authorships")
        if isinstance(authorships, list):
            for authorship in authorships:
                if not isinstance(authorship, dict):
                    continue
                author = authorship.get("author")
                if isinstance(author, dict) and isinstance(author.get("display_name"), str):
                    authors.append(author["display_name"])

        raw_ids_value = work.get("ids")
        raw_ids = raw_ids_value if isinstance(raw_ids_value, dict) else {}
        doi_value = work.get("doi")
        doi = doi_value if isinstance(doi_value, str) else None
        pmid_value = raw_ids.get("pmid")
        pmid = pmid_value if isinstance(pmid_value, str) else None
        pmcid_value = raw_ids.get("pmcid")
        pmcid = pmcid_value if isinstance(pmcid_value, str) else None
        arxiv_value = raw_ids.get("arxiv")
        arxiv_id = arxiv_value if isinstance(arxiv_value, str) else None

        primary = work.get("primary_location")
        best = work.get("best_oa_location")
        license_text = ""
        for location in (primary, best):
            if isinstance(location, dict) and isinstance(location.get("license"), str):
                license_text = location["license"]
                break

        notices: list[str] = []
        retracted = work.get("is_retracted") is True
        # Verified against the live OpenAlex Works schema on 2026-11-27: a
        # retracted work carries is_retracted and pull_notice_works entries.
        pulled = work.get("pull_notice_works")
        if isinstance(pulled, list):
            for notice in pulled:
                if not isinstance(notice, dict) or notice.get("link_type") != "retraction":
                    continue
                notice_id = notice.get("id")
                if isinstance(notice_id, str) and notice_id:
                    notices.append(notice_id)
                    retracted = True

        referenced: list[str] = []
        works = work.get("referenced_works")
        if isinstance(works, list):
            referenced = [item.rsplit("/", 1)[-1] for item in works if isinstance(item, str)]

        open_access = work.get("open_access")
        is_open_access = (
            open_access.get("is_oa")
            if isinstance(open_access, dict) and isinstance(open_access.get("is_oa"), bool)
            else None
        )

        published = work.get("publication_date")
        return SourceRecord(
            source="openalex",
            source_id=source_id,
            title=str(title),
            authors=tuple(authors),
            year=_year(work),
            abstract=_abstract_from_index(work.get("abstract_inverted_index")),
            doi=doi,
            pmid=pmid,
            pmcid=pmcid,
            openalex_id=raw_id,
            arxiv_id=arxiv_id,
            published_at=published if isinstance(published, str) else "",
            license=license_text,
            is_open_access=is_open_access,
            is_retracted=retracted,
            retraction_notices=tuple(notices),
            referenced_works=tuple(referenced),
            source_url=response.url,
            raw_sha256=response.sha256,
            retrieved_at=response.fetched_at,
        )

    @staticmethod
    def _candidate_keys(work: Mapping[str, object]) -> tuple[str, ...]:
        """The requested identifiers this work answers to, canonically spelled."""
        candidates: list[tuple[str, str]] = []
        raw_id = work.get("id")
        if isinstance(raw_id, str) and raw_id:
            candidates.append(("openalex_id", raw_id))
        doi = work.get("doi")
        if isinstance(doi, str) and doi:
            candidates.append(("doi", doi))
        raw_ids = work.get("ids")
        if isinstance(raw_ids, dict):
            for scheme, field in (("pmid", "pmid"), ("pmcid", "pmcid"), ("arxiv", "arxiv")):
                value = raw_ids.get(field)
                if isinstance(value, str) and value:
                    if scheme in ("pmid", "pmcid"):
                        value = _last_path_part(value)
                    candidates.append((scheme, value))
        keys: list[str] = []
        for scheme, value in candidates:
            try:
                keys.append(SourceId(scheme, value).key)
            except ValueError:
                continue
        return tuple(keys)
