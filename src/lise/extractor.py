"""Three-phase seam between a verified artifact and a validated extract batch.

The model never computes character offsets: it returns a verbatim quote, and
lise resolves that quote against the exact text the model saw. Nothing in this
module calls the network; an ExtractorClient is supplied by the caller.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lise.artifacts import ArtifactStore
from lise.extract import ExtractBatch, RejectedClaim
from lise.ingest.offsets import Block, OffsetMap
from lise.kernel import LiseStore
from lise.lexicon import LocalAbbreviation, expand_abbreviations, extract_local_abbreviations
from lise.models import (
    ANALYSIS_SCOPES,
    EFFECT_DIRECTIONS,
    EXTRACTION_FACETS,
    OUTCOME_CLASSES,
    PROMPT_FACET_KEYS,
    STUDY_TYPES,
    Lineage,
    ValidationError,
    canonical_payload,
)
from lise.service import paper_text

__all__ = [
    "EXTRACTION_SYSTEM_PROMPT",
    "EXTRACTION_USER_TEMPLATE",
    "MAX_PROMPT_CHARS",
    "PROMPT_CLAIM_BUDGET",
    "PROMPT_VERSION",
    "RESPONSE_FORMAT",
    "SCHEMA_SHA256",
    "ExtractionPrompt",
    "ExtractorClient",
    "RawExtraction",
    "build_extraction_prompt",
    "compile_extract_batch",
    "resolve_quote_offsets",
]

#: The model's answer shape: one object, not a stream of loose claims.
RESPONSE_FORMAT: Mapping[str, str] = {"type": "json_object"}

_SHAPE = '{"claims": [{"text": "...", "quote": "...", "locator": "...", "facets": {...}}]}'

#: How many claims one paper may yield. A real paper reports 12-18 distinct
#: findings, not the 4-5 a sample annotation names: at a cap of 8 the same
#: prompt scored 27/35 and 23/35 on two runs, because "pick 8 of 14 without a
#: question" is a lottery. At 20 it scored 31/35 and 29/35 with no duplicate
#: spans, and the ~100 unmatched claims are findings outside the 35-label
#: sample (53 in Results, none in Methods), not noise. Selection to a short
#: list belongs to the question, not to ingest: a query-blind selector over the
#: pool measured 26/35, five below the pool. The budget stays a prompt
#: instruction, not a compile-time cut: every claim that comes back is still
#: evidence, and dropping a valid one would weaken it.
PROMPT_CLAIM_BUDGET = 20

#: The whole task fits in one system message; the user message carries the paper.
EXTRACTION_SYSTEM_PROMPT = (
    "Extract the paper's main findings as atomic claims. Return exactly one "
    "JSON object shaped like "
    + _SHAPE
    + ". Each claim has a short assertion (text), the exact sentence or passage it was "
    "read from (quote), a citable locator, and optional structured facets.\n"
    "Report at most "
    + str(PROMPT_CLAIM_BUDGET)
    + " claims. A claim is one distinct empirical finding the paper reports: a "
    "quantitative measurement, a cohort incidence or frequency, or a specific "
    "mechanism or qualitative finding, including a reported null. Quote the sentence "
    "the authors use to state it; when they state the outcome of a whole analysis in "
    'one summary sentence (for example, "taken together, these findings confirm ..."), '
    "that sentence is a claim too. If one sentence reports a panel of measurements "
    "taken together, quote that sentence once rather than splitting each item into "
    "its own claim. When the same finding appears more than once (abstract, results, "
    "discussion), quote it once, in the most complete sentence, and never as two "
    "claims. Do not use background or the paper's overall conclusion in place of "
    "results. Skip methods mechanics, statistics procedure, funding and "
    "administrative detail, and do not pad the list: prefer the findings a careful "
    "reader of this paper would quote.\n"
    "The quote must be a verbatim substring of the text: copy it character for "
    "character, with no paraphrase, ellipsis, normalization or invented offsets. "
    "You must never return character offsets.\n"
    "Every claim carries closed facets: system, intervention, outcome, "
    "outcome_class, direction and study_type are required, sample_size is optional; "
    "every facet value must be a non-empty string (for example, "
    '"sample_size": "24 rats", never a bare number). '
    "Use only these keys: "
    + ", ".join(sorted(PROMPT_FACET_KEYS))
    + ". A finding you cannot place in all required facets is not a claim: "
    "leave it out rather than invent a value, because the comparison matrix "
    "cannot use it. Copy a facet value in the words of the text rather than "
    "rewording it. Name the actual system, not its class: the species or strain "
    'and the model or tissue ("syngeneic A/J mice implanted with CL-13 lung '
    'cancer cells", never "mice" or "tumour-implanted mouse models"), the '
    "intervention arm and its comparator, and the quantity measured. A value that "
    "would fit a different claim of the paper is too general. "
    "study_type and system describe the whole paper: repeat them "
    "on every claim they apply to. The direction facet names how the outcome moved "
    "(no_effect only when the text reports no difference, unclear when it does "
    "not say) and must be one of: "
    + ", ".join(sorted(EFFECT_DIRECTIONS))
    + ". The outcome_class facet says what kind of quantity the outcome is, from "
    "this closed list: "
    + ", ".join(sorted(OUTCOME_CLASSES))
    + ". Choose the class the claim's direction refers to when one sentence mixes "
    "endpoints. tumor_burden is how much tumour there is and where it goes: growth, "
    "volume, weight, burden, regression, spread; tumor_initiation is whether "
    "tumours arise at all: incidence, multiplicity, latency; cell_growth is the "
    "proliferation, viability or survival of cells in culture, and the "
    "proliferation markers of a tumour section (Ki67, mitotic figures); survival is "
    "how long the host or graft lived; body_weight is the host's mass; glucose and "
    "ketones are their concentrations in blood, plasma or tissue; tumor_metabolism "
    "is what the tumour consumes or exports; lipids complete the metabolic panel; "
    "insulin_sensitivity, insulin_resistance and insulin_level split the insulin "
    "axis and are preferred for new claims (insulin_homeostasis stays for older "
    "ones); immune_response covers "
    "immune cells, cytokines "
    "and their markers; gene_expression is a gene or pathway programme; "
    "protein_activity is phosphorylation, enzyme kinetics or localisation; "
    "histology is what the tissue looks like; microbiome is the gut community; "
    "cognition is performance on a cognitive or behavioural test; clinical_outcome "
    "is disease severity, response or course; adverse_event is harm; coagulation is "
    "clotting; drug_level is how much of the compound reached the tissue; "
    "imaging_quality is how well a measurement or device performed; meta_summary is "
    "heterogeneity or publication bias; other is a quantity none of these names, "
    "and the free-text outcome still says what it is. A finding is never left out "
    "because no class fits it: choose the closest class, or other. "
    "The study_type facet classifies how the data were produced: rct for a "
    "randomized controlled trial, in_vivo for whole-animal experiments, ex_vivo for "
    "isolated organ or tissue experiments, in_vitro for cell culture, observational "
    "for cohort, cross-sectional and registry analyses, case_report for "
    "single-patient reports, meta_analysis for a pooled quantitative synthesis, "
    "review for a narrative synthesis, modeling for a computational model; use one "
    "of: "
    + ", ".join(sorted(STUDY_TYPES))
    + ". The analysis_scope facet is optional: say which analysis the claim reports, "
    "from this closed list: "
    + ", ".join(sorted(ANALYSIS_SCOPES))
    + ". The timepoint facet is optional free text naming when the outcome was "
    'measured (for example "day 20", "12 weeks"); omit it when the paper does not '
    "say. Omit sample_size when the text does not state it.\n"
    "Answer with JSON only, with no prose before or after it."
)

#: The user-message template: every fixed label lives here, so editing one
#: changes PROMPT_VERSION instead of silently changing the prompt.
EXTRACTION_USER_TEMPLATE = (
    "Extract the atomic claims of this paper. The text below is verbatim.\n"
    "Title: {title}\nYear: {year}\n\nFull text:\n"
)

#: sha256 over every fixed piece of the prompt, truncated to 12 hex characters.
#: The paper text and title are per-call data, not template, so they stay out.
PROMPT_VERSION = hashlib.sha256(
    (
        EXTRACTION_SYSTEM_PROMPT
        + "\n"
        + EXTRACTION_USER_TEMPLATE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]

_SCHEMA_MATERIAL = json.dumps(
    {
        "effect_directions": sorted(EFFECT_DIRECTIONS),
        "facet_keys": sorted(PROMPT_FACET_KEYS),
        "outcome_classes": sorted(OUTCOME_CLASSES),
        "study_types": sorted(STUDY_TYPES),
    },
    sort_keys=True,
    separators=(",", ":"),
)

#: sha256 over the sorted closed vocabularies, truncated to 12 hex characters.
SCHEMA_SHA256 = hashlib.sha256(_SCHEMA_MATERIAL.encode("utf-8")).hexdigest()[:12]

#: A prompt carries the text the model actually saw; long papers get a prefix.
MAX_PROMPT_CHARS = 40_000


@dataclass(frozen=True)
class ExtractionPrompt:
    """The deterministic input to one model call, including the exact text seen."""

    paper_id: str
    artifact_sha256: str
    prompt_version: str
    schema_sha256: str
    text: str
    messages: tuple[Mapping[str, str], ...]
    response_format: Mapping[str, Any]
    truncated: bool = False
    #: Where each excerpt slice came from in the artifact: (excerpt_start,
    #: source_start, length). Empty means the excerpt is a verbatim prefix.
    segments: tuple[tuple[int, int, int], ...] = ()
    #: Locators of blocks the budget left out, so a loss is never silent.
    omitted: tuple[str, ...] = ()
    #: Short forms this article defines, (short, long), so a facet value can be
    #: expanded to the authors' own words without another model call.
    abbreviations: tuple[tuple[str, str], ...] = ()

    def source_offsets(self, start: int, end: int) -> tuple[int, int]:
        """Translate excerpt offsets to artifact offsets, refusing a gap."""
        if not self.segments:
            return start, end
        for excerpt_start, source_start, length in self.segments:
            if excerpt_start <= start and end <= excerpt_start + length:
                delta = source_start - excerpt_start
                return start + delta, end + delta
        raise ValidationError("quote crosses a gap in the excerpt")


@dataclass(frozen=True)
class RawExtraction:
    """One model response, before any claim is validated or written."""

    raw_json: str
    model: str = ""
    system_fingerprint: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached: bool = False
    response_sha256: str = ""


class ExtractorClient(Protocol):
    """A transport for one prompt; no implementation is needed in this increment."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...


