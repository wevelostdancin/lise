"""Ensembl orthology: deterministic pairwise alignment and site mapping."""

from __future__ import annotations

from typing import Any

from lise_bio.adapters.base import AdapterBase
from lise_bio.models import DbFact, RawRecord

__all__ = ["OrthologAdapter", "RawRecord", "global_alignment"]

#: Needleman-Wunsch scoring. The tie order (diagonal, source gap, target gap) is
#: fixed, so the same two sequences always produce the same residue mapping.
_MATCH = 2
_MISMATCH = -1
_GAP = -2


def global_alignment(source: str, target: str) -> list[tuple[int | None, int | None]]:
    """Return aligned (source_index, target_index) pairs, None for gaps."""
    n, m = len(source), len(target)
    score = [[0] * (m + 1) for _ in range(n + 1)]
    step = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        score[i][0] = i * _GAP
        step[i][0] = 1
    for j in range(1, m + 1):
        score[0][j] = j * _GAP
        step[0][j] = 2
    for i in range(1, n + 1):
        row, above = score[i], score[i - 1]
        steps = step[i]
        for j in range(1, m + 1):
            diagonal = above[j - 1] + (_MATCH if source[i - 1] == target[j - 1] else _MISMATCH)
            up = above[j] + _GAP
            left = row[j - 1] + _GAP
            best = max(diagonal, up, left)
            row[j] = best
            steps[j] = 0 if best == diagonal else (1 if best == up else 2)
    pairs: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            direction = step[i][j]
            if direction == 0:
                pairs.append((i - 1, j - 1))
                i -= 1
                j -= 1
            elif direction == 1:
                pairs.append((i - 1, None))
                i -= 1
            else:
                pairs.append((None, j - 1))
                j -= 1
        elif i > 0:
            pairs.append((i - 1, None))
            i -= 1
        else:
            pairs.append((None, j - 1))
            j -= 1
    pairs.reverse()
    return pairs


class OrthologAdapter(AdapterBase):
    source_db = "ensembl_orthologs"
    facet_kind = "ortholog_conservation"
    curie_prefixes = ("Ensembl",)

    def facts_from(self, record: RawRecord) -> tuple[DbFact, ...]:
        payload = record.payload
        source = payload["uniprot_sequences"]["source"]
        target = payload["uniprot_sequences"]["target"]
        pairs = global_alignment(source, target)
        position_map = {i: j for i, j in pairs if i is not None and j is not None}
        domain_start, domain_end = payload["domain_window_source"]
        domain_mismatches = tuple(
            {
                "source_pos": i + 1,
                "source_residue": source[i],
                "target_pos": position_map[i] + 1,
                "target_residue": target[position_map[i]],
            }
            for i in range(domain_start - 1, domain_end)
            if i in position_map and source[i] != target[position_map[i]]
        )
        sites = tuple(payload["annotated_binding_sites_source"])
        site_mismatches = tuple(
            {
                "source_pos": pos,
                "source_residue": source[pos - 1],
                "target_pos": position_map[pos - 1] + 1,
                "target_residue": target[position_map[pos - 1]],
            }
            for pos in sites
            if pos - 1 in position_map and source[pos - 1] != target[position_map[pos - 1]]
        )
        aligned_pairs = [pair for pair in pairs if pair[0] is not None and pair[1] is not None]
        structured: dict[str, Any] = {
            "source_curie": f"UniProt:{payload['uniprot_accessions']['source']}",
            "target_curie": f"UniProt:{payload['uniprot_accessions']['target']}",
            "source_gene_id": payload["source"]["gene_id"],
            "target_gene_id": payload["target"]["gene_id"],
            "source_taxon_id": payload["source"]["taxon_id"],
            "target_taxon_id": payload["target"]["taxon_id"],
            "homology_type": payload["homology_type"],
            "ensembl_perc_id_source": payload["source"]["perc_id"],
            "ensembl_perc_id_target": payload["target"]["perc_id"],
            "source_length": len(source),
            "target_length": len(target),
            "aligned_pair_count": len(aligned_pairs),
            "gapped_positions": len(pairs) - len(aligned_pairs),
            "aligned_identity": round(
                sum(
                    1
                    for i, j in pairs
                    if i is not None and j is not None and source[i] == target[j]
                )
                / max(1, len(aligned_pairs)),
                4,
            ),
            "domain_window_source": [domain_start, domain_end],
            "domain_mismatches": domain_mismatches,
            "annotated_binding_sites_source": list(sites),
            "site_mismatches": site_mismatches,
        }
        summary = (
            f"{payload['source']['species']} to {payload['target']['species']} ortholog: "
            f"{len(domain_mismatches)} divergent residues in source domain "
            f"{domain_start}-{domain_end}, {len(site_mismatches)} divergent annotated sites"
        )
        subject = f"Ensembl:{payload['source']['gene_id']}"
        return (self._fact(record, subject, summary, structured),)
