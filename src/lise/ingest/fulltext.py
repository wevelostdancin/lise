"""Full-text resolution beyond the adapter that found the metadata.

A search source often knows the DOI but not the PMCID, and a PMC body is only
legal to keep when the licence allows it. This module joins the two: it resolves
DOI/PMID to PMCID through the NCBI ID Converter, decides whether the article is
open access, and only then fetches the JATS body from NCBI.

Nothing here guesses: an unknown licence is not open, and a resolver without a
contact address does not call Unpaywall.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from urllib.parse import quote, urlencode

from lise.ingest.errors import IngestError
from lise.ingest.http import HttpClient
from lise.ingest.license import LicensePolicy, classify_license
from lise.ingest.records import SourceRecord
from lise.ingest.sources.base import FullTextPayload

__all__ = ["IDCONV_URL", "UNPAYWALL_URL", "PmcFullTextResolver", "resolve_pmcids"]

IDCONV_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
UNPAYWALL_URL = "https://api.unpaywall.org/v2/"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
#: The converter documents a cap of 200 identifiers per request.
IDCONV_BATCH = 200


def _chunks(items: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def resolve_pmcids(client: HttpClient, ids: Sequence[str], *, tool: str = "lise") -> dict[str, str]:
    """Map DOI/PMID strings to PMCID through the NCBI ID Converter.

    The response echoes every identifier it recognised; a value is returned only
    for an input the converter actually resolved to a PMCID.
    """
    wanted = [item.strip() for item in ids if item and item.strip()]
    if not wanted:
        return {}
    mapping: dict[str, str] = {}
    for batch in _chunks(wanted, IDCONV_BATCH):
        params = {"ids": ",".join(batch), "format": "json", "tool": tool}
        if client.contact:
            params["email"] = client.contact
        data = client.get(IDCONV_URL, params).json()
        records = data.get("records") if isinstance(data, Mapping) else None
        if not isinstance(records, list):
            continue
        for record in records:
            if not isinstance(record, Mapping):
                continue
            pmcid = record.get("pmcid")
            if not isinstance(pmcid, str) or not pmcid:
                continue
            for key in ("doi", "pmid"):
                value = record.get(key)
                if isinstance(value, str) and value in batch:
                    mapping[value] = pmcid
    return mapping


class PmcFullTextResolver:
    """Fetch the PMC JATS body for a record the adapter did not serve one for."""

    def __init__(
        self,
        client: HttpClient,
        *,
        allow_non_commercial: bool = False,
        allow_unknown: bool = False,
    ) -> None:
        self._client = client
        self._policy = LicensePolicy(
            allow_non_commercial=allow_non_commercial,
            allow_unknown=allow_unknown,
        )

    def resolve(self, record: SourceRecord) -> FullTextPayload | None:
        """Return the JATS body, or None when no lawful open copy is known.

        A resolver is a fallback, not the run: a refused host, a timeout or a
        malformed answer means "no full text", never a failed ingest.
        """
        try:
            return self._resolve(record)
        except (IngestError, ValueError):
            return None

    def _resolve(self, record: SourceRecord) -> FullTextPayload | None:
        pmcid = record.pmcid or self._resolve_pmcid(record)
        if not pmcid:
            return None
        if not self._may_fetch(record):
            return None
        response = self._client.get(EFETCH_URL, {"db": "pmc", "id": pmcid, "rettype": "xml"})
        return FullTextPayload(
            kind="jats",
            raw=response.body,
            url=response.url,
            sha256=response.sha256,
        )

    def _resolve_pmcid(self, record: SourceRecord) -> str:
        candidates = [value for value in (record.doi, record.pmid) if value]
        if not candidates:
            return ""
        return resolve_pmcids(self._client, candidates).get(candidates[0], "")

    def _may_fetch(self, record: SourceRecord) -> bool:
        """An unknown licence is not permission; only a positive answer is."""
        if record.full_text_kind == "jats":
            return True
        if record.is_open_access is True:
            return True
        allowed_use, rejection = self._policy.decide(record.license)
        if allowed_use == "open":
            return True
        if allowed_use == "non_commercial":
            return rejection is None
        if rejection is None:
            # The caller opted in to unknown licences; the policy is the rule.
            return True
        return self._unpaywall_is_open(record)

    def _unpaywall_is_open(self, record: SourceRecord) -> bool:
        if not record.doi or not self._client.contact:
            return False
        url = f"{UNPAYWALL_URL}{quote(record.doi, safe='')}?{urlencode({'email': self._client.contact})}"
        try:
            data = self._client.get(url).json()
        except ValueError:
            return False
        if not isinstance(data, Mapping) or data.get("is_oa") is not True:
            return False
        best = data.get("best_oa_location")
        license_text = ""
        if isinstance(best, Mapping) and isinstance(best.get("license"), str):
            license_text = best["license"]
        return classify_license(license_text) == "open"