def build_extraction_prompt(
    store: LiseStore,
    paper_id: str,
    *,
    artifact_store: ArtifactStore | None,
    max_chars: int = MAX_PROMPT_CHARS,
) -> ExtractionPrompt:
    """Build the prompt for one non-retracted paper with a verified artifact.

    The prompt carries the exact normalized text the model will see, so a quote
    returned by the model can be resolved to offsets without re-reading the
    artifact. Long papers are truncated to a prefix, at a line boundary when
    that keeps most of the budget, and the flag says so.
    """
    paper = store.corpus().get(paper_id)
    if paper is None:
        raise ValidationError(f"unknown paper {paper_id!r}")
    if paper.kind != "paper":
        raise ValidationError(f"record {paper_id!r} is not a paper")
    if paper.payload.get("is_retracted"):
        raise ValidationError(f"paper {paper_id!r} is retracted")

    text = paper_text(store, paper, artifact_store=artifact_store)
    if text is None:
        raise ValidationError(
            f"paper {paper_id!r} has no artifact: an unverifiable quote is not provenance"
        )
    sha = str(paper.payload["artifact_sha256"])
    abbreviations = tuple(
        sorted((item.short, item.long) for item in extract_local_abbreviations(text).values())
    )

    truncated = len(text) > max_chars
    segments: tuple[tuple[int, int, int], ...] = ()
    omitted: tuple[str, ...] = ()
    excerpt = text
    if truncated:
        selected = _select_excerpt(paper, text, artifact_store, max_chars)
        if selected is None:
            excerpt = text[:max_chars]
            boundary = excerpt.rfind("\n")
            if boundary >= int(max_chars * 0.8):
                excerpt = excerpt[:boundary]
        else:
            excerpt, segments, omitted = selected

    title = str(paper.payload.get("title") or "")
    year = str(paper.payload.get("year") or "")
    # Replace, not format: the paper text may contain braces.
    user_message = (
        EXTRACTION_USER_TEMPLATE.replace("{year}", year).replace("{title}", title) + excerpt
    )
    return ExtractionPrompt(
        paper_id=paper_id,
        artifact_sha256=sha,
        prompt_version=PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=excerpt,
        messages=(
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ),
        response_format=dict(RESPONSE_FORMAT),
        truncated=truncated,
        segments=segments,
        omitted=omitted,
        abbreviations=abbreviations,
    )


