"""Deterministic pre-wet-lab risk rules.

No model is consulted here. Every flag is derived from a corpus row (a quoted
StudyContext or Claim) and a database fact that carries its own release,
record URI and digest. A rule that cannot be established from those inputs does
not fire; an in-vitro concentration is never compared with a mass-per-kg dose.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from lise.kernel import LiseStore
from lise.models import CorpusEntity
from lise_bio.models import DbFact, WetLabRiskFlag

__all__ = ["PreWetLabAuditor", "working_concentration_nM"]

_SEVERITY_ORDER = {"high": 0, "medium": 1, "info": 2}
_CONCENTRATION = re.compile(
    r"(?<![\w.])(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>nM|µM|μM|uM|mM)\b", re.IGNORECASE
)
_MASS_DOSE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:mg|g|µg|ug)/kg\b", re.IGNORECASE)
_INTRACELLULAR = (
    "nucleus",
    "nucleoplasm",
    "cytoplasm",
    "cytosol",
    "mitochond",
    "golgi",
    "endoplasmic",
    "organelle",
)
_MODALITY = ("antibody", "peptide", "immunoglobulin", "fab fragment")


def working_concentration_nM(text: str) -> tuple[float | None, bool]:
    """Return (concentration in nM, is_mass_per_kg); at most one dose is read."""
    body = text or ""
    match = _CONCENTRATION.search(body)
    value: float | None = None
    if match is not None:
        number = float(match.group("value"))
        factor = {"nM": 1.0, "µM": 1000.0, "μM": 1000.0, "uM": 1000.0, "mM": 1_000_000.0}
        value = number * factor[match.group("unit")]
    return value, _MASS_DOSE.search(body) is not None


def _taxon_id(system: str) -> int | None:
    """Infer the model-organism taxon from a StudyContext.system string."""
    body = (system or "").casefold()
    if "mus musculus" in body or "mouse" in body or "c57bl" in body:
        return 10090
    if "rattus norvegicus" in body or "rat" in body:
        return 10116
    if "danio rerio" in body or "zebrafish" in body:
        return 7955
    if "homo sapiens" in body or "human" in body:
        return 9606
    return None


def _read_corpus(store: LiseStore, topic_id: str | None) -> list[CorpusEntity]:
    """Read the requested scope once; pagination walks every row when unscoped."""
    corpus = store.corpus()
    if topic_id is not None:
        return list(corpus.by_topic(topic_id))
    rows: list[CorpusEntity] = []
    before: str | None = None
    while True:
        page = corpus.page(limit=500, before_id=before)
        if not page:
            return rows
        rows.extend(page)
        before = page[-1].id


class PreWetLabAuditor:
    """Turn corpus context and database facts into stable, evidence-backed flags."""

    def audit(
        self,
        store: LiseStore,
        *,
        topic_id: str | None = None,
        target_organism: str = "NCBITaxon:9606",
        db_facts: Sequence[DbFact],
    ) -> tuple[WetLabRiskFlag, ...]:
        entities = _read_corpus(store, topic_id)
        contexts = [entity for entity in entities if entity.kind == "context"]
        claim_ids = tuple(sorted(entity.id for entity in entities if entity.kind == "claim"))
        taxons = {
            taxon
            for context in contexts
            if (taxon := _taxon_id(str(context.payload.get("system", "")))) is not None
        }
        source_taxon = next(iter(taxons)) if len(taxons) == 1 else None
        cross_species = source_taxon is not None and target_organism != f"NCBITaxon:{source_taxon}"
        regimes = sorted(str(context.payload.get("dosage_regime", "")) for context in contexts)
        working: float | None = None
        mass_only = False
        for regime in regimes:
            value, is_mass = working_concentration_nM(regime)
            if working is None and value is not None:
                working = value
            mass_only = mass_only or (is_mass and value is None)
        interventions = " ".join(
            str(context.payload.get("intervention", "")) for context in contexts
        ).casefold()
        claim_text = " ".join(
            str(entity.payload.get("text", "")) for entity in entities if entity.kind == "claim"
        ).casefold()

        facts = tuple(db_facts)
        orthologs = [f for f in facts if f.facet_kind == "ortholog_conservation"]
        structures = [f for f in facts if f.facet_kind == "structure_confidence"]
        uniprot = [f for f in facts if f.facet_kind == "protein_domains"]
        chembl = [f for f in facts if f.facet_kind == "bioactivity_panel"]
        models = [
            f for f in structures if str(f.structured_data.get("entry_id", "")).startswith("AF-")
        ]
        experiments = [f for f in structures if "resolution_A" in f.structured_data]

        flags: list[WetLabRiskFlag] = []

        def add(
            severity: str,
            kind: str,
            summary: str,
            support: Sequence[DbFact] = (),
        ) -> None:
            keys = tuple(sorted(fact.fact_key for fact in support))
            flags.append(WetLabRiskFlag(severity, kind, summary, claim_ids, keys))

        if cross_species:
            for fact in orthologs:
                data = fact.structured_data
                if tuple(data.get("site_mismatches", ())):
                    add(
                        "high",
                        "ortholog_site_mismatch",
                        f"{fact.subject_curie} differs from the target at an annotated"
                        " active/binding site",
                        [fact],
                    )
                if tuple(data.get("domain_mismatches", ())):
                    add(
                        "medium",
                        "ortholog_domain_divergence",
                        f"{fact.subject_curie} carries {len(data['domain_mismatches'])}"
                        " divergent residues in the target-bearing domain",
                        [fact],
                    )
            if not any(f.structured_data.get("source_taxon_id") == source_taxon for f in orthologs):
                add(
                    "info",
                    "ortholog_missing",
                    f"no ortholog record for taxon NCBITaxon:{source_taxon} to {target_organism}",
                )

        audited = {
            fact.subject_curie.split(":", 1)[-1]
            for fact in uniprot
            if fact.subject_curie.startswith("UniProt:")
        }
        if working is not None:
            for fact in chembl:
                targets = fact.structured_data.get("targets", {})
                for target_id, target in sorted(targets.items()):
                    if target.get("uniprot_accession") in audited:
                        continue
                    measurements = [
                        m
                        for m in target.get("measurements", [])
                        if isinstance(m.get("value_nM"), (int, float))
                        and m.get("type") in ("Kd", "Ki", "IC50", "EC50")
                    ]
                    if not measurements:
                        continue
                    best = min(
                        measurements,
                        key=lambda m: (m.get("relation") != "=", float(m["value_nM"])),
                    )
                    potency = float(best["value_nM"])
                    if potency > 10 * working:
                        continue
                    severity = "high" if potency <= working else "medium"
                    ic50 = next((m for m in measurements if m.get("type") == "IC50"), None)
                    extra = ""
                    if ic50 is not None and ic50 is not best:
                        extra = f"; IC50 {float(ic50['value_nM']):g} nM"
                    add(
                        severity,
                        "off_target_activity",
                        f"{target.get('pref_name', target_id)} ({target_id}) "
                        f"{best['type']} {potency:g} nM at a {working:g} nM working dose "
                        f"({working / potency:.1f}x margin){extra}",
                        [fact],
                    )
        elif mass_only:
            add(
                "info",
                "dosage_not_comparable",
                "the regime is a mass-per-kg dose, not an in-vitro concentration;"
                " no selectivity verdict is drawn",
            )

        for fact in uniprot:
            locations = [
                str(loc).casefold() for loc in fact.structured_data.get("localizations", ())
            ]
            intracellular = bool(locations) and all(
                any(key in loc for key in _INTRACELLULAR) for loc in locations
            )
            modality = any(key in interventions or key in claim_text for key in _MODALITY)
            if intracellular and modality:
                add(
                    "medium",
                    "unreachable_localization",
                    f"{fact.subject_curie} is strictly intracellular; an antibody or peptide"
                    " modality cannot reach it in intact cells",
                    [fact],
                )

        for fact in models:
            confidence = fact.structured_data.get("min_site_plddt")
            if isinstance(confidence, (int, float)) and confidence < 70:
                add(
                    "medium",
                    "low_structure_confidence",
                    f"{fact.structured_data.get('entry_id', fact.subject_curie)} has pLDDT"
                    f" {confidence:g} in the target-site window",
                    [fact],
                )
        if models and not experiments:
            add(
                "info",
                "no_experimental_structure",
                "only a predicted AlphaFold model is available for the target site",
                models,
            )

        flags.sort(key=lambda flag: (_SEVERITY_ORDER[flag.severity], flag.kind, flag.summary))
        return tuple(flags)
