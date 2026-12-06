"""ChEMBL: direct on- and off-target bioactivity in one assay panel."""

from __future__ import annotations

from typing import Any

from lise_bio.adapters.base import AdapterBase
from lise_bio.models import DbFact, RawRecord

__all__ = ["ChEMBLAdapter", "RawRecord"]

_KEEP = 12


def _measurements(activities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    measured = [
        {
            "activity_id": a["activity_id"],
            "type": a["standard_type"],
            "value_nM": float(a["standard_value"]),
            "relation": a.get("standard_relation", ""),
            "assay_type": a.get("assay_type", ""),
        }
        for a in activities
        if a.get("standard_value") and a.get("standard_units") == "nM"
    ]
    measured.sort(key=lambda m: (m["relation"] != "=", m["value_nM"], m["activity_id"]))
    return measured[:_KEEP]


class ChEMBLAdapter(AdapterBase):
    source_db = "chembl"
    facet_kind = "bioactivity_panel"
    curie_prefixes = ("ChEMBL",)

    def facts_from(self, record: RawRecord) -> tuple[DbFact, ...]:
        payload = record.payload
        activities = list(payload["activities"])
        targets: dict[str, Any] = {}
        for target_id, target in sorted(payload["targets"].items()):
            rows = [a for a in activities if a["target_chembl_id"] == target_id]
            measured = _measurements(rows)
            if not measured:
                continue
            targets[target_id] = {
                "pref_name": target["pref_name"],
                "organism": target["organism"],
                "uniprot_accession": target["uniprot_accession"],
                "n_measurements": len(rows),
                "best": measured[0],
                "measurements": measured,
            }
        structured: dict[str, Any] = {
            "molecule_chembl_id": payload["molecule_chembl_id"],
            "pref_name": payload["pref_name"],
            "targets": targets,
        }
        summary = (
            f"{payload['pref_name']}: nM activities on {', '.join(sorted(targets)) or 'no targets'}"
        )
        subject = f"ChEMBL:{payload['molecule_chembl_id']}"
        return (self._fact(record, subject, summary, structured),)
