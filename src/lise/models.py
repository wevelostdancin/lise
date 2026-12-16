"""Typed corpus entities and their provenance rules.

The corpus is the research memory of a topic: papers, the claims read out of
them, the methods they document and the hypotheses built on top. Each entity is
a small typed JSON payload; anything bulky (PDFs, full texts, dumps) is an
artifact on disk and only a path plus a digest enters the corpus.

Rules enforced here, and in lise.service:

* a paper names at least one identifier (pmid, pmcid, doi, openalex_id,
  arxiv, local) -- a paper nobody can look up is not evidence;
* a claim names the paper, the locator and the exact quote, with the character
  offsets of that quote in the source, and carries a citation token;
* a method names the paper and the locator that documents it;
* the payload stays within MAX_PAYLOAD_BYTES -- the database holds metadata,
  never bulk data.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Literal, cast

__all__ = [
    "ALLOWED_USE",
    "ANALYSIS_SCOPES",
    "CERTAINTY_LEVELS",
    "CERTAINTY_REASONS",
    "DIRECTIONAL_EVIDENCE_RELATIONS",
    "EFFECT_DIRECTIONS",
    "ENTITY_MODELS",
    "ENTITY_TYPES",
    "EVIDENCE_RELATIONS",
    "EVIDENCE_TIERS",
    "EXTRACTION_FACETS",
    "FACET_KEYS",
    "FEEDBACK_VERDICTS",
    "HYPOTHESIS_STATUSES",
    "IDENTIFIER_FIELDS",
    "IDENTIFIER_SCHEMES",
    "LINEAGE_FIELDS",
    "LOCAL_ID_PATTERN",
    "MAX_ABSTRACT_CHARS",
    "MAX_CURIE_CHARS",
    "MAX_ENTITY_ALIASES",
    "MAX_ENTITY_NAME_CHARS",
    "MAX_ENTITY_SOURCE_CHARS",
    "MAX_FACET_CHARS",
    "MAX_FEEDBACK_NOTE_CHARS",
    "MAX_PAYLOAD_BYTES",
    "MAX_QUOTE_CHARS",
    "OUTCOME_CLASSES",
    "OUTCOME_POLARITY",
    "RESOLVE_METHODS",
    "SOURCE_KINDS",
    "STUDY_TYPES",
    "Claim",
    "CorpusEntity",
    "EntityKind",
    "EntityNode",
    "Feedback",
    "Hypothesis",
    "Lineage",
    "Method",
    "Paper",
    "StudyContext",
    "ValidationError",
    "canonical_entity_names",
    "canonical_identifiers",
    "canonical_payload",
    "citation_token",
    "effect_of",
    "identity_key",
    "normalize_curie",
    "normalize_entity_name",
    "normalize_identifier",
    "payload_size",
    "published_day",
]

EntityKind = Literal["paper", "claim", "method", "hypothesis", "entity", "context"]

#: Upper bound on the JSON payload of one entity (bytes, UTF-8).
MAX_PAYLOAD_BYTES = 4 * 1024

#: A quote is a sentence or a paragraph, not a section: the budget stays small.
MAX_QUOTE_CHARS = 2000

#: An abstract is stored for retrieval, not for full-text search of the article.
MAX_ABSTRACT_CHARS = 3000

#: The closed set of verdicts a researcher can record against a claim.
FEEDBACK_VERDICTS: tuple[str, ...] = ("wrong", "quote_mismatch", "ok")

#: A feedback note explains a verdict; it is not a place to store another article.
MAX_FEEDBACK_NOTE_CHARS = 2000

#: Structured context of a claim: what was done, in what system, with what result.
#: The Contradiction & Scope Resolver and the blind facet judge read these, so
#: the keys are closed and the two vocabularies are enforced.
FACET_KEYS = frozenset(
    {
        "system",
        "intervention",
        "outcome",
        "outcome_class",
        "direction",
        "study_type",
        "sample_size",
        "analysis_scope",
        "timepoint",
        "dosage",
    }
)

#: The closed vocabulary of analysis_scope. "unspecified" is the honest value
#: for a claim written before the field existed, not a claim about the analysis.
ANALYSIS_SCOPES = frozenset({"primary", "subgroup", "sensitivity", "secondary", "unspecified"})

#: The facets the contradiction matrix must have before it can compare a claim.
#: sample_size is deliberately absent: it changes power, not the conditions of
#: the effect. These five are required at the extraction seam, so a new claim
#: cannot be written without the context the matrix needs.
REQUIRED_FACETS = frozenset({"system", "intervention", "outcome", "direction", "study_type"})

#: How the outcome is measured, from a closed list, because the free text does
#: not hold still: "tumor growth", "tumor weight", "tumour bioluminescence" and
#: "overall tumor burden" are one kind of endpoint in four wordings, and the
#: novelty cluster cannot find the prior art of a finding it cannot group. The
#: class is the coarser, comparable kind; the free-text outcome stays next to it
#: so a reader keeps the authors' words. "other" is an honest escape hatch: the
#: cluster then falls back to the free text instead of lumping unlike endpoints.
OUTCOME_CLASSES = frozenset(
    {
        #: How much tumour there is and where it goes: growth, volume, weight,
        #: burden, regression, spread.
        "tumor_burden",
        #: Whether tumours arise at all: incidence, multiplicity, latency. Kept
        #: apart from burden because an intervention can stop initiation without
        #: slowing growth, and one class for both reads as a contradiction.
        "tumor_initiation",
        #: Proliferation, viability or survival of cells, including the
        #: proliferation markers (Ki67, mitotic figures) of a tumour section:
        #: a cell's growth is not the tumour's.
        "cell_growth",
        #: How long the host (or a graft) lived.
        "survival",
        #: Body mass of the host, including fat and organ weight.
        "body_weight",
        #: Glucose in blood or medium.
        "glucose",
        #: Ketone bodies in blood, plasma or tissue.
        "ketones",
        #: What the tumour consumes, exports or burns: ketone utilisation,
        #: lactate, intratumoral metabolites.
        "tumor_metabolism",
        #: Lipids and lipoproteins in blood.
        "lipids",
        #: Legacy axis for claims written before the split: levels, resistance
        #: and sensitivity in one class. New claims use the three classes below,
        #: because a level and a sensitivity are different endpoints and the
        #: axis class made an increase in one look opposite to an increase in
        #: the other.
        "insulin_homeostasis",
        #: How well insulin lowers glucose: sensitivity up is better.
        "insulin_sensitivity",
        #: Resistance to insulin: higher is worse.
        "insulin_resistance",
        #: Insulin concentration in blood: higher is worse (hyperinsulinaemia).
        "insulin_level",
        #: Cells, populations, cytokines and markers of the immune response.
        "immune_response",
        #: Expression of a gene or a pathway programme (mRNA, protein level).
        "gene_expression",
        #: Activity of a protein: phosphorylation, enzyme kinetics, localisation.
        "protein_activity",
        #: What the tissue looks like: morphology, density, invasion, damage.
        "histology",
        #: Composition or richness of the gut microbial community.
        "microbiome",
        #: Cognitive or behavioural performance.
        "cognition",
        #: Legacy axis for the clinical panel, kept for claims written before the
        #: split: severity, response and course in one class.
        "clinical_outcome",
        #: How severe the symptoms are: higher is worse.
        "symptom_severity",
        #: Whether the patient responded: higher is better.
        "treatment_response",
        #: Harm: adverse events, toxicity, bleeding.
        "adverse_event",
        #: Clotting: platelets, coagulation factors, thrombosis.
        "coagulation",
        #: Concentration of the compound under study where it acts (dose that
        #: reached the tumour), not its effect.
        "drug_level",
        #: How well a measurement, device or image performed.
        "imaging_quality",
        #: A meta-analytic summary: heterogeneity, publication bias.
        "meta_summary",
        #: A quantity the list does not name; the free text carries it.
        "other",
    }
)

#: Which end of each outcome class is the good one. A class on the "axis" has
#: no inherent good direction: its raw direction is comparable only within itself.
OUTCOME_POLARITY: dict[str, str] = {
    **dict.fromkeys(OUTCOME_CLASSES, "axis"),
    **dict.fromkeys({"survival", "cognition", "imaging_quality"}, "higher_better"),
    **dict.fromkeys(
        {"tumor_burden", "tumor_initiation", "adverse_event", "glucose"}, "higher_worse"
    ),
    "insulin_sensitivity": "higher_better",
    "insulin_resistance": "higher_worse",
    "insulin_level": "higher_worse",
    "symptom_severity": "higher_worse",
    "treatment_response": "higher_better",
}

#: What the extraction seam requires of a new claim: the matrix's five facets
#: plus the closed outcome class the novelty cluster groups on. Kept apart from
#: REQUIRED_FACETS because the matrix compares claims by free text, and a claim
#: written before the class existed must still be comparable there.
EXTRACTION_FACETS = REQUIRED_FACETS | {"outcome_class"}

#: The facets the extractor prompt asks the model for. "dosage" is accepted by
#: the compiler and used by the resolver, but the prompt does not ask for it
#: yet: asking would change the prompt text and its version, which needs a live
#: model gate (Contour B) of its own. Keeping the two sets apart is what lets
#: the substrate grow without silently changing what the model is told.
PROMPT_FACET_KEYS = FACET_KEYS - {"dosage"}

#: How the outcome moved. "unclear" is honest, not a synonym for "no_effect".
EFFECT_DIRECTIONS = frozenset({"increase", "decrease", "no_effect", "mixed", "unclear"})

#: Which layer of the article a claim was read from. The layer is part of the
#: claim's honesty: an abstract sentence is weaker evidence than a results
#: paragraph, and a table cell is neither. Never silently upgraded.
EVIDENCE_TIERS = frozenset({"full_text", "table", "supplement", "abstract"})

#: What kind of study produced the claim. Lab data is out of scope by design.
STUDY_TYPES = frozenset(
    {
        "rct",
        "in_vivo",
        "in_vitro",
        "ex_vivo",
        "observational",
        "case_report",
        "meta_analysis",
        "review",
        "modeling",
    }
)

#: One facet value: a condition or a model, not a paragraph.
MAX_FACET_CHARS = 200

#: The stated effect with its CI and p-value: a sentence, not a table.
MAX_EFFECT_METRIC_CHARS = 400

#: Where a paper record came from. "manual" is a hand-entered record.
SOURCE_KINDS = frozenset(
    {
        "pubmed",
        "europepmc",
        "pmc",
        "openalex",
        "crossref",
        "biorxiv",
        "medrxiv",
        "unpaywall",
        "arxiv",
        "manual",
        "local_file",
    }
)

#: What the source license allows. "unknown" is honest, not permissive.
ALLOWED_USE = frozenset({"open", "non_commercial", "unknown"})

#: Statuses a hypothesis can carry. blocked is a question for a human, not a
#: verdict: it waits with a reason instead of concluding.
HYPOTHESIS_STATUSES = frozenset({"open", "supported", "refuted", "blocked"})

#: How a piece of evidence bears on a hypothesis. refines and context are
#: real roles, but they do not take a side: verdicts must ignore them.
DIRECTIONAL_EVIDENCE_RELATIONS = frozenset({"supports", "refutes", "neutral"})
EVIDENCE_RELATIONS = DIRECTIONAL_EVIDENCE_RELATIONS | frozenset({"refines", "context"})

#: GRADE-lite: certainty can only be downgraded from high, and every
#: downgrade names at least one closed-vocabulary reason.
CERTAINTY_LEVELS = ("high", "moderate", "low", "very_low")
CERTAINTY_REASONS = frozenset(
    {
        "risk_of_bias",
        "inconsistency",
        "indirectness",
        "imprecision",
        "publication_bias",
    }
)

#: The closed vocabulary of named entity kinds.
ENTITY_TYPES: frozenset[str] = frozenset(
    {
        "gene",
        "protein",
        "chemical",
        "disease",
        "phenotype",
        "pathway",
        "cell_type",
        "anatomy",
        "organism",
        "dataset",
        "concept",
    }
)

#: How an entity name was resolved to a node: by CURIE, label, alias, a facet
#: value, or by hand.
RESOLVE_METHODS: frozenset[str] = frozenset({"curie", "label", "alias", "facet", "manual"})

#: One entity name is a label, not a paragraph.
MAX_ENTITY_NAME_CHARS = 200

#: Aliases are a cheap index, not an unbounded list of spellings.
MAX_ENTITY_ALIASES = 16

#: A CURIE is short: a prefix and a local reference.
MAX_CURIE_CHARS = 128

#: Where an entity record came from, e.g. "manual" or an adapter name.
MAX_ENTITY_SOURCE_CHARS = 200


class ValidationError(ValueError):
    """An entity would lose its provenance or exceed the payload budget."""


#: The external identifiers a paper may carry, in dedupe priority order.
IDENTIFIER_SCHEMES: tuple[str, ...] = ("pmid", "pmcid", "doi", "openalex_id", "arxiv", "local")

#: Payload field that carries each identifier scheme; most match their scheme.
IDENTIFIER_FIELDS: dict[str, str] = {"arxiv": "arxiv_id", "local": "local_id"}

#: The fields of a lineage record: who produced an entity and from what.
LINEAGE_FIELDS: tuple[str, ...] = ("agent", "model", "prompt_version", "tool", "query", "run_id")

_HEX = frozenset("0123456789abcdef")
_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)
_OPENALEX_PREFIXES = ("https://openalex.org/", "http://openalex.org/", "openalex:")
_ARXIV_PREFIXES = (
    "arxiv:",
    "https://arxiv.org/abs/",
    "http://arxiv.org/abs/",
    "arxiv.org/abs/",
)

#: A hand-supplied local id is a short, lowercase slug. Shared with the ingest
#: records module so the CLI, SourceId and canonical_payload agree on its shape.
LOCAL_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


@dataclass(frozen=True)
class Lineage:
    """Who produced an entity, with which model, prompt, tool and query.

    Lineage is what makes a corpus row auditable months later: a claim without
    it is evidence of nothing but a model opinion. Empty fields are dropped
    from the stored payload, so an empty lineage costs no bytes.
    """

    agent: str = ""
    model: str = ""
    prompt_version: str = ""
    tool: str = ""
    query: str = ""
    run_id: str = ""


@dataclass(frozen=True)
class Feedback:
    """One append-only researcher verdict on a claim.

    The row is an audit record: a later verdict adds a new id instead of
    changing this one, so the history of a claim stays inspectable.
    """

    id: str
    claim_id: str
    verdict: str
    note: str | None
    run_id: str | None
    created_at: str

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON shape served by the feedback API and the pack."""
        return {
            "id": self.id,
            "claim_id": self.claim_id,
            "verdict": self.verdict,
            "note": self.note,
            "run_id": self.run_id,
            "created_at": self.created_at,
        }