#: Sections whose loss damages the answer most: a paper without its results
#: is not a partial reading, it is a wrong one.
_RESULT_SLUGS = frozenset(
    {"results", "result", "discussion", "conclusion", "conclusions", "findings"}
)
#: A table cell is not a sentence: it ranks below prose on purpose.
_CELL_KINDS = frozenset({"table-row"})

#: The words a section title uses when it carries the answer. A publisher that
#: numbers its sections leaves the locator blind (sec:4); the section's own title
#: block is the only place its name survives, and dropping prose while keeping
#: tables is exactly the failure this recognises.
_RESULT_TITLE_WORDS = frozenset(
    {"result", "results", "discussion", "conclusion", "conclusions", "finding", "findings"}
)


def _section_titles(blocks: Sequence[Block], text: str) -> dict[str, str]:
    """Map every section path to its lowercased title, read from the map."""
    titles: dict[str, str] = {}
    for block in blocks:
        if block.kind != "title" or not block.locator.endswith("/title"):
            continue
        titles[block.locator[: -len("/title")]] = text[block.start : block.end].strip().lower()
    return titles


def _names_a_result(title: str) -> bool:
    """Whether a section title names one of the sections whose loss hurts most."""
    return any(word in _RESULT_TITLE_WORDS for word in re.split(r"[^a-z]+", title))


