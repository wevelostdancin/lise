"""arXiv adapter: Atom entries addressed by bare arXiv ids.

The arXiv API returns a versioned URL as the entry id, while the corpus key is
the unversioned identifier. The models normalizer performs that strip once, so
the record and its lookup key cannot disagree.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping, Sequence

from lise.ingest.http import HttpResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.ingest.xml import local_name, parse_xml, text_of
from lise.models import normalize_identifier

__all__ = ["ArxivSource"]


def _children(element: ET.Element | None, name: str) -> Iterator[ET.Element]:
    if element is None:
        return
    for child in element:
        if local_name(child.tag) == name:
            yield child


def _first(element: ET.Element | None, name: str) -> ET.Element | None:
    return next(_children(element, name), None)


class ArxivSource(SourceAdapter):
    """Resolve arXiv ids through the Atom query endpoint."""

    name = "arxiv"
    batch_size = 50
    supported_schemes = frozenset({"arxiv"})

    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        arxiv_ids = [sid.value for sid in ids if sid.scheme == "arxiv"]
        if not arxiv_ids:
            return {}
        response = self.client.get(
            "https://export.arxiv.org/api/query",
            {"id_list": ",".join(arxiv_ids), "max_results": self.batch_size},
        )
        root = parse_xml(response.body)
        records: dict[str, SourceRecord] = {}
        for entry in root.iter():
            if local_name(entry.tag) != "entry":
                continue
            raw_id = text_of(_first(entry, "id"))
            if not raw_id or "/api/errors" in raw_id:
                continue
            record = self._map_entry(entry, raw_id, response)
            if record is None:
                continue
            try:
                key = SourceId("arxiv", raw_id).key
            except ValueError:
                continue
            records[key] = record
        return records

    @staticmethod
    def _map_entry(entry: ET.Element, raw_id: str, response: HttpResponse) -> SourceRecord | None:
        arxiv_id = normalize_identifier("arxiv", raw_id)
        if not arxiv_id:
            return None
        authors = tuple(
            name
            for author in _children(entry, "author")
            if (name := text_of(_first(author, "name")))
        )
        published = text_of(_first(entry, "published"))[:10]
        doi = text_of(_first(entry, "doi")) or None
        return SourceRecord(
            source="arxiv",
            source_id=arxiv_id,
            title=text_of(_first(entry, "title")),
            authors=authors,
            year=int(published[:4]) if published[:4].isdigit() else 0,
            abstract=text_of(_first(entry, "summary")),
            doi=doi,
            arxiv_id=arxiv_id,
            published_at=published,
            source_url=response.url,
            raw_sha256=response.sha256,
            retrieved_at=response.fetched_at,
        )