def normalize_identifier(scheme: str, value: str) -> str | None:
    """Normalise one external identifier to its canonical spelling.

    DOIs are case-insensitive and often arrive as URLs; PMC ids arrive with or
    without the PMC prefix; OpenAlex ids arrive as URLs or bare work ids. Two
    records of the same paper must produce the same key, or dedupe fails.
    """
    text = value.strip()
    if not text:
        return None
    lowered = text.lower()
    if scheme == "doi":
        for prefix in _DOI_PREFIXES:
            if lowered.startswith(prefix):
                text = text[len(prefix) :]
                break
        return text.strip().lower() or None
    if scheme == "pmid":
        for prefix in ("pmid:", "pmid "):
            if lowered.startswith(prefix):
                return text[len(prefix) :].strip() or None
        if "/" in text:
            # PubMed URLs are common in OpenAlex and EPMC payloads; the id is
            # the last path segment, and a URL must not become an identity key.
            return text.rstrip("/").rsplit("/", 1)[-1].strip() or None
        return text
    if scheme == "pmcid":
        if "/" in text:
            text = text.rstrip("/").rsplit("/", 1)[-1].strip()
        upper = text.upper()
        return upper if upper.startswith("PMC") else f"PMC{upper}"
    if scheme == "openalex_id":
        for prefix in _OPENALEX_PREFIXES:
            if lowered.startswith(prefix):
                return text[len(prefix) :].strip().upper() or None
        return text.upper()
    if scheme == "arxiv":
        for prefix in _ARXIV_PREFIXES:
            if lowered.startswith(prefix):
                text = text[len(prefix) :]
                break
        text = text.strip()
        base, separator, version = text.rpartition("v")
        if separator and base and version.isdigit():
            text = base
        return text.lower() or None
    if scheme == "local":
        return (text[6:] if lowered.startswith("local:") else text).strip().lower() or None
    return text