def _in_named_result_section(block: Block, titles: Mapping[str, str] | None) -> bool:
    """Whether the block belongs to a section whose name says it has the answer."""
    parts = block.locator.split("/")
    for part in parts:
        if part.startswith("sec:") and part[4:].split("-")[0] in _RESULT_SLUGS:
            return True
    if not titles:
        return False
    # The locator answers only when the publisher named its sections; the title
    # blocks answer when it only numbered them (sec:4).
    for depth in range(1, len(parts)):
        title = titles.get("/".join(parts[:depth]))
        if title and _names_a_result(title):
            return True
    return False


def _block_rank(block: Block, titles: Mapping[str, str] | None = None) -> int:
    """Order blocks by how much their loss would damage the answer.

    0 is the title and the abstract, 1 a caption or the prose of a section whose
    name carries the answer, 2 the rest of the prose, 3 a table cell: a cell is
    not a sentence, and a wide table that reaches the budget first would drop the
    paper's argument while keeping its numbers.
    """
    if block.kind in ("title", "abstract"):
        return 0
    if block.kind in _CELL_KINDS:
        return 3
    if block.kind in ("table-caption", "fig-caption"):
        return 1
    if _in_named_result_section(block, titles):
        return 1
    return 2


def _select_excerpt(
    paper: Any,
    text: str,
    artifact_store: ArtifactStore | None,
    max_chars: int,
) -> tuple[str, tuple[tuple[int, int, int], ...], tuple[str, ...]] | None:
    """Choose whole blocks that fit the budget, keeping offsets translatable.

    A prefix cut loses whatever sits after it; this keeps the title, abstract,
    results and discussion, and records every dropped locator so the loss is
    reported instead of guessed. Returns None when no map is available, and the
    caller falls back to the historical prefix cut.
    """
    map_sha = paper.payload.get("artifact_map_sha256")
    if not map_sha or artifact_store is None:
        return None
    try:
        offset_map = OffsetMap.from_json(artifact_store.get(str(map_sha)))
    except (LookupError, ValueError):
        return None
    blocks = [
        block
        for block in offset_map.blocks
        if block.end > block.start and text[block.start : block.end].strip()
    ]
    if not blocks:
        return None

    titles = _section_titles(blocks, text)
    chosen: list[Block] = []
    used = 0
    for block in sorted(blocks, key=lambda item: (_block_rank(item, titles), item.start)):
        cost = block.end - block.start + 1
        if used + cost > max_chars:
            continue
        chosen.append(block)
        used += cost
    if not chosen:
        return None

    chosen.sort(key=lambda item: item.start)
    parts: list[str] = []
    segments: list[tuple[int, int, int]] = []
    cursor = 0
    for block in chosen:
        piece = text[block.start : block.end]
        segments.append((cursor, block.start, len(piece)))
        parts.append(piece)
        cursor += len(piece) + 1
    kept = {id(block) for block in chosen}
    omitted = tuple(block.locator for block in blocks if id(block) not in kept)
    return "\n".join(parts), tuple(segments), omitted


