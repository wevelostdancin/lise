"""bioRxiv / medRxiv adapter: DOI-addressed details with version selection.

The details endpoint returns every version of a preprint; only the newest one is
the current record. Its JATS URL is behind Cloudflare, so L0 does not pretend it
can fetch that body.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from urllib.parse import quote

from lise.ingest.errors import HttpNotFound
from lise.ingest.http import HttpResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.ingest.xml import strip_markup

__all__ = ["BioRxivSource", "MedRxivSource"]


def _version_key(item: Mapping[str, object]) -> tuple[int, int]:
    version = item.get("version")
    text = str(version) if version is not None else ""
    return (1, int(text)) if text.isdigit() else (0, 0)


class BioRxivSource(SourceAdapter):
    """Resolve bioRxiv DOIs, one request per DOI."""

    name = "biorxiv"
    batch_size = 1
    supported_schemes = frozenset({"doi"})
    server = "biorxiv"
    full_text_kind = ""

    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        records: dict[str, SourceRecord] = {}
        for sid in ids:
            if sid.scheme != "doi":
                continue
            url = f"https://api.biorxiv.org/details/{self.server}/{quote(sid.value, safe='')}"
            try:
                response = self.client.get(url)
            except HttpNotFound:
                continue
            data = response.json()
            collection = data.get("collection") if isinstance(data, dict) else None
            if not isinstance(collection, list) or not collection:
                continue
            items = [item for item in collection if isinstance(item, dict)]
            if not items:
                continue
            item = max(items, key=_version_key)
            record = self._map_item(item, response)
            if record is None:
                continue
            try:
                key = SourceId("doi", record.source_id).key
            except ValueError:
                continue
            records[key] = record
        return records

    def _map_item(self, item: Mapping[str, object], response: HttpResponse) -> SourceRecord | None:
        doi = item.get("doi")
        if not isinstance(doi, str) or not doi:
            return None
        raw_authors = item.get("authors")
        authors = (
            tuple(name.strip() for name in raw_authors.split(";") if name.strip())
            if isinstance(raw_authors, str)
            else ()
        )
        abstract_value = item.get("abstract")
        abstract = (
            strip_markup(abstract_value.split("O_FIG", 1)[0])
            if isinstance(abstract_value, str)
            else ""
        )
        date = item.get("date")
        published_at = date if isinstance(date, str) else ""
        return SourceRecord(
            source=self.name,
            source_id=doi,
            title=str(item.get("title") or ""),
            authors=authors,
            year=int(published_at[:4]) if published_at[:4].isdigit() else 0,
            abstract=abstract,
            doi=doi,
            published_at=published_at,
            license=str(item.get("license") or ""),
            source_url=response.url,
            raw_sha256=response.sha256,
            retrieved_at=response.fetched_at,
        )


class MedRxivSource(BioRxivSource):
    """Resolve medRxiv DOIs through the same endpoint shape."""

    name = "medrxiv"
    server = "medrxiv"