def normalize_entity_name(value: str) -> str:
    """Fold a name for matching, keeping internal punctuation intact.

    NFKC first, so compatibility forms (full-width letters, NBSP) collapse into
    their ordinary spellings; then whitespace is collapsed and case folded.
    "IL-6" and "IL6" stay different names on purpose.
    """
    if not isinstance(value, str):
        raise ValidationError("entity name must be a string")
    text = " ".join(unicodedata.normalize("NFKC", value).split()).casefold().strip()
    if not text:
        raise ValidationError("entity name must be a non-empty string")
    return text


def normalize_curie(value: str) -> str:
    """Normalise a CURIE: uppercase prefix, original local reference.

    Identifiers.org URLs and a repeated prefix are accepted, so the same
    identifier always produces the same identity key.
    """
    if not isinstance(value, str):
        raise ValidationError("curie must be a string")
    text = unicodedata.normalize("NFKC", value).strip()
    prefix_url = "https://identifiers.org/"
    if text.lower().startswith(prefix_url):
        text = text[len(prefix_url) :]
    prefix, separator, reference = text.partition(":")
    prefix = prefix.strip().upper()
    reference = reference.strip()
    if not separator or not prefix or not reference:
        raise ValidationError(f"curie {value!r} must be PREFIX:REF")
    while reference.upper().startswith(f"{prefix}:"):
        reference = reference[len(prefix) + 1 :].strip()
    if not reference:
        raise ValidationError(f"curie {value!r} must be PREFIX:REF")
    curie = f"{prefix}:{reference}"
    if len(curie) > MAX_CURIE_CHARS:
        raise ValidationError(f"curie is {len(curie)} characters; the limit is {MAX_CURIE_CHARS}")
    return curie


