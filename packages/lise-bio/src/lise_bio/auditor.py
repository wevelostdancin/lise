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
_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {"protein", "human", "cells", "cell", "with", "from", "into", "nm", "um", "mg", "kg"}
)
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
_MODALITY = ("antibody", "peptide", "immunoglobulin", "fab")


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
    if re.search(r"\b(?:mus musculus|mouse|c57bl)\b", body):
        return 10090
    if re.search(r"\b(?:rattus norvegicus|rat|sprague)\b", body):
        return 10116
    if re.search(r"\b(?:danio rerio|zebrafish)\b", body):
        return 7955
    if re.search(r"\b(?:homo sapiens|human)\b", body):
        return 9606
    return None


def _taxon_value(value: object) -> int | None:
    """Taxon ids arrive as ints or strings; compare them as ints only."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _tokens(text: str) -> frozenset[str]:
    """Stable word tokens for a modest, name-level relevance check."""
    return frozenset(
        token
        for token in _TOKEN.findall((text or "").casefold())
        if len(token) >= 3 and token not in _STOPWORDS
    )


def _read_corpus(
    store: LiseStore,
    topic_id: str | None,
    paper_ids: Sequence[str] | None = None,
) -> list[CorpusEntity]:
    """Read the requested scope once; pagination walks every row when unscoped.

    `paper_ids` narrows the audit to one run's pool: a claim or a context of a
    paper the run never read must not raise a flag about this hypothesis. Entity
    nodes carry no paper identifier, so every label stays in scope for citation
    token matching; a label alone never raises a flag.
    """
    corpus = store.corpus()
    if topic_id is not None:
        rows = list(corpus.by_topic(topic_id))
    else:
        rows = []
        before: str | None = None
        while True:
            page = corpus.page(limit=500, before_id=before)
            if not page:
                break
            rows.extend(page)
            before = page[-1].id
    if paper_ids is not None:
        allowed = {str(paper_id) for paper_id in paper_ids}
        rows = [
            entity
            for entity in rows
            if entity.kind == "entity" or str(entity.payload.get("paper_id", "")) in allowed
        ]
    return rows


class PreWetLabAuditor:
    """Turn corpus context and database facts into stable, evidence-backed flags."""

    def audit(
        self,
        store: LiseStore,
        *,
        topic_id: str | None = None,
        target_organism: str = "NCBITaxon:9606",
        db_facts: Sequence[DbFact],
        paper_ids: Sequence[str] | None = None,
    ) -> tuple[WetLabRiskFlag, ...]:
        entities = _read_corpus(store, topic_id, paper_ids)
        contexts = [entity for entity in entities if entity.kind == "context"]
        context_index = {entity.id: entity for entity in contexts}
        claims = [entity for entity in entities if entity.kind == "claim"]
        labels = {
            str(entity.payload.get("curie", "")).casefold(): str(entity.payload.get("label", ""))
            for entity in entities
            if entity.kind == "entity"
        }

        taxons = {
            taxon
            for context in contexts
            if (taxon := _taxon_id(str(context.payload.get("system", "")))) is not None
        }
        target_id = target_organism.split(":", 1)[-1]
        cross_species = bool(taxons) and target_id not in {str(taxon) for taxon in taxons}
        source_taxons = sorted(taxon for taxon in taxons if str(taxon) != target_id)

        regimes = sorted(str(context.payload.get("dosage_regime", "")) for context in contexts)
        concentrations: list[float] = []
        mass_only = False
        for regime in regimes:
            value, is_mass = working_concentration_nM(regime)
            if value is not None:
                concentrations.append(value)
            mass_only = mass_only or (is_mass and value is None)
        # Worst-case exposure: the maximum numeric concentration, not the first
        # string in lexicographic order.
        working = max(concentrations) if concentrations else None
        interventions = " ".join(
            str(context.payload.get("intervention", "")) for context in contexts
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

        def relevant_claims(tokens: frozenset[str], taxon: int | None = None) -> tuple[str, ...]:
            """Cite only claims about the named entities or the relevant source taxon."""
            ids: list[str] = []
            for claim in claims:
                facets = claim.payload.get("facets") or {}
                text = " ".join(
                    [str(claim.payload.get("text", "")), *(str(value) for value in facets.values())]
                )
                context = context_index.get(str(claim.payload.get("context_id", "")))
                from_taxon = taxon is not None and (
                    (
                        context is not None
                        and _taxon_id(str(context.payload.get("system", ""))) == taxon
                    )
                    or _taxon_id(str(facets.get("system", ""))) == taxon
                )
                if from_taxon or (tokens and _tokens(text) & tokens):
                    ids.append(claim.id)
            return tuple(sorted(set(ids)))

        def target_tokens(fact: DbFact) -> frozenset[str]:
            curies = [
                str(fact.structured_data.get("target_curie", fact.subject_curie)),
                fact.subject_curie,
            ]
            accessions = [curie.split(":", 1)[-1] for curie in curies if ":" in curie]
            names = [labels.get(curie.casefold(), "") for curie in curies]
            return _tokens(" ".join([*accessions, *names]))

        flags: list[WetLabRiskFlag] = []

        def add(
            severity: str,
            kind: str,
            summary: str,
            support: Sequence[DbFact] = (),
            claim_ids: tuple[str, ...] = (),
        ) -> None:
            keys = tuple(sorted(fact.fact_key for fact in support))
            flags.append(WetLabRiskFlag(severity, kind, summary, claim_ids, keys))

        if cross_species:
            for fact in orthologs:
                target_taxon = _taxon_value(fact.structured_data.get("target_taxon_id"))
                if target_taxon is not None and str(target_taxon) != target_id:
                    continue
                origin = _taxon_value(fact.structured_data.get("source_taxon_id"))
                if origin is not None and origin not in source_taxons:
                    continue
                citations = tuple(
                    set().union(
                        *(relevant_claims(target_tokens(fact), taxon) for taxon in source_taxons)
                    )
                    if source_taxons
                    else set()
                )
                if tuple(fact.structured_data.get("site_mismatches", ())):
                    add(
                        "high",
                        "ortholog_site_mismatch",
                        f"{fact.subject_curie} differs from the target at an annotated"
                        " active/binding site",
                        [fact],
                        citations,
                    )
                if tuple(fact.structured_data.get("domain_mismatches", ())):
                    add(
                        "medium",
                        "ortholog_domain_divergence",
                        f"{fact.subject_curie} carries {len(fact.structured_data['domain_mismatches'])}"
                        " divergent residues in the target-bearing domain",
                        [fact],
                        citations,
                    )
            if not any(
                _taxon_value(f.structured_data.get("source_taxon_id")) in source_taxons
                for f in orthologs
            ):
                citations = tuple(
                    set().union(*(relevant_claims(frozenset(), taxon) for taxon in source_taxons))
                    if source_taxons
                    else set()
                )
                add(
                    "info",
                    "ortholog_missing",
                    f"no ortholog record for taxa {source_taxons} to {target_organism}",
                    (),
                    citations,
                )

        audited = {
            fact.subject_curie.split(":", 1)[-1]
            for fact in uniprot
            if fact.subject_curie.startswith("UniProt:")
        }
        # Without an intended-target UniProt fact we cannot exclude the
        # on-target, so no selectivity verdict is drawn at all.
        if working is not None and uniprot:
            for fact in chembl:
                molecule = _tokens(str(fact.structured_data.get("pref_name", "")))
                targets = fact.structured_data.get("targets", {})
                for target_id, target in sorted(targets.items()):
                    if target.get("uniprot_accession") in audited:
                        continue
                    measurements = [
                        m
                        for m in target.get("measurements", [])
                        # A '>'/'<' row is a bound, not a measured potency.
                        if m.get("relation") == "="
                        and isinstance(m.get("value_nM"), (int, float))
                        and m.get("type") in ("Kd", "Ki", "IC50", "EC50")
                    ]
                    if not measurements:
                        continue
                    best = min(measurements, key=lambda m: float(m["value_nM"]))
                    potency = float(best["value_nM"])
                    if potency > 10 * working:
                        continue
                    severity = "high" if potency <= working else "medium"
                    ic50 = next((m for m in measurements if m.get("type") == "IC50"), None)
                    extra = ""
                    if ic50 is not None and ic50 is not best:
                        extra = f"; IC50 {float(ic50['value_nM']):g} nM"
                    citations = relevant_claims(
                        molecule
                        | _tokens(str(target.get("pref_name", "")))
                        | _tokens(str(target.get("uniprot_accession", "")))
                        | _tokens(target_id)
                    )
                    add(
                        severity,
                        "off_target_activity",
                        f"{target.get('pref_name', target_id)} ({target_id}) "
                        f"{best['type']} {potency:g} nM at a {working:g} nM working dose "
                        f"({working / potency:.1f}x margin){extra}",
                        [fact],
                        citations,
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
            modality = any(key in interventions for key in _MODALITY)
            if intracellular and modality:
                add(
                    "medium",
                    "unreachable_localization",
                    f"{fact.subject_curie} is strictly intracellular; an antibody or peptide"
                    " modality cannot reach it in intact cells",
                    [fact],
                    relevant_claims(target_tokens(fact)),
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
                    relevant_claims(target_tokens(fact)),
                )
        if models and not experiments:
            add(
                "info",
                "no_experimental_structure",
                "only a predicted AlphaFold model is available for the target site",
                models,
                tuple(set().union(*(relevant_claims(target_tokens(f)) for f in models))),
            )

        flags.sort(key=lambda flag: (_SEVERITY_ORDER[flag.severity], flag.kind, flag.summary))
        return tuple(flags)
