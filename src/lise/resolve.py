"""A read-only verdict matrix over the evidence of one hypothesis.

A pair of claims can disagree because the evidence points in opposite
directions, because it was gathered under different conditions, or because one
edge was closed before the other was asserted. Another pair simply cannot be
judged: a missing facet is reported, never filled in with a default. This
module names those cases; it does not write a verdict back to the corpus.

An outcome is compared by its closed class when both claims name one (or the
free text names exactly one to a conservative classifier), and by free text
otherwise; each pair records which of the two decided it as "basis".
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from itertools import combinations
from typing import Any

from lise.kernel import LiseStore
from lise.matching import NameIndex, match_form
from lise.models import (
    DIRECTIONAL_EVIDENCE_RELATIONS,
    OUTCOME_CLASSES,
    OUTCOME_POLARITY,
    PROMPT_FACET_KEYS,
    REQUIRED_FACETS,
    CorpusEntity,
    ValidationError,
    canonical_entity_names,
    effect_of,
    normalize_entity_name,
)
from lise.store import CorpusStore, Link

__all__ = [
    "CONFLICT_VERDICTS",
    "classify_outcome",
    "contradiction_matrix",
    "corpus_conflicts",
    "split_condition",
]

_DIRECTION = "direction"
#: Facets whose difference explains a disagreement. sample_size is reported but
#: does not turn a pair into a scope difference on its own: it changes power,
#: not the conditions of the effect.
#: Facets whose difference means the two claims tested different conditions.
#: The system is deliberately absent: a different model or population is the
#: classic explanation of a disagreement, not a reason to call the claims
#: incomparable.  It travels as the population axis instead.
_COMPARABLE_FACETS = frozenset({"intervention", "outcome", "study_type"})
#: A verdict needs these. An unknown condition is never guessed, so a missing
#: one is "insufficient_scope" rather than a contradiction. The extraction seam
#: requires the same set, so the two cannot drift.
_REQUIRED_FACETS = REQUIRED_FACETS
#: The class that says "a quantity none of the named classes covers". Two claims
#: that both say it have not named the same endpoint, so they stay on free text.
_OTHER_CLASS = "other"
#: The edge that says a claim is about an entity; it turns a facet value from a
#: string into a canonical subject.
_REL_MENTION = "mentions"
_VERDICTS = (
    "contradiction",
    "conditional_divergence",
    "scope_difference",
    "supersession",
    "insufficient_scope",
    "agree",
)


def _claim_entry(link: Link, entity: CorpusEntity, mentions: list[str]) -> dict[str, Any]:
    """Render one evidence edge, the claim it names and the entities it mentions."""
    payload = entity.payload
    raw_facets = payload.get("facets")
    facets: dict[str, str] = dict(raw_facets) if isinstance(raw_facets, Mapping) else {}
    paper_id = payload.get("paper_id")
    return {
        "claim_id": entity.id,
        "paper_id": paper_id if isinstance(paper_id, str) else None,
        "relation": link.rel,
        "confidence": link.confidence,
        "certainty": link.certainty,
        "certainty_reasons": json.loads(link.certainty_reasons),
        "valid_from": link.valid_from,
        "valid_to": link.valid_to,
        "facets": facets,
        "missing_facets": sorted(PROMPT_FACET_KEYS - set(facets)),
        "mentions": mentions,
    }


def _mention_names(corpus: Any, claim_id: str) -> dict[str, frozenset[str]]:
    """The names of every entity a claim mentions, keyed by node id."""
    targets = [link.dst_id for link in corpus.links_of(claim_id, rel=_REL_MENTION)]
    nodes = corpus.get_many(targets)
    return {
        node_id: frozenset(canonical_entity_names(node.payload))
        for node_id, node in nodes.items()
        if node.kind == "entity"
    }


def _mention_names_many(
    corpus: Any, claim_ids: Sequence[str]
) -> dict[str, dict[str, frozenset[str]]]:
    """Batch _mention_names: one links query per chunk instead of one per claim."""
    ids = list(dict.fromkeys(claim_ids))
    if not ids:
        return {}
    batch = getattr(corpus, "links_of_many", None)
    if batch is None:
        return {claim_id: _mention_names(corpus, claim_id) for claim_id in ids}
    links_by_claim = batch(ids, rel=_REL_MENTION)
    targets = sorted({link.dst_id for rows in links_by_claim.values() for link in rows})
    nodes = corpus.get_many(targets) if targets else {}
    result: dict[str, dict[str, frozenset[str]]] = {}
    for claim_id in ids:
        result[claim_id] = {
            link.dst_id: frozenset(canonical_entity_names(nodes[link.dst_id].payload))
            for link in links_by_claim.get(claim_id, [])
            if link.dst_id in nodes and nodes[link.dst_id].kind == "entity"
        }
    return result


def _name_index(corpus: CorpusStore) -> NameIndex:
    """Every entity name in the corpus, from the shared cached snapshot."""
    return corpus.names_snapshot().index()


def _canonical_node(
    index: NameIndex,
    mentions: Mapping[str, frozenset[str]],
    value: str,
) -> str | None:
    """The node a facet value names, or None when the corpus cannot say.

    A unique name resolves on its own. When several nodes own the same spelling,
    the claim's mentions decide; if they do not, the value stays unresolved —
    a guess here would equate two different subjects.
    """
    owners = index.owners_of(value)
    if len(owners) == 1:
        return next(iter(owners))
    touched = owners & set(mentions)
    return next(iter(touched)) if len(touched) == 1 else None


def _entity_set(
    index: NameIndex,
    mentions: Mapping[str, frozenset[str]],
    value: str,
) -> frozenset[str]:
    """The entities a facet value names, by whole-word matches on their names.

    A name shared by several nodes names none of them unless the claim's
    mentions single one out; guessing here would equate different subjects.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return frozenset()
    found: set[str] = set()
    for _, owners in index.names_in(text).items():
        if len(owners) == 1:
            found.update(owners)
            continue
        touched = owners & set(mentions)
        if len(touched) == 1:
            found.update(touched)
    return frozenset(found)


