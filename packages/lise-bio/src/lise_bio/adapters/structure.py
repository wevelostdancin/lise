"""PDB and AlphaFold: experimental resolution and local pLDDT confidence."""

from __future__ import annotations

from typing import Any

from lise_bio.adapters.base import AdapterBase
from lise_bio.models import DbFact, RawRecord

__all__ = ["RawRecord", "StructureAdapter"]


class StructureAdapter(AdapterBase):
    source_db = "pdb_alphafold"
    facet_kind = "structure_confidence"
    curie_prefixes = ("AlphaFold", "PDB")

    def facts(self, curie: str) -> tuple[DbFact, ...]:
        record = self.record(curie)
        payload = record.payload
        if curie.startswith("AlphaFold:"):
            window = list(payload["target_site_window"])
            plddt = {
                key: value
                for key, value in payload["plddt"].items()
                if window[0] <= int(key) <= window[1]
            }
            if not plddt:
                raise ValueError("no pLDDT values inside the target site window")
            structured: dict[str, Any] = {
                "entry_id": payload["entryId"],
                "model_version": payload["latestVersion"],
                "model_created": payload["modelCreatedDate"],
                "global_plddt": payload["globalMetricValue"],
                "site_window": window,
                "plddt": plddt,
                "min_site_plddt": min(plddt.values()),
                "model_pdb_url": payload["pdbUrl"],
            }
            summary = (
                f"AlphaFold model {payload['entryId']} v{payload['latestVersion']}: "
                f"minimum pLDDT {min(plddt.values())} in residues {window[0]}-{window[1]}"
            )
        else:
            structured = {
                "entry_id": payload["entry_id"],
                "resolution_A": payload["resolution_A"],
                "experimental_method": list(payload["experimental_method"]),
                "initial_release_date": payload["initial_release_date"],
                "title": payload["title"],
            }
            summary = (
                f"Experimental structure {payload['entry_id']} at "
                f"{payload['resolution_A']} A resolution"
            )
        return (self._fact(record, curie, summary, structured),)
