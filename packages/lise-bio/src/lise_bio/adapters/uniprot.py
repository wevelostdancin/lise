"""UniProt: domains, active/binding sites, PTMs and subcellular location."""

from __future__ import annotations

from typing import Any

from lise_bio.adapters.base import AdapterBase
from lise_bio.models import DbFact, RawRecord

__all__ = ["RawRecord", "UniProtAdapter"]


def _positions(features: list[dict[str, Any]], kind: str) -> tuple[int, ...]:
    return tuple(
        int(f["start"])
        for f in features
        if f.get("type") == kind and isinstance(f.get("start"), int)
    )


class UniProtAdapter(AdapterBase):
    source_db = "uniprot"
    facet_kind = "protein_domains"
    curie_prefixes = ("UniProt",)

    def facts_from(self, record: RawRecord) -> tuple[DbFact, ...]:
        payload = record.payload
        features: list[dict[str, Any]] = list(payload.get("features", []))
        domains = [
            {
                "type": f.get("type", ""),
                "description": f.get("description", ""),
                "start": f.get("start"),
                "end": f.get("end"),
            }
            for f in features
            if f.get("type") in ("Domain", "Region")
        ]
        ptms = [
            {"position": f.get("start"), "description": f.get("description", "")}
            for f in features
            if f.get("type") == "Modified residue"
        ]
        binding = list(_positions(features, "Binding site"))
        active = list(_positions(features, "Active site"))
        localizations = tuple(payload.get("subcellular_locations", []))
        structured: dict[str, Any] = {
            "domains": domains,
            "active_site_positions": active,
            "binding_site_positions": binding,
            "ptm_sites": ptms,
            "ptm_count": len(ptms),
            "localizations": localizations,
            "taxon_id": int(payload["organism"]["taxonId"]),
            "sequence_length": payload["sequence"]["length"],
            "last_annotation_update": payload.get("last_annotation_update", ""),
        }
        summary = (
            f"{payload['primaryAccession']}: {len(domains)} annotated domains/regions, "
            f"{len(binding)} binding sites, {len(active)} active sites, {len(ptms)} PTMs; "
            f"localized to {' and '.join(localizations) or 'an unstated compartment'}"
        )
        subject = f"UniProt:{payload['primaryAccession']}"
        return (self._fact(record, subject, summary, structured),)