def canonical_identifiers(payload: Mapping[str, Any]) -> dict[str, str]:
    """The normalised identifiers of a paper payload, in dedupe priority order."""
    identifiers: dict[str, str] = {}
    for scheme in IDENTIFIER_SCHEMES:
        value = payload.get(IDENTIFIER_FIELDS.get(scheme, scheme))
        if isinstance(value, str):
            normalized = normalize_identifier(scheme, value)
            if normalized:
                identifiers[scheme] = normalized
    return identifiers


def canonical_entity_names(payload: Mapping[str, Any]) -> tuple[str, ...]:
    """The normalised label and aliases, label first, duplicates removed."""
    names: list[str] = []
    raw = (payload.get("label"), *(payload.get("aliases") or ()))
    for value in raw:
        name = normalize_entity_name(value)
        if name not in names:
            names.append(name)
    return tuple(names)


def _claim_fingerprint(text: str) -> str:
    """A stable fingerprint of the assertion, not of the text it was read from.

    One sentence often carries two facts; two agents may read the same span and
    state different claims. The span identifies the quote, the fingerprint
    identifies the assertion, and both are needed to tell them apart.
    """
    normalized = " ".join(text.split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def identity_key(kind: str, payload: Mapping[str, Any]) -> str | None:
    """The key that decides whether two entities are the same knowledge.

    Papers collide on their best external identifier, claims on the deterministic
    citation token. Methods and hypotheses have no natural key: two hypotheses
    are never assumed to be the same hypothesis.
    """
    if kind == "paper":
        for scheme, value in canonical_identifiers(payload).items():
            return f"paper:{scheme}:{value}"
        return None
    if kind == "claim":
        token = payload.get("citation_token")
        text = payload.get("text")
        if isinstance(token, str) and token and isinstance(text, str):
            return f"claim:{token}:{_claim_fingerprint(text)}"
    if kind == "entity":
        curie = payload.get("curie")
        entity_type = payload.get("type")
        if (
            isinstance(curie, str)
            and curie.strip()
            and isinstance(entity_type, str)
            and entity_type.strip()
        ):
            return f"entity:{entity_type.strip().casefold()}:{normalize_curie(curie)}"
    return None


def _facets(value: object) -> dict[str, str] | None:
    """Validate the structured context of a claim against its closed vocabulary."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValidationError("facets must be a mapping of facet keys")
    clean: dict[str, str] = {}
    for key, item in value.items():
        if key not in FACET_KEYS:
            raise ValidationError(f"unknown facet {key!r}: expected one of {sorted(FACET_KEYS)}")
        if item is None:
            continue
        if not isinstance(item, str):
            raise ValidationError("facet values must be strings")
        text = item.strip()
        if not text:
            continue
        if key in {"direction", "study_type", "outcome_class", "analysis_scope"}:
            text = text.lower()
        if len(text) > MAX_FACET_CHARS:
            raise ValidationError(
                f"facet {key!r} is {len(text)} characters; the limit is {MAX_FACET_CHARS}"
            )
        clean[key] = text
    if "direction" in clean and clean["direction"] not in EFFECT_DIRECTIONS:
        raise ValidationError(
            f"unknown direction {clean['direction']!r}: expected one of {sorted(EFFECT_DIRECTIONS)}"
        )
    if "study_type" in clean and clean["study_type"] not in STUDY_TYPES:
        raise ValidationError(
            f"unknown study_type {clean['study_type']!r}: expected one of {sorted(STUDY_TYPES)}"
        )
    if "outcome_class" in clean and clean["outcome_class"] not in OUTCOME_CLASSES:
        raise ValidationError(
            "unknown outcome_class"
            f" {clean['outcome_class']!r}: expected one of {sorted(OUTCOME_CLASSES)}"
        )
    if "analysis_scope" in clean and clean["analysis_scope"] not in ANALYSIS_SCOPES:
        raise ValidationError(
            "unknown analysis_scope"
            f" {clean['analysis_scope']!r}: expected one of {sorted(ANALYSIS_SCOPES)}"
        )
    return clean or None


def effect_of(facets: Mapping[str, Any]) -> str | None:
    """Fold direction and outcome polarity into better | worse | none, or None."""
    direction = facets.get("direction")
    if direction == "no_effect":
        return "none"
    if direction not in ("increase", "decrease"):
        return None
    polarity = OUTCOME_POLARITY.get(str(facets.get("outcome_class") or ""))
    if polarity not in ("higher_better", "higher_worse"):
        return None
    good = "increase" if polarity == "higher_better" else "decrease"
    return "better" if direction == good else "worse"


def _lineage(value: object) -> dict[str, str] | None:
    """Validate a lineage record and drop its empty fields."""
    if value is None:
        return None
    if isinstance(value, Lineage):
        value = asdict(value)
    if not isinstance(value, Mapping):
        raise ValidationError("lineage must be a mapping of lineage fields")
    clean: dict[str, str] = {}
    for key, item in value.items():
        if key not in LINEAGE_FIELDS:
            raise ValidationError(
                f"unknown lineage field {key!r}: expected one of {LINEAGE_FIELDS}"
            )
        if item is None:
            continue
        if not isinstance(item, str):
            raise ValidationError("lineage values must be strings")
        text = item.strip()
        if text:
            clean[key] = text
    return clean or None


@dataclass(frozen=True)
class Paper:
    """A publication, with the identifiers and the freshness of its record."""

    title: str
    authors: tuple[str, ...]
    year: int
    abstract: str = ""
    pmid: str | None = None
    pmcid: str | None = None
    doi: str | None = None
    openalex_id: str | None = None
    #: Adapter that produced the record; "manual" for a hand-entered one.
    source: str = "manual"
    #: When the record was fetched, ISO-8601 UTC.
    retrieved_at: str = ""
    #: When the article was published, ISO-8601 date (may differ from year).
    published_at: str = ""
    #: The license as the source stated it (SPDX id, "cc-by-nc-4.0", ...).
    license: str = ""
    #: What that license allows; "unknown" is not a synonym for open.
    allowed_use: str = "unknown"
    is_retracted: bool = False
    #: When retraction was last checked. Required once is_retracted is set.
    retraction_checked_at: str | None = None
    #: sha256 of the normalised full text every quote of this paper is checked against.
    artifact_sha256: str | None = None
    #: Where that text lives; resolved by the artifact store, not by the corpus.
    artifact_uri: str = ""
    #: Who attached this record: agent, model, prompt version, tool, query, run.
    lineage: Lineage | None = None
    #: arXiv id for preprints that have no DOI yet; the last identity fallback.
    arxiv_id: str | None = None
    #: Hand-supplied identity for an article with no DOI/PMID; last dedupe fallback.
    local_id: str | None = None
    #: Digest of the offset map that translates artifact offsets back to the raw
    #: source (JATS bytes, PDF text). It needs the artifact it describes.
    artifact_map_sha256: str | None = None


@dataclass(frozen=True)
class Claim:
    """One factual sentence read out of a paper at a citable locator."""

    text: str
    paper_id: str
    locator: str
    #: The quote verbatim, as it appears in the source.
    quote: str
    #: Character offsets (start, end) of that quote in the source text; the
    #: length must equal len(quote), so a quote cannot drift from its span.
    quote_offsets: tuple[int, int]
    #: What the model prints instead of a DOI: resolved by the renderer, so a
    #: hallucinated identifier cannot survive into a report.
    citation_token: str = ""
    #: Who read this claim out of the paper, with which model and prompt.
    lineage: Lineage | None = None
    #: Structured context: system, intervention, outcome, direction, study_type,
    #: sample_size. Optional annotation: omit a facet the text does not state
    #: rather than guess it, because a guessed facet is noise for the delta
    #: engine, not evidence.
    facets: dict[str, str] | None = None
    #: The experiment this result belongs to (a StudyContext id), when the
    #: reader linked the claim to the methods rather than to its own sentence.
    context_id: str | None = None
    #: Which layer of the article the quote came from; defaults to the strongest.
    evidence_tier: str = "full_text"
    #: The quantitative effect as the authors state it ("-48% volume, 95% CI
    #: -61..-32, p=0.003"), kept verbatim: the direction facet loses the size.
    effect_metric: str = ""


@dataclass(frozen=True)
class StudyContext:
    """The experiment a result belongs to, quoted from its own sentence.

    A results sentence says what happened; the line of mice, the diet, the
    comparator and the dosage live three pages earlier in Methods.  Keeping them
    in one record with their own verbatim quote lets a strict quote-only judge
    check the result against its sentence and the conditions against Methods,
    instead of failing a valid claim because the context is not in the quote.
    """

    paper_id: str
    #: Stable name of the arm inside the article ("arm_kd_aj_mice").
    name: str
    #: The biological system: species, strain, cell line, cohort.
    system: str
    #: The design of the experiment, from the domain pack vocabulary.
    study_type: str
    #: What was done to the system.
    intervention: str
    locator: str
    quote: str
    quote_offsets: tuple[int, int]
    comparator: str = ""
    dosage_regime: str = ""
    assay_method: str = ""
    sample_size: str = ""
    #: Methodological caveats the authors state: antibody artefacts, vehicle
    #: effects, non-physiological concentrations. Evidence, not advice.
    pitfalls: tuple[str, ...] = ()
    lineage: Lineage | None = None


@dataclass(frozen=True)
class Method:
    """A method or protocol and the paper that documents it."""

    description: str
    paper_id: str
    locator: str
    #: Who recorded this method, with which model and prompt.
    lineage: Lineage | None = None


@dataclass(frozen=True)
class Hypothesis:
    """A hypothesis and the version of its status."""

    text: str
    status: str = "open"
    #: Append-only history: every status change is a new version, never an edit.
    version: int = 1
    #: One line saying what decided this version.
    note: str | None = None
    #: Why the hypothesis is blocked (only for status "blocked").
    blocked_reason: str | None = None
    #: Who opened this hypothesis, with which model and prompt.
    lineage: Lineage | None = None


@dataclass(frozen=True)
class EntityNode:
    """A named biological or research entity, resolvable across claims."""

    type: str
    label: str
    curie: str | None = None
    aliases: tuple[str, ...] = ()
    source: str = "manual"
    license: str = ""
    lineage: Lineage | None = None


#: The dataclass that types the payload of each entity kind.
ENTITY_MODELS: dict[str, type[Any]] = {
    "paper": Paper,
    "claim": Claim,
    "method": Method,
    "hypothesis": Hypothesis,
    "entity": EntityNode,
    "context": StudyContext,
}


def published_day(body: Mapping[str, Any]) -> str | None:
    """The day a payload was published (YYYY-MM-DD), or None when it has no usable date."""
    value = body.get("published_at")
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return None
    return value[:10]


def payload_size(payload: Mapping[str, Any]) -> int:
    """Size of a payload as stored: canonical JSON, UTF-8 bytes."""
    return len(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def citation_token(paper_id: str, offsets: tuple[int, int], quote: str) -> str:
    """A short, stable token for one quoted span of one paper.

    Deterministic on purpose: the same span of the same paper gets the same
    token, so a repeated quote is recognisable and a report can be re-rendered
    without the corpus. The token carries no meaning beyond identity.
    """
    material = f"{paper_id}|{offsets[0]}|{offsets[1]}|{quote}".encode()
    return "c" + hashlib.sha256(material).hexdigest()[:12]


def _text(value: object, field: str, *, limit: int | None = None) -> str:
    """A required non-blank string, optionally bounded."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    text = value.strip()
    if limit is not None and len(text) > limit:
        raise ValidationError(f"{field} is {len(text)} characters; the limit is {limit}")
    return text


def _optional_text(value: object) -> str | None:
    """An optional identifier: blank becomes None, never an empty string."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("an identifier must be a string")
    text = value.strip()
    return text or None


def _validate_paper(body: dict[str, Any]) -> dict[str, Any]:
    body["title"] = _text(body.get("title"), "title")
    authors = body.get("authors")
    if not isinstance(authors, (list, tuple)) or not authors:
        raise ValidationError("a paper needs at least one author")
    clean_authors = [_text(author, "author") for author in authors]
    for scheme in IDENTIFIER_SCHEMES:
        field = IDENTIFIER_FIELDS.get(scheme, scheme)
        raw = _optional_text(body.get(field))
        body[field] = normalize_identifier(scheme, raw) if raw is not None else None
    if not any(body[IDENTIFIER_FIELDS.get(scheme, scheme)] for scheme in IDENTIFIER_SCHEMES):
        raise ValidationError(
            "a paper needs at least one identifier (pmid, pmcid, doi, openalex_id, arxiv or local)"
        )
    local_id = body[IDENTIFIER_FIELDS["local"]]
    if local_id:
        if LOCAL_ID_PATTERN.fullmatch(local_id) is None:
            raise ValidationError(f"local_id {local_id!r} must match {LOCAL_ID_PATTERN.pattern}")
        external = any(
            body[IDENTIFIER_FIELDS.get(scheme, scheme)]
            for scheme in IDENTIFIER_SCHEMES
            if scheme != "local"
        )
        if not external and not body.get("artifact_sha256"):
            raise ValidationError("a local paper must declare the artifact digest of its text")
    year = body.get("year")
    if isinstance(year, bool) or not isinstance(year, int):
        raise ValidationError("year must be an integer")
    if not 1500 <= year <= 2100:
        raise ValidationError(f"year {year} is outside 1500..2100")
    abstract = body.get("abstract") or ""
    if not isinstance(abstract, str):
        raise ValidationError("abstract must be a string")
    if len(abstract) > MAX_ABSTRACT_CHARS:
        raise ValidationError(
            f"abstract is {len(abstract)} characters; the limit is {MAX_ABSTRACT_CHARS}"
        )
    source = body.get("source") or "manual"
    if source not in SOURCE_KINDS:
        raise ValidationError(f"unknown source {source!r}: expected one of {sorted(SOURCE_KINDS)}")
    allowed_use = body.get("allowed_use") or "unknown"
    if allowed_use not in ALLOWED_USE:
        raise ValidationError(
            f"unknown allowed_use {allowed_use!r}: expected one of {sorted(ALLOWED_USE)}"
        )
    retracted = bool(body.get("is_retracted"))
    checked = _optional_text(body.get("retraction_checked_at"))
    if retracted and not checked:
        raise ValidationError("a retracted paper needs retraction_checked_at")
    sha = _optional_text(body.get("artifact_sha256"))
    if sha is not None:
        sha = sha.lower()
        if len(sha) != 64 or any(char not in _HEX for char in sha):
            raise ValidationError("artifact_sha256 must be a sha256 hex digest (64 characters)")
    uri = str(body.get("artifact_uri") or "").strip()
    if sha is None and uri:
        raise ValidationError("artifact_uri needs artifact_sha256")
    map_sha = _optional_text(body.get("artifact_map_sha256"))
    if map_sha is not None:
        map_sha = map_sha.lower()
        if len(map_sha) != 64 or any(char not in _HEX for char in map_sha):
            raise ValidationError("artifact_map_sha256 must be a sha256 hex digest (64 characters)")
        if sha is None:
            raise ValidationError("artifact_map_sha256 needs artifact_sha256")
    return {
        **body,
        "authors": clean_authors,
        "source": source,
        "allowed_use": allowed_use,
        "abstract": abstract,
        "is_retracted": retracted,
        "retraction_checked_at": checked,
        "retrieved_at": str(body.get("retrieved_at") or ""),
        "published_at": str(body.get("published_at") or ""),
        "license": str(body.get("license") or ""),
        "artifact_sha256": sha,
        "artifact_uri": uri,
        "artifact_map_sha256": map_sha,
        "lineage": _lineage(body.get("lineage")),
    }


def _quote_span(body: dict[str, Any]) -> tuple[str, tuple[int, int]]:
    """Validate that the payload's quote is a verbatim, forward, sized span."""
    quote = body.get("quote")
    if not isinstance(quote, str) or not quote:
        raise ValidationError("a claim needs the quote it was read from")
    if len(quote) > MAX_QUOTE_CHARS:
        raise ValidationError(f"quote is {len(quote)} characters; the limit is {MAX_QUOTE_CHARS}")
    raw = body.get("quote_offsets")
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValidationError("quote_offsets must be a (start, end) pair")
    start, end = raw
    for value in (start, end):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError("quote_offsets must be integers")
    if start < 0 or end <= start:
        raise ValidationError(f"quote_offsets ({start}, {end}) are not a forward span")
    if end - start != len(quote):
        raise ValidationError(
            f"quote_offsets ({start}, {end}) span {end - start} characters, "
            f"but the quote is {len(quote)}: the quote must be verbatim"
        )
    return quote, (start, end)


def _validate_claim(body: dict[str, Any]) -> dict[str, Any]:
    body["text"] = _text(body.get("text"), "text")
    body["paper_id"] = _text(body.get("paper_id"), "paper_id")
    body["locator"] = _text(body.get("locator"), "locator")
    quote, offsets = _quote_span(body)
    tier = body.get("evidence_tier")
    if tier is None:
        tier = "full_text"
    if not isinstance(tier, str) or tier not in EVIDENCE_TIERS:
        raise ValidationError(
            f"unknown evidence_tier {tier!r}: expected one of {sorted(EVIDENCE_TIERS)}"
        )
    effect = body.get("effect_metric") or ""
    if not isinstance(effect, str):
        raise ValidationError("effect_metric must be a string")
    effect = effect.strip()
    if len(effect) > MAX_EFFECT_METRIC_CHARS:
        raise ValidationError(
            f"effect_metric is {len(effect)} characters; the limit is {MAX_EFFECT_METRIC_CHARS}"
        )
    context_id = body.get("context_id")
    if context_id is not None:
        if not isinstance(context_id, str) or not context_id.strip():
            raise ValidationError("context_id must be a non-empty string when given")
        context_id = context_id.strip()
        if len(context_id) > MAX_FACET_CHARS:
            raise ValidationError("context_id is longer than the annotation budget")
    return {
        **body,
        "quote": quote,
        "quote_offsets": list(offsets),
        "citation_token": citation_token(body["paper_id"], offsets, quote),
        "lineage": _lineage(body.get("lineage")),
        "facets": _facets(body.get("facets")),
        "evidence_tier": tier,
        "effect_metric": effect,
        "context_id": context_id,
    }


def _validate_context(body: dict[str, Any]) -> dict[str, Any]:
    for key in ("paper_id", "name", "system", "study_type", "intervention", "locator"):
        body[key] = _text(body.get(key), key)
    for key in ("paper_id", "name", "system", "study_type", "intervention", "locator"):
        if len(body[key]) > MAX_FACET_CHARS:
            raise ValidationError(f"{key} is longer than the facet budget")
    quote, offsets = _quote_span(body)
    clean: dict[str, str] = {}
    for key in ("comparator", "dosage_regime", "assay_method", "sample_size"):
        value = body.get(key) or ""
        if not isinstance(value, str):
            raise ValidationError(f"{key} must be a string")
        value = value.strip()
        if len(value) > MAX_FACET_CHARS * 2:
            raise ValidationError(f"{key} is longer than the context budget")
        clean[key] = value
    raw = body.get("pitfalls") or ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ValidationError("pitfalls must be a list of strings")
    pitfalls: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValidationError("pitfalls must be a list of strings")
        text = item.strip()
        if not text:
            continue
        if len(text) > MAX_FACET_CHARS * 2:
            raise ValidationError("a pitfall is longer than the context budget")
        pitfalls.append(text)
    return {
        **body,
        **clean,
        "quote": quote,
        "quote_offsets": list(offsets),
        "pitfalls": pitfalls,
        "lineage": _lineage(body.get("lineage")),
    }


def _validate_method(body: dict[str, Any]) -> dict[str, Any]:
    return {
        **body,
        "description": _text(body.get("description"), "description"),
        "paper_id": _text(body.get("paper_id"), "paper_id"),
        "locator": _text(body.get("locator"), "locator"),
        "lineage": _lineage(body.get("lineage")),
    }


def _validate_hypothesis(body: dict[str, Any]) -> dict[str, Any]:
    status = body.get("status") or "open"
    if status not in HYPOTHESIS_STATUSES:
        raise ValidationError(
            f"unknown hypothesis status {status!r}: expected one of {sorted(HYPOTHESIS_STATUSES)}"
        )
    version = body.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValidationError("version must be a positive integer")
    reason = _optional_text(body.get("blocked_reason"))
    if status == "blocked" and not reason:
        raise ValidationError("a blocked hypothesis needs a blocked_reason")
    if status != "blocked" and reason:
        raise ValidationError("only a blocked hypothesis carries a blocked_reason")
    note = body.get("note")
    if note is not None and not isinstance(note, str):
        raise ValidationError("note must be a string")
    return {
        **body,
        "text": _text(body.get("text"), "text"),
        "status": status,
        "version": version,
        "note": note,
        "blocked_reason": reason,
        "lineage": _lineage(body.get("lineage")),
    }


def _validate_entity(body: dict[str, Any]) -> dict[str, Any]:
    raw_type = body.get("type")
    if not isinstance(raw_type, str):
        raise ValidationError("entity type must be a string")
    entity_type = raw_type.casefold()
    if entity_type not in ENTITY_TYPES:
        raise ValidationError(
            f"unknown entity type {raw_type!r}: expected one of {sorted(ENTITY_TYPES)}"
        )
    label = _text(body.get("label"), "label", limit=MAX_ENTITY_NAME_CHARS)
    normalized_label = normalize_entity_name(label)
    raw_curie = _optional_text(body.get("curie"))
    curie = normalize_curie(raw_curie) if raw_curie is not None else None
    aliases = body.get("aliases")
    if aliases is None:
        aliases = []
    if not isinstance(aliases, (list, tuple)):
        raise ValidationError("aliases must be a list of strings")
    if len(aliases) > MAX_ENTITY_ALIASES:
        raise ValidationError(
            f"aliases has {len(aliases)} entries; the limit is {MAX_ENTITY_ALIASES}"
        )
    clean_aliases: list[str] = []
    seen = {normalized_label}
    for alias in aliases:
        raw = _text(alias, "alias", limit=MAX_ENTITY_NAME_CHARS)
        name = normalize_entity_name(raw)
        if name in seen:
            continue
        seen.add(name)
        clean_aliases.append(raw)
    source = _text(body.get("source"), "source", limit=MAX_ENTITY_SOURCE_CHARS)
    license_value = body.get("license")
    if license_value is None:
        license_value = ""
    if not isinstance(license_value, str):
        raise ValidationError("license must be a string")
    if len(license_value) > 200:
        raise ValidationError("license is 200+ characters; the limit is 200")
    return {
        **body,
        "type": entity_type,
        "label": label,
        "curie": curie,
        "aliases": clean_aliases,
        "source": source,
        "license": license_value,
        "lineage": _lineage(body.get("lineage")),
    }


_VALIDATORS = {
    "entity": _validate_entity,
    "paper": _validate_paper,
    "claim": _validate_claim,
    "method": _validate_method,
    "context": _validate_context,
    "hypothesis": _validate_hypothesis,
}


def canonical_payload(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a payload against the model and the rules of its kind.

    The single entry point of payload validation: shape (the dataclass) first,
    then the provenance rules of the kind, then the size budget. The result is
    JSON-native (lists, not tuples) and safe to store. The pseudo-kind
    "decision" has no entity shape but obeys the same canonical size budget.

    Raises:
        ValidationError: Unknown kind, a payload that does not match its model,
            a broken provenance rule, or one larger than MAX_PAYLOAD_BYTES.
    """
    if kind == "decision":
        # An audit row has no entity shape, but it obeys the same canonical
        # budget: bulk data belongs in an artifact, never in a decision.
        size = payload_size(payload)
        if size > MAX_PAYLOAD_BYTES:
            raise ValidationError(
                f"decision payload is {size} bytes; the corpus budget is {MAX_PAYLOAD_BYTES}"
                " (bulk data belongs in an artifact)"
            )
        return cast(
            "dict[str, Any]", json.loads(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        )
    model = ENTITY_MODELS.get(kind)
    if model is None:
        raise ValidationError(f"unknown corpus entity kind {kind!r}")
    try:
        entity = model(**dict(payload))
    except TypeError as exc:
        raise ValidationError(f"{kind} payload does not match its model: {exc}") from exc
    body = _VALIDATORS[kind](asdict(entity))
    size = payload_size(body)
    if size > MAX_PAYLOAD_BYTES:
        raise ValidationError(
            f"{kind} payload is {size} bytes; the corpus budget is {MAX_PAYLOAD_BYTES}"
            " (bulk data belongs in an artifact)"
        )
    return body


@dataclass(frozen=True)
class CorpusEntity:
    """One stored corpus row: typed payload plus where it came from."""

    id: str
    kind: str
    topic_id: str | None
    session_id: str | None
    created_at: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if self.kind not in ENTITY_MODELS:
            raise ValidationError(f"unknown corpus entity kind {self.kind!r}")
        size = payload_size(self.payload)
        if size > MAX_PAYLOAD_BYTES:
            raise ValidationError(
                f"{self.kind} payload is {size} bytes; the corpus budget is {MAX_PAYLOAD_BYTES}"
            )