def resolve_quote_offsets(text: str, quote: str) -> tuple[int, int]:
    """Find the first exact occurrence of a stripped quote in the text."""
    stripped = quote.strip()
    if not stripped:
        raise ValidationError("a claim needs a non-empty quote")
    start = text.find(stripped)
    if start < 0:
        raise ValidationError(f"quote not found in the paper text: {stripped[:40]!r}")
    return start, start + len(stripped)


_CLAIM_KEYS = frozenset({"text", "quote", "locator", "facets"})
#: The model returns claims only: an LLM entity pass is a later decision, and a
#: free-form entity body could smuggle a lineage past the run manifest.
_RESPONSE_KEYS = frozenset({"claims"})


def _required(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    return value.strip()


def _compile_claim(item: object, prompt: ExtractionPrompt) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise ValidationError("claim must be an object")
    unknown = set(item) - _CLAIM_KEYS
    if unknown:
        raise ValidationError(f"unknown claim key(s) {', '.join(sorted(unknown))}")
    text = _required(item.get("text"), "text")
    raw_quote = _required(item.get("quote"), "quote")
    locator = _required(item.get("locator"), "locator")
    start, end = resolve_quote_offsets(prompt.text, raw_quote)
    start, end = prompt.source_offsets(start, end)
    quote = raw_quote.strip()
    body = {
        "text": text,
        "paper_id": prompt.paper_id,
        "locator": locator,
        "quote": quote,
        "quote_offsets": [start, end],
        "facets": item.get("facets"),
    }
    claim = canonical_payload("claim", body)
    missing = sorted(EXTRACTION_FACETS - set(claim.get("facets") or {}))
    if missing:
        raise ValidationError("a claim needs the extraction facets; missing: " + ", ".join(missing))
    return claim


def _expand_local_terms(
    payload: dict[str, Any], abbreviations: Sequence[tuple[str, str]]
) -> dict[str, Any]:
    """Expand the article's own short forms in facet values, then re-validate.

    Only facets are rewritten: the quote and its offsets are the evidence and
    must stay byte-identical. The expansion is the authors' definition from the
    same article, never an external dictionary, and a no-op leaves the payload
    untouched so receipts keep the model's exact values.
    """
    if not abbreviations:
        return payload
    facets = payload.get("facets")
    if not isinstance(facets, Mapping):
        return payload
    catalog = {
        short: LocalAbbreviation(short=short, long=long, offsets=(0, 0))
        for short, long in abbreviations
    }
    expanded = {key: expand_abbreviations(str(value), catalog) for key, value in facets.items()}
    if expanded == dict(facets):
        return payload
    return canonical_payload("claim", {**payload, "facets": expanded})


def compile_extract_batch(
    prompt: ExtractionPrompt,
    raw: RawExtraction,
    *,
    session_id: str,
    topic_id: str | None = None,
    run_id: str | None = None,
    lineage: Lineage | None = None,
    salvage: bool = True,
) -> ExtractBatch:
    """Turn one model response into a validated batch.

    Offsets are computed here, never trusted from the model. A bad claim keeps
    nothing of its own: by default the valid claims are kept and every refusal
    is recorded in `ExtractBatch.rejected` with its original index, because one
    paraphrased quote must not erase a paper's verified claims (it did erase
    three of eight papers on the first real run). `salvage=False` is the
    all-or-nothing mode, and it is opt-in so the lossy mode has to be asked for.
    """
    try:
        data = json.loads(raw.raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"model response is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("model response must be a JSON object")
    unknown = set(data) - _RESPONSE_KEYS
    if unknown:
        raise ValidationError(f"unknown response key(s) {', '.join(sorted(unknown))}")

    raw_claims = data.get("claims", [])
    if not isinstance(raw_claims, (list, tuple)):
        raise ValidationError("claims must be a list")
    claims: list[dict[str, Any]] = []
    rejected: list[RejectedClaim] = []
    for index, item in enumerate(raw_claims):
        try:
            claims.append(_expand_local_terms(_compile_claim(item, prompt), prompt.abbreviations))
        except ValidationError as exc:
            if not salvage:
                raise ValidationError(f"claim[{index}]: {exc}") from exc
            rejected.append(RejectedClaim(index=index, reason=str(exc)))

    return ExtractBatch(
        session_id=session_id,
        claims=tuple(claims),
        entities=(),
        mentions=(),
        topic_id=topic_id,
        run_id=run_id,
        lineage=lineage,
        rejected=tuple(rejected),
    )