#: How a facet value names a comparison: "arm versus comparator". The arm is the
#: condition under test, the comparator is what it was tested against; the two
#: are compared apart, because "KD vs Western diet" and "KD vs chow" are
#: different experiments even though both arms are a ketogenic diet.
_COMPARATOR_MARKERS: tuple[str, ...] = (
    " versus ",
    " vs. ",
    " vs ",
    " compared with ",
    " compared to ",
    " relative to ",
    " against ",
)

#: One pattern for every marker, matched with IGNORECASE on the original text.
#: Searching a casefolded copy would return an index that no longer lines up
#: with the original when casefolding changes length ("Weiß" -> "weiss").
_COMPARATOR_RE = re.compile(
    "|".join(re.escape(marker) for marker in _COMPARATOR_MARKERS), re.IGNORECASE
)


#: Words that name an outcome class without an entity match. Conservative on
#: purpose: a claim whose outcome hits two classes is not classified, because a
#: wrong merge makes a later novelty verdict look factual. Bare "tumor" is NOT a
#: keyword: "tumor incidence" must stay initiation, not burden.
_OUTCOME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "tumor_burden": (
        "tumor growth",
        "tumour growth",
        "tumor volume",
        "tumour volume",
        "tumor weight",
        "tumour weight",
        "tumor burden",
        "tumour burden",
        "tumor size",
        "tumour size",
        "tumor mass",
        "bioluminescence",
        "metastasis",
        "metastases",
        "melanoma",
        "carcinoma",
        "glioma",
        "neoplasm",
    ),
    "tumor_initiation": (
        "tumor incidence",
        "tumour incidence",
        "tumor multiplicity",
        "tumour multiplicity",
        "incidence",
        "initiation",
        "latency",
    ),
    "cell_growth": (
        "proliferation",
        "viability",
        "ki-67",
        "ki67",
        "apoptosis",
        "cell growth",
        "colony formation",
    ),
    "survival": ("survival", "lifespan", "life span", "mortality"),
    "body_weight": ("body weight", "bodyweight", "body mass", "weight gain"),
    "glucose": ("blood glucose", "glucose", "glycemia", "glycaemia", "fasting glucose"),
    "ketones": (
        "β-hydroxybutyrate",
        "beta-hydroxybutyrate",
        "βhb",
        "ketone bodies",
        "ketones",
        "acetoacetate",
    ),
    "tumor_metabolism": (
        "lactate",
        "oxphos",
        "oxidative phosphorylation",
        "metabolic flux",
        "glycolysis",
        "atp",
        "metabolite",
        "metabolites",
    ),
    "lipids": (
        "cholesterol",
        "hdl",
        "ldl",
        "triglyceride",
        "triglycerides",
        "tag",
        "lipid",
        "lipids",
        "fatty acid",
    ),
    #: The legacy class is declared only, never derived: a claim written before
    #: the split keeps its class instead of being refiled by a guess.
    "insulin_homeostasis": (),
    "insulin_sensitivity": ("insulin sensitivity",),
    "insulin_resistance": ("insulin resistance", "homa-ir"),
    "insulin_level": (
        "insulin level",
        "insulin levels",
        "fasting insulin",
        "plasma insulin",
        "serum insulin",
    ),
    "immune_response": (
        "immune",
        "cd8",
        "cd4",
        "t-cell",
        "t cells",
        "macrophage",
        "cytokine",
        "iba-1",
        "infiltration",
        "foxp3",
        "lymphocyte",
    ),
    "gene_expression": ("expression", "mrna", "transcript", "transcription"),
    "protein_activity": (
        "phosphorylation",
        "enzyme activity",
        "kinase activity",
        "protein level",
        "protein levels",
    ),
    "histology": (
        "histology",
        "histological",
        "morphology",
        "staining",
        "necrosis",
        "fibrosis",
        "invasion",
        "density",
    ),
    "microbiome": ("microbiome", "microbiota", "diversity", "richness"),
    "cognition": ("cognition", "cognitive", "memory", "behavior", "behaviour", "learning"),
    "clinical_outcome": ("disease activity", "pasdas", "course"),
    "symptom_severity": (
        "symptom",
        "symptoms",
        "severity",
        "depression score",
        "depressive symptoms",
        "bdi",
        "hamd",
        "madrs",
        "hrsd",
        "symptom score",
    ),
    "treatment_response": (
        "response rate",
        "clinical response",
        "remission",
        "improvement",
        "responder",
    ),
    "adverse_event": ("adverse", "toxicity", "side effect", "side effects", "safety"),
    "coagulation": ("platelet", "platelets", "coagulation", "thrombosis", "clotting"),
    "drug_level": (
        "plasma concentration",
        "serum concentration",
        "plasma level",
        "serum level",
        "bioavailability",
        "drug level",
        "concentration",
    ),
    "meta_summary": ("heterogeneity", "publication bias", "meta-analysis", "pooled"),
}


def classify_outcome(text: str) -> str | None:
    """Name one outcome class from a free-text outcome, or refuse.

    A legacy claim written before the closed vocabulary carries no
    outcome_class; the novelty cluster cannot group it, so prior art never
    crosses papers. The classifier fills that gap only when the wording names
    exactly one class. Two classes, or none, return None: the claim then stays on
    the entity path, which is honest about not knowing rather than merging by a
    guess.
    """
    folded = " ".join(str(text or "").split()).casefold()
    if not folded:
        return None
    hits: set[str] = set()
    for outcome_class, phrases in _OUTCOME_KEYWORDS.items():
        if outcome_class not in OUTCOME_CLASSES:
            continue
        for phrase in phrases:
            pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
            if re.search(pattern, folded):
                hits.add(outcome_class)
                break
    return next(iter(hits)) if len(hits) == 1 else None


def _outcome_class(facets: Mapping[str, Any]) -> str | None:
    """The outcome class a claim names, declared or classified.

    A claim written before the class existed still has a free-text outcome; the
    same conservative classifier the novelty cluster uses fills the gap, so the
    matrix and the cluster cannot disagree about what a claim is about. A
    declared class is never re-asked, and "other" is an escape hatch rather than
    a class two claims can share: both fall back to the free text.
    """
    declared = str(facets.get("outcome_class") or "").strip()
    if declared:
        return declared if declared in OUTCOME_CLASSES and declared != _OTHER_CLASS else None
    derived = classify_outcome(str(facets.get("outcome") or ""))
    return derived if derived and derived != _OTHER_CLASS else None


def split_condition(value: str) -> tuple[str, str | None]:
    """Split "arm versus comparator" into its two named conditions.

    No marker means no comparator: the whole value is the arm. An empty side is
    not a comparison, so the value stays whole rather than inventing one.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return "", None
    match = _COMPARATOR_RE.search(text)
    if match is not None and match.start() > 0:
        arm = text[: match.start()].strip(" ,;:")
        comparator = text[match.end() :].strip(" ,;:")
        if arm and comparator:
            return arm, comparator
    return text, None


class _FacetCache:
    """The name matches of one claim, computed once and reused per pair.

    A corpus scan classifies the same claim against many others; without this
    memo every pair re-scans the whole name index for the same facet value.
    """

    __slots__ = ("_co", "_entities", "_index", "_mentions")

    def __init__(self, index: NameIndex, mentions: Mapping[str, frozenset[str]]) -> None:
        self._index = index
        self._mentions = mentions
        self._entities: dict[str, frozenset[str]] = {}
        self._co: dict[str, tuple[str, ...]] = {}

    def entities(self, value: object) -> frozenset[str]:
        key = str(value or "")
        cached = self._entities.get(key)
        if cached is None:
            cached = _entity_set(self._index, self._mentions, key)
            self._entities[key] = cached
        return cached

    def co_tokens(self, arm: str) -> tuple[str, ...]:
        cached = self._co.get(arm)
        if cached is None:
            cached = _co_tokens(arm, self._index)
            self._co[arm] = cached
        return cached


def _same_entities(
    a_value: str,
    b_value: str,
    index: NameIndex,
    a_mentions: Mapping[str, frozenset[str]],
    b_mentions: Mapping[str, frozenset[str]],
    *,
    a_cache: _FacetCache | None = None,
    b_cache: _FacetCache | None = None,
) -> bool:
    """Whether two values name the same entities.

    Both sides naming entities compare as sets: one value may spell out several
    entities while the other names only one of them. When either set is empty,
    the old whole-value resolution is the fallback — a resolved node against an
    unresolved one is not equal, and two unresolved values compare as text.
    """
    a_entities = (
        a_cache.entities(a_value)
        if a_cache is not None
        else _entity_set(index, a_mentions, a_value)
    )
    b_entities = (
        b_cache.entities(b_value)
        if b_cache is not None
        else _entity_set(index, b_mentions, b_value)
    )
    if a_entities and b_entities:
        return a_entities == b_entities
    a_node = _canonical_node(index, a_mentions, a_value)
    b_node = _canonical_node(index, b_mentions, b_value)
    if a_node is None and b_node is None:
        return match_form(a_value) == match_form(b_value)
    return a_node is not None and a_node == b_node


def _same_side(
    index: NameIndex,
    a_mentions: Mapping[str, frozenset[str]],
    a_value: str,
    b_mentions: Mapping[str, frozenset[str]],
    b_value: str,
    *,
    a_cache: _FacetCache | None = None,
    b_cache: _FacetCache | None = None,
) -> bool:
    """Whether two named conditions name the same entities."""
    return _same_entities(
        a_value,
        b_value,
        index,
        a_mentions,
        b_mentions,
        a_cache=a_cache,
        b_cache=b_cache,
    )


#: Connectors of a combination, not part of the condition itself.
_CO_CONNECTORS = frozenset(
    {
        "plus",
        "and",
        "with",
        "vs",
        "versus",
        "compared",
        "to",
        "supplemented",
        "enriched",
        "combined",
        "alone",
        "the",
        "of",
        "in",
        "on",
    }
)


def _co_tokens(arm: str, index: NameIndex) -> tuple[str, ...]:
    """What an arm adds beside the entity names it already resolves to.

    A boolean "the arm mentions a +" is not enough: "EPA + DHA" and "EPA and
    DHA" are one combination while "KD + rapamycin" and "KD + bevacizumab" are
    two different ones, and both pairs resolve to the same entity set when the
    second drug is not in the table.  The residual tokens tell them apart.
    """
    text = match_form(arm)
    for name in index.names:
        text = re.sub(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", " ", text)
    tokens = re.findall(r"[a-z0-9β-]+", text)
    return tuple(
        sorted({token for token in tokens if token not in _CO_CONNECTORS and len(token) > 2})
    )


def _same_value(
    index: NameIndex,
    a_mentions: Mapping[str, frozenset[str]],
    a_value: str,
    b_mentions: Mapping[str, frozenset[str]],
    b_value: str,
    *,
    a_cache: _FacetCache | None = None,
    b_cache: _FacetCache | None = None,
) -> bool:
    """Whether two facet values describe the same condition.

    A value is an arm, optionally followed by the comparator it was tested
    against. The arms must name the same entities. Two named comparators must
    agree too; a comparator named on only one side is missing detail, not a
    different experiment.
    """
    a_arm, a_comparator = split_condition(a_value)
    b_arm, b_comparator = split_condition(b_value)
    if not _same_side(
        index, a_mentions, a_arm, b_mentions, b_arm, a_cache=a_cache, b_cache=b_cache
    ):
        return False
    if a_comparator is None or b_comparator is None:
        return True
    return _same_side(
        index,
        a_mentions,
        a_comparator,
        b_mentions,
        b_comparator,
        a_cache=a_cache,
        b_cache=b_cache,
    )


def _classify(
    a: dict[str, Any],
    b: dict[str, Any],
    index: NameIndex,
    a_mentions: Mapping[str, frozenset[str]],
    b_mentions: Mapping[str, frozenset[str]],
    *,
    a_cache: _FacetCache | None = None,
    b_cache: _FacetCache | None = None,
) -> dict[str, Any]:
    """Classify one unordered pair, stopping at the first rule that applies."""
    verdict = ""
    differs: list[str] = []
    axes: list[str] = []
    reason = ""
    a_class = _outcome_class(a["facets"])
    b_class = _outcome_class(b["facets"])
    # Which key decides the outcome comparison. A class is the coarser key, so it
    # is used only when both claims name one; otherwise the free text is the only
    # evidence there is, exactly as before the class existed.
    basis = "outcome_class" if a_class is not None and b_class is not None else "outcome"

    if (a["valid_to"] is None) != (b["valid_to"] is None):
        closed, open_edge = (a, b) if a["valid_to"] is not None else (b, a)
        closed_from, open_from = closed["valid_from"], open_edge["valid_from"]
        if closed_from is not None and open_from is not None and closed_from < open_from:
            verdict = "supersession"
            reason = (
                f"earlier {closed_from} edge closed on {closed['valid_to']}"
                f" before the open {open_from} edge"
            )

    if not verdict:
        a_facets, b_facets = a["facets"], b["facets"]
        for key in sorted(_COMPARABLE_FACETS):
            if key not in a_facets or key not in b_facets:
                continue
            if key == "outcome" and basis == "outcome_class":
                if a_class != b_class or (
                    OUTCOME_POLARITY.get(a_class or "") == "axis"
                    and not _same_entities(
                        a_facets[key],
                        b_facets[key],
                        index,
                        a_mentions,
                        b_mentions,
                        a_cache=a_cache,
                        b_cache=b_cache,
                    )
                ):
                    differs.append(key)
                continue
            if not _same_value(
                index,
                a_mentions,
                a_facets[key],
                b_mentions,
                b_facets[key],
                a_cache=a_cache,
                b_cache=b_cache,
            ):
                differs.append(key)
        if differs:
            verdict = "scope_difference"
            if len(differs) == 1:
                key = differs[0]
                if key == "outcome" and basis == "outcome_class":
                    if a_class != b_class:
                        reason = f"outcome class differs: {a_class} vs {b_class}"
                    else:
                        reason = f"outcome differs: {a_facets[key]} vs {b_facets[key]}"
                elif normalize_entity_name(a_facets[key]) == normalize_entity_name(b_facets[key]):
                    reason = f"{key} {a_facets[key]!r} names different entities on each side"
                else:
                    reason = f"{key} differs: {a_facets[key]} vs {b_facets[key]}"
            else:
                reason = f"facets differ: {', '.join(differs)}"
        else:
            missing = sorted(
                (_REQUIRED_FACETS & set(a["missing_facets"]))
                | (_REQUIRED_FACETS & set(b["missing_facets"]))
            )
            if missing:
                verdict = "insufficient_scope"
                reason = f"missing facets: {', '.join(missing)}"
            else:
                # The class may be derived from the free text rather than declared, so
                # the effect must see the resolved class, not the raw facets.
                ea = effect_of({**a_facets, "outcome_class": a_class} if a_class else a_facets)
                eb = effect_of({**b_facets, "outcome_class": b_class} if b_class else b_facets)
                a_direction = a_facets.get(_DIRECTION)
                b_direction = b_facets.get(_DIRECTION)
                unknown = {"mixed", "unclear"} & {a_direction, b_direction}
                opposite: bool | None
                if "unclear" in (a_direction, b_direction):
                    # "unclear" is the absence of a direction, not a direction
                    # two claims can share: it cannot make them agree.
                    opposite = None
                elif ea in ("better", "worse", "none") and eb in ("better", "worse", "none"):
                    opposite = {ea, eb} == {"better", "worse"} or (ea == "none") != (eb == "none")
                elif unknown and a_direction != b_direction:
                    opposite = None
                else:
                    opposite = a_direction != b_direction and {a_direction, b_direction} <= {
                        "increase",
                        "decrease",
                        "no_effect",
                    }
                if opposite is None:
                    verdict = "insufficient_scope"
                    reason = f"unknown direction: {a_direction} vs {b_direction}"
                elif not opposite:
                    verdict = "agree"
                    reason = (
                        "compatible effects under different populations"
                        if not _same_population(
                            str(a_facets.get("system") or ""),
                            str(b_facets.get("system") or ""),
                        )
                        else "same conditions, compatible effects"
                    )
                else:
                    # Axes explain a disagreement; an agreement needs no excuse.
                    if (
                        "timepoint" in a_facets
                        and "timepoint" in b_facets
                        and normalize_entity_name(a_facets["timepoint"])
                        != normalize_entity_name(b_facets["timepoint"])
                    ):
                        axes.append("timepoint")
                    if "analysis_scope" in a_facets and "analysis_scope" in b_facets:
                        a_scope = a_facets["analysis_scope"]
                        b_scope = b_facets["analysis_scope"]
                        if (
                            a_scope != "unspecified"
                            and b_scope != "unspecified"
                            and a_scope != b_scope
                        ):
                            axes.append("analysis_scope")
                    if "dosage" in a_facets and "dosage" in b_facets:
                        a_dosage = normalize_entity_name(str(a_facets["dosage"]))
                        b_dosage = normalize_entity_name(str(b_facets["dosage"]))
                        if a_dosage and b_dosage and a_dosage != b_dosage:
                            axes.append("dosage")
                    a_arm, _ = split_condition(str(a_facets.get("intervention") or ""))
                    b_arm, _ = split_condition(str(b_facets.get("intervention") or ""))
                    a_co = a_cache.co_tokens(a_arm) if a_cache else _co_tokens(a_arm, index)
                    b_co = b_cache.co_tokens(b_arm) if b_cache else _co_tokens(b_arm, index)
                    if a_co != b_co:
                        axes.append("co_intervention")
                    if not _same_population(
                        str(a_facets.get("system") or ""), str(b_facets.get("system") or "")
                    ):
                        axes.append("population")
                    axes.sort()
                    if a_facets[_DIRECTION] == b_facets[_DIRECTION]:
                        reason = f"same conditions, opposite effects: {ea} vs {eb}"
                    else:
                        reason = (
                            "same conditions, direction"
                            f" {a_facets[_DIRECTION]} vs {b_facets[_DIRECTION]}"
                        )
                    if axes:
                        verdict = "conditional_divergence"
                        reason = f"{reason}; explained by {', '.join(axes)}"
                    else:
                        verdict = "contradiction"

    return {
        "a": a["claim_id"],
        "b": b["claim_id"],
        "verdict": verdict,
        "basis": basis,
        "differs": differs,
        "axes": axes,
        "reason": reason,
    }


def contradiction_matrix(store: LiseStore, hypothesis_id: str) -> dict[str, Any]:
    """Return the sorted claim list, every pair verdict and a complete summary.

    Unknown ids and ids of other kinds are refused: an empty matrix is not a
    finding. Only evidence edges are read, and nothing here writes to the store.
    """
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None:
        raise ValidationError(f"contradiction_matrix: unknown hypothesis {hypothesis_id!r}")
    if hypothesis.kind != "hypothesis":
        raise ValidationError(f"contradiction_matrix: {hypothesis_id!r} is not a hypothesis")

    evidence = [
        link
        for link in corpus.links_of(hypothesis_id)
        if link.rel in DIRECTIONAL_EVIDENCE_RELATIONS
    ]
    entities = corpus.get_many([link.dst_id for link in evidence])
    claims: list[dict[str, Any]] = []
    evidence_claims: list[CorpusEntity] = []
    for link in evidence:
        entity = entities.get(link.dst_id)
        if entity is None or entity.kind != "claim":
            raise ValidationError(f"contradiction_matrix: evidence {link.dst_id!r} is not a claim")
        evidence_claims.append(entity)
    mentions_by_claim = _mention_names_many(corpus, [entity.id for entity in evidence_claims])
    for link, entity in zip(evidence, evidence_claims, strict=False):
        claims.append(_claim_entry(link, entity, sorted(mentions_by_claim[entity.id])))
    claims.sort(key=lambda claim: claim["claim_id"])

    index = _name_index(corpus)
    caches = {
        claim_id: _FacetCache(index, mentions) for claim_id, mentions in mentions_by_claim.items()
    }
    pairs = [
        _classify(
            a,
            b,
            index,
            mentions_by_claim[a["claim_id"]],
            mentions_by_claim[b["claim_id"]],
            a_cache=caches[a["claim_id"]],
            b_cache=caches[b["claim_id"]],
        )
        for a, b in combinations(claims, 2)
    ]
    pairs.sort(key=lambda pair: (pair["a"], pair["b"]))
    summary: dict[str, int] = {verdict: 0 for verdict in _VERDICTS}
    for pair in pairs:
        summary[pair["verdict"]] += 1

    return {
        "hypothesis_id": hypothesis_id,
        "claims": claims,
        "pairs": pairs,
        "summary": summary,
    }


#: The verdicts a corpus-wide scan reports. Agreement is not a finding and a
#: scope difference is not a conflict, so neither leaves this module.
#: The verdicts that make a pair a disagreement worth reporting; the engine's
#: run-scoped summary counts exactly these, so it imports the tuple rather than
#: keeping a second copy that could drift.
CONFLICT_VERDICTS = ("contradiction", "conditional_divergence")
_CONFLICT_VERDICTS = CONFLICT_VERDICTS


#: Words too common in a system description to tell two systems apart. Grouping
#: on them would pair a mouse model with a patient cohort.
_SYSTEM_STOPWORDS = frozenset(
    {"the", "and", "with", "from", "into", "treated", "using", "under", "were", "was", "for"}
)


def _facet_key(
    index: NameIndex,
    mentions: Mapping[str, frozenset[str]],
    value: str,
    *,
    cache: _FacetCache | None = None,
) -> tuple[str, tuple[str, ...] | str]:
    """A grouping key for one facet value: entity ids when known, text otherwise."""
    entities = cache.entities(value) if cache is not None else _entity_set(index, mentions, value)
    if entities:
        return ("nodes", tuple(sorted(entities)))
    return ("text", match_form(value))


def _system_words(value: str) -> frozenset[str]:
    """The distinctive words of a system phrase, for a similarity check."""
    text = normalize_entity_name(value)
    return frozenset(
        word
        for word in re.findall(r"[a-z0-9β-]+", text)
        if len(word) > 2 and word not in _SYSTEM_STOPWORDS
    )


def _same_population(a_value: str, b_value: str) -> bool:
    """Whether two system phrases describe the same population.

    Entities alone are too coarse: "patients with epilepsy" and "patients with
    glioma" can share a generic entity and would look like one population.  Half
    of the distinctive words must agree; below that the pair is still reported,
    but as a divergence explained by the population axis, not as a contradiction
    between the same conditions.
    """
    first, second = _system_words(a_value), _system_words(b_value)
    if not first or not second:
        return normalize_entity_name(a_value) == normalize_entity_name(b_value)
    return len(first & second) / len(first | second) >= 0.5


def corpus_conflicts(
    store: LiseStore,
    *,
    topic_id: str | None = None,
    limit: int | None = None,
    outcome_class: str | None = None,
    domain: str = "biomed",
) -> dict[str, Any]:
    """Read the whole corpus and name its cross-paper disagreements.

    A hypothesis is a lens, not a gate: this scan asks the corpus itself where
    two papers tested the same arm, system, outcome and study type in opposite
    directions.  Claims are grouped by that core first, so only comparable
    claims are paired; pairs inside one paper are skipped, because a difference
    between two statements of one experiment is not a disagreement between
    authors.  Claims missing a required facet are counted, not paired: an
    unknown condition cannot be reported as a conflict.
    """
    corpus = store.corpus()
    if outcome_class is not None:
        ids = corpus.claim_ids_for_cluster(
            domain=domain, outcome_class=outcome_class, topic_id=topic_id, limit=limit
        )
        fetched = corpus.get_many(ids)
        claims = [fetched[claim_id] for claim_id in ids if claim_id in fetched]
        total = len(claims)
    else:
        total = corpus.count(kind="claim", topic_id=topic_id)
        claims = corpus.page(kind="claim", topic_id=topic_id, limit=limit or total)
    index = _name_index(corpus)
    mentions_by_claim = _mention_names_many(corpus, [entity.id for entity in claims])
    caches: dict[str, _FacetCache] = {}
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    skipped = 0
    seen = 0
    for entity in claims:
        payload = entity.payload
        raw_facets = payload.get("facets")
        facets = dict(raw_facets) if isinstance(raw_facets, Mapping) else {}
        missing = sorted(PROMPT_FACET_KEYS - set(facets))
        if REQUIRED_FACETS & set(missing):
            skipped += 1
            continue
        mentions = mentions_by_claim[entity.id]
        caches[entity.id] = _FacetCache(index, mentions)
        arm, _comparator = split_condition(str(facets.get("intervention") or ""))
        claim_class = _outcome_class(facets)
        outcome_key: tuple[str, str] = (
            ("class", claim_class)
            if claim_class
            else ("text", match_form(str(facets.get("outcome") or "")))
        )
        key = (
            _facet_key(index, mentions, arm, cache=caches[entity.id]),
            outcome_key,
            str(facets.get("study_type") or ""),
        )
        paper_id = payload.get("paper_id")
        groups[key].append(
            {
                "claim_id": entity.id,
                "paper_id": paper_id if isinstance(paper_id, str) else None,
                "relation": None,
                "confidence": None,
                "valid_from": None,
                "valid_to": None,
                "facets": facets,
                "missing_facets": missing,
                "mentions": mentions,
                "citation_token": payload.get("citation_token"),
            }
        )
        seen += 1

    pairs: list[dict[str, Any]] = []
    for group in groups.values():
        for first, second in combinations(group, 2):
            if first["paper_id"] == second["paper_id"]:
                continue
            pair = _classify(
                first,
                second,
                index,
                first["mentions"],
                second["mentions"],
                a_cache=caches[first["claim_id"]],
                b_cache=caches[second["claim_id"]],
            )
            if pair["verdict"] not in _CONFLICT_VERDICTS:
                continue
            pair["papers"] = (first["paper_id"], second["paper_id"])
            pair["citations"] = (first["citation_token"], second["citation_token"])
            pairs.append(pair)
    pairs.sort(
        key=lambda pair: (
            pair["verdict"] != "contradiction",
            len(pair["axes"]),
            pair["a"],
            pair["b"],
        )
    )
    summary = {verdict: 0 for verdict in _CONFLICT_VERDICTS}
    for pair in pairs:
        summary[pair["verdict"]] += 1
    return {
        "claims": seen,
        "skipped": skipped,
        "groups": len(groups),
        "pairs": pairs,
        "summary": summary,
    }
