"""Is a claim new against earlier claims of the same condition cluster?

The corpus groups claims by the conditions they test: the arm entity of the
intervention and what the claim measures. What it measures is the closed
outcome class when the claim carries one, so "tumor growth", "tumor weight" and
"tumour bioluminescence" share a cluster instead of each holding one claim; a
claim written before the class existed, or one whose outcome the list does not
name, falls back to the outcome entity its free text mentions. A claim's prior
art is the claims of that cluster from earlier papers. This module retrieves
them, asks a model whether the finding is known, contested or novel, and
repeats the question under three variants so an unstable answer is visible.

Read-only: a novelty verdict is a question to a researcher, never an edge, and
the corpus is not touched. The caller supplies the model client; with no client
the prepared calls can be answered elsewhere and reported through the same
parser.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lise.extractor import RESPONSE_FORMAT, SCHEMA_SHA256, ExtractionPrompt, RawExtraction
from lise.kernel import LiseStore
from lise.models import OUTCOME_CLASSES, ValidationError, normalize_entity_name
from lise.resolve import classify_outcome, split_condition

__all__ = [
    "COMBINED_STATUSES",
    "NOVELTY_PROMPT_VERSION",
    "NOVELTY_SWAPPED_PROMPT",
    "NOVELTY_SYSTEM_PROMPT",
    "NOVELTY_USER_TEMPLATE",
    "PRIOR_LEVELS",
    "STATUSES",
    "NoveltyCall",
    "NoveltyClient",
    "NoveltyVerdict",
    "PriorClaim",
    "build_novelty_prompt",
    "cluster_key",
    "combine_novelty",
    "judge_novelty",
    "parse_novelty",
    "prepare_novelty",
    "prior_claims",
    "ranked_prior_claims",
    "report_novelty",
]

STATUSES = ("known", "contested", "novel")

#: How specifically an earlier claim matches the target: the same combination
#: and endpoint, the same arm and endpoint without the combination, or only the
#: broad arm-and-class key. A finer level is a stronger claim about prior art;
#: the broad level is what the original cluster could see and is kept as a
#: fallback, not as an equal.
PRIOR_LEVELS: tuple[str, ...] = ("exact", "arm_endpoint", "broad")

#: What a combined cross-model verdict can say. "unstable" is added on top of
#: the single-model vocabulary: the models disagree, or a lone "known" has no
#: second model citing the same prior. It is a statement about the evidence, not
#: a fourth kind of novelty, so it never enters a corpus status.
COMBINED_STATUSES = ("known", "contested", "novel", "unstable")

#: The one class that does not group on its own: it says the list does not name
#: the quantity, so the cluster stays on the free-text outcome.
_OTHER_OUTCOME = "other"

_SHAPE = '{"status": "known", "prior": [0], "justification": "one sentence"}'

NOVELTY_SYSTEM_PROMPT = (
    "You judge whether a research finding is new. You get one claim and a numbered "
    "list of earlier claims from the same condition cluster: the same intervention "
    "and outcome, published before the claim's paper. Return exactly one JSON object "
    "shaped like "
    + _SHAPE
    + ". status is known when at least one earlier claim reports the same finding "
    "(the same direction of effect in a comparable model), contested when an earlier "
    "claim reports the same finding with the opposite direction or the earlier claims "
    "disagree with each other, and novel when no earlier claim reports it. prior "
    "lists the indices of the earlier claims that carry the answer; it may be empty "
    "only for novel. Never invent an index or a claim. Answer with JSON only, with no "
    "prose before or after it."
)

NOVELTY_SWAPPED_PROMPT = (
    "You judge whether a research finding is new. You get one claim and a numbered "
    "list of earlier claims from the same condition cluster: the same intervention "
    "and outcome, published before the claim's paper. Which earlier claims, if any, "
    "already report this finding? Return exactly one JSON object shaped like "
    + _SHAPE
    + ". status is known when an earlier claim reports the same finding, contested "
    "when an earlier claim reports it with the opposite direction or the earlier "
    "claims disagree, and novel when none reports it. prior lists the indices that "
    "carry the answer and is empty only for novel. Never invent an index or a claim. "
    "Answer with JSON only, with no prose before or after it."
)

NOVELTY_USER_TEMPLATE = "Claim: {claim}\nEarlier claims:\n"

NOVELTY_PROMPT_VERSION = hashlib.sha256(
    (
        NOVELTY_SYSTEM_PROMPT
        + "\n"
        + NOVELTY_SWAPPED_PROMPT
        + "\n"
        + NOVELTY_USER_TEMPLATE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]

_KEYS = frozenset({"status", "prior", "justification"})


@dataclass(frozen=True)
class PriorClaim:
    """One earlier claim of the same cluster, with the date that makes it prior.

    level says how specifically it matches: exact (same combination and
    endpoint), arm_endpoint (same arm and endpoint, no combination) or broad
    (the original arm-and-class cluster). The default keeps every existing
    constructor honest about the broad key it used before the levels existed.
    """

    claim_id: str
    citation_token: str
    text: str
    quote: str
    published_at: str
    level: str = "broad"

    def __post_init__(self) -> None:
        if self.level not in PRIOR_LEVELS:
            raise ValidationError(
                f"unknown prior level {self.level!r}: expected one of {list(PRIOR_LEVELS)}"
            )


@dataclass(frozen=True)
class NoveltyVerdict:
    """One answer: the status, the earlier claims it rests on, and why."""

    status: str
    prior: tuple[str, ...]
    justification: str


@dataclass(frozen=True)
class NoveltyCall:
    """One variant of the question, ready for a client."""

    claim_id: str
    claim: str
    variant: str
    priors: tuple[PriorClaim, ...]
    prompt: ExtractionPrompt


class NoveltyClient(Protocol):
    """The same transport shape as the extractor; a fake is enough in tests."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...


def _entity_names(corpus: Any) -> list[tuple[str, str]]:
    names = [
        (normalize_entity_name(name), node_id) for _, name, node_id in corpus.all_entity_names()
    ]
    names.sort(key=lambda item: -len(item[0]))
    return names


def _entities_in(names: Sequence[tuple[str, str]], value: str) -> frozenset[str]:
    """The entities a value names by whole word, on resolve._entity_set's terms.

    Several different names in one value name all of them: "EPA + SSRI" is a
    combination, not an ambiguity. One spelling owned by several nodes names
    none of them, because guessing would equate different subjects.
    """
    raw = " ".join(str(value or "").split())
    if not raw:
        return frozenset()
    text = normalize_entity_name(raw)
    owners: dict[str, set[str]] = {}
    for name, node in names:
        owners.setdefault(name, set()).add(node)
    found: set[str] = set()
    for name, nodes in owners.items():
        if len(nodes) == 1 and re.search(
            r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text
        ):
            found.update(nodes)
    return frozenset(found)


def _entity_key(tag: str, value: str, ids: frozenset[str]) -> str:
    """A tagged key of the sorted id set, or of the text when the set is empty.

    Sorting makes string equality an equality on sets: a reordered combination
    shares its cluster, an arm naming only one of its entities does not. An arm
    no corpus entity names still gets a key, the whole-value fallback of
    resolve._same_entities, so the claim is visible to the graph.
    """
    text = "+".join(sorted(ids)) if ids else normalize_entity_name(value) if value.strip() else ""
    return f"{tag}:{text}"


def _cluster_key(
    corpus: Any, names: Sequence[tuple[str, str]], claim: Any
) -> tuple[str, ...] | None:
    """What a claim tests: the arm, and what it measures.

    The outcome side is the closed class when the claim declares one, because
    the free text does not hold still and a cluster of one claim is no prior
    art. A legacy claim with no class may still name exactly one class in its
    wording; classify_outcome fills that gap and refuses an ambiguous phrase,
    so the claim either joins a real class or stays on its entity path. A
    declared class, including "other", is never second-guessed.
    """
    facets = claim.payload.get("facets") or {}
    arm, _ = split_condition(str(facets.get("intervention") or ""))
    if not arm.strip():
        # A claim that names no intervention cannot be prior art for anything:
        # an empty key would merge every such claim into one phantom cluster.
        return None
    arm_key = _entity_key("intervention", arm, _entities_in(names, arm))
    outcome_class = str(facets.get("outcome_class") or "").strip()
    if not outcome_class:
        # A claim written before the closed vocabulary has no class. Its wording
        # may still name exactly one; joining it is what lets prior art cross
        # papers. "other" is the model saying the list does not name the
        # quantity, so that declaration is kept and not second-guessed.
        outcome_class = classify_outcome(str(facets.get("outcome") or "")) or ""
    if outcome_class in OUTCOME_CLASSES and outcome_class != _OTHER_OUTCOME:
        return (arm_key, f"outcome_class:{outcome_class}")
    outcome = str(facets.get("outcome") or "")
    outcome_ids = _entities_in(names, outcome)
    if not outcome_ids:
        return None
    return (arm_key, _entity_key("outcome", outcome, outcome_ids))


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
_ENDPOINT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("metastasis", ("metasta", "nodule", "lung/body weight", "lung-to-body weight")),
    ("bioluminescence", ("bioluminescence",)),
    ("weight", ("tumor weight", "tumour weight", "organ weight")),
    ("volume", ("tumor volume", "tumour volume", "tumor size", "tumour size")),
    ("growth", ("tumor growth", "tumour growth", "tumor burden", "tumour burden")),
)


def _co_intervention(arm: str, names: Sequence[tuple[str, str]]) -> tuple[str, ...]:
    """The tokens an arm adds after its own entity names are removed.

    "KD" and "ketogenic diet" both leave nothing; "KD + rapamycin" leaves
    "rapamycin". Connectors are not part of the condition, so they are dropped.
    """
    text = normalize_entity_name(arm)
    for name, _ in names:
        if name:
            text = re.sub(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", " ", text)
    tokens = re.findall(r"[a-z0-9β-]+", text)
    return tuple(
        sorted({token for token in tokens if token not in _CO_CONNECTORS and len(token) > 2})
    )


def _endpoint(facets: Mapping[str, Any]) -> str:
    """A coarse name for the measured endpoint inside one outcome class."""
    outcome_class = str(facets.get("outcome_class") or "").strip()
    if outcome_class != "tumor_burden":
        return outcome_class or "none"
    text = str(facets.get("outcome") or "").casefold()
    for label, needles in _ENDPOINT_RULES:
        if any(needle in text for needle in needles):
            return label
    return "other"


def _cluster_levels(
    corpus: Any, names: Sequence[tuple[str, str]], claim: Any
) -> dict[str, tuple[str, ...]]:
    """The three keys of one claim, from the most specific to the broad one."""
    base = _cluster_key(corpus, names, claim)
    if base is None:
        return {}
    facets = claim.payload.get("facets") or {}
    arm, _ = split_condition(str(facets.get("intervention") or ""))
    co = "+".join(_co_intervention(arm, names))
    endpoint = _endpoint(facets)
    return {
        "exact": (base[0], f"co:{co}", base[1], f"endpoint:{endpoint}"),
        "arm_endpoint": (base[0], base[1], f"endpoint:{endpoint}"),
        "broad": base,
    }


def ranked_prior_claims(
    store: LiseStore,
    claim_id: str,
    *,
    as_of: str | None = None,
    limit: int = 20,
) -> tuple[PriorClaim, ...]:
    """Earlier claims of the same cluster, tagged by how specifically they match.

    The exact combination and endpoint are tried first, then the same arm and
    endpoint without the combination, then the broad arm-and-class key. A claim
    contributes once, at the strongest level it matches; the order puts exact
    prior art before the broad fallback, and every item carries its level.
    """
    corpus = store.corpus()
    claim = corpus.get(claim_id)
    if claim is None:
        raise ValidationError(f"novelty: unknown claim {claim_id!r}")
    if claim.kind != "claim":
        raise ValidationError(f"novelty: {claim_id!r} is not a claim")
    names = _entity_names(corpus)
    target = _cluster_levels(corpus, names, claim)
    if not target:
        raise ValidationError(
            f"novelty: claim {claim_id!r} names no condition cluster"
            " (the intervention or the outcome does not resolve to a corpus entity)"
        )
    papers = _payload_of(store, "paper")
    paper = papers.get(str(claim.payload.get("paper_id") or ""), {})
    cutoff = as_of or str(paper.get("published_at") or "")
    own_paper = str(claim.payload.get("paper_id") or "")
    found: list[PriorClaim] = []
    for node in corpus.page(kind="claim", limit=100_000):
        if node.id == claim_id:
            continue
        other_paper_id = str(node.payload.get("paper_id") or "")
        if other_paper_id == own_paper:
            continue
        other = papers.get(other_paper_id, {})
        day = str(other.get("published_at") or "")
        if not day or not cutoff or day >= cutoff:
            continue
        candidate = _cluster_levels(corpus, names, node)
        level = next(
            (
                name
                for name in PRIOR_LEVELS
                if candidate.get(name) is not None and candidate[name] == target[name]
            ),
            None,
        )
        if level is None:
            continue
        found.append(
            PriorClaim(
                claim_id=node.id,
                citation_token=str(node.payload.get("citation_token") or ""),
                text=str(node.payload.get("text") or ""),
                quote=str(node.payload.get("quote") or ""),
                published_at=day,
                level=level,
            )
        )
    found.sort(key=lambda item: (PRIOR_LEVELS.index(item.level), item.published_at, item.claim_id))
    return tuple(found[: max(0, limit)])


def cluster_key(store: LiseStore, claim_id: str) -> tuple[str, ...] | None:
    """The condition cluster one claim belongs to, or None when it names none.

    Read-only and deterministic: the same corpus always yields the same key, so
    a measurement can be repeated. The key is two tagged strings rather than a
    pair of node ids, because the outcome side may be a class instead of an
    entity.
    """
    corpus = store.corpus()
    claim = corpus.get(claim_id)
    if claim is None:
        raise ValidationError(f"novelty: unknown claim {claim_id!r}")
    if claim.kind != "claim":
        raise ValidationError(f"novelty: {claim_id!r} is not a claim")
    return _cluster_key(corpus, _entity_names(corpus), claim)


def _payload_of(store: LiseStore, kind: str) -> dict[str, Any]:
    cor = store.corpus()
    return {str(node.id): node.payload for node in cor.page(kind=kind, limit=100_000)}


def prior_claims(
    store: LiseStore,
    claim_id: str,
    *,
    as_of: str | None = None,
    limit: int = 20,
) -> tuple[PriorClaim, ...]:
    """The earlier claims of one cluster, oldest first, never from the same paper."""
    corpus = store.corpus()
    claim = corpus.get(claim_id)
    if claim is None:
        raise ValidationError(f"novelty: unknown claim {claim_id!r}")
    if claim.kind != "claim":
        raise ValidationError(f"novelty: {claim_id!r} is not a claim")
    names = _entity_names(corpus)
    key = _cluster_key(corpus, names, claim)
    if key is None:
        raise ValidationError(
            f"novelty: claim {claim_id!r} names no condition cluster"
            " (the intervention or the outcome does not resolve to a corpus entity)"
        )
    papers = _payload_of(store, "paper")
    paper = papers.get(str(claim.payload.get("paper_id") or ""), {})
    cutoff = as_of or str(paper.get("published_at") or "")
    found: list[PriorClaim] = []
    for node in corpus.page(kind="claim", limit=100_000):
        if node.id == claim_id:
            continue
        other_paper_id = str(node.payload.get("paper_id") or "")
        if other_paper_id == str(claim.payload.get("paper_id") or ""):
            continue
        if _cluster_key(corpus, names, node) != key:
            continue
        other = papers.get(other_paper_id, {})
        day = str(other.get("published_at") or "")
        if not day or not cutoff or day >= cutoff:
            continue
        found.append(
            PriorClaim(
                claim_id=node.id,
                citation_token=str(node.payload.get("citation_token") or ""),
                text=str(node.payload.get("text") or ""),
                quote=str(node.payload.get("quote") or ""),
                published_at=day,
            )
        )
    found.sort(key=lambda item: (item.published_at, item.claim_id))
    return tuple(found[: max(0, limit)])


def build_novelty_prompt(
    claim: str,
    priors: Sequence[PriorClaim],
    *,
    swapped: bool = False,
) -> ExtractionPrompt:
    """Build one variant of the question; no model call."""
    asked = claim.strip()
    if not asked:
        raise ValidationError("a novelty check needs a non-empty claim")
    body = [f"[{index}] ({prior.published_at}) {prior.text}" for index, prior in enumerate(priors)]
    user = NOVELTY_USER_TEMPLATE.replace("{claim}", asked) + "\n".join(body) + "\n"
    system = NOVELTY_SWAPPED_PROMPT if swapped else NOVELTY_SYSTEM_PROMPT
    return ExtractionPrompt(
        paper_id="",
        artifact_sha256="",
        prompt_version=NOVELTY_PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=user,
        messages=(
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ),
        response_format=dict(RESPONSE_FORMAT),
    )


def parse_novelty(raw_json: str, priors: Sequence[PriorClaim]) -> NoveltyVerdict:
    """Validate one answer against the earlier claims that were shown."""
    try:
        data = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"novelty is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("novelty must be a JSON object")
    unknown = set(data) - _KEYS
    if unknown:
        raise ValidationError(f"unknown novelty key(s) {', '.join(sorted(unknown))}")
    status = data.get("status")
    if status not in STATUSES:
        raise ValidationError(f"unknown status {status!r}: expected one of {sorted(STATUSES)}")
    chosen = data.get("prior", [])
    if not isinstance(chosen, (list, tuple)):
        raise ValidationError("prior must be a list")
    picked: list[str] = []
    for index in chosen:
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("prior index must be an integer")
        if not 0 <= index < len(priors):
            raise ValidationError(f"prior index {index} is outside the {len(priors)} shown")
        picked.append(priors[index].claim_id)
    if len(set(picked)) != len(picked):
        raise ValidationError("a prior claim is named twice")
    justification = data.get("justification")
    if not isinstance(justification, str) or not justification.strip():
        raise ValidationError("a novelty verdict needs a justification")
    if status == "novel" and picked:
        raise ValidationError("a novel verdict cannot name prior claims")
    return NoveltyVerdict(
        status=str(status), prior=tuple(picked), justification=justification.strip()
    )


def prepare_novelty(
    store: LiseStore,
    claim_id: str,
    *,
    as_of: str | None = None,
    limit: int = 20,
    variants: int = 3,
) -> tuple[NoveltyCall, ...]:
    """Build every variant of the question; no model call, no write.

    The variants exist so an answer that depends on the order of the candidates
    or on the wording of the question is visible: order, reversed order, and the
    same list asked in other words.
    """
    if variants < 1:
        raise ValidationError("a novelty check needs at least one variant")
    corpus = store.corpus()
    claim = corpus.get(claim_id)
    if claim is None or claim.kind != "claim":
        raise ValidationError(f"novelty: {claim_id!r} is not a claim")
    text = str(claim.payload.get("text") or "").strip()
    priors = ranked_prior_claims(store, claim_id, as_of=as_of, limit=limit)
    plans = [("order", tuple(priors), False)]
    if variants >= 2:
        plans.append(("reversed", tuple(reversed(priors)), False))
    if variants >= 3:
        plans.append(("swapped", tuple(priors), True))
    return tuple(
        NoveltyCall(
            claim_id=claim_id,
            claim=text,
            variant=name,
            priors=shown,
            prompt=build_novelty_prompt(text, shown, swapped=swapped),
        )
        for name, shown, swapped in plans[:variants]
    )


def report_novelty(
    calls: Sequence[NoveltyCall],
    raws: Sequence[RawExtraction],
) -> dict[str, Any]:
    """Parse the answers and report the majority status with its stability."""
    if len(calls) != len(raws):
        raise ValidationError("each novelty call needs exactly one answer")
    verdicts = []
    for call, raw in zip(calls, raws, strict=True):
        verdict = parse_novelty(raw.raw_json, call.priors)
        verdicts.append(
            {
                "variant": call.variant,
                "status": verdict.status,
                "prior": list(verdict.prior),
                "justification": verdict.justification,
            }
        )
    counts = Counter(item["status"] for item in verdicts)
    status, top = counts.most_common(1)[0]
    return {
        "claim_id": calls[0].claim_id,
        "claim": calls[0].claim,
        "priors": len(calls[0].priors),
        "status": status,
        "stability": round(top / len(verdicts), 3),
        "variants": verdicts,
    }


def _verdict_rows(verdicts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in verdicts:
        model = str(item.get("model") or "").strip()
        if not model:
            raise ValidationError("a novelty verdict needs a model name")
        status = item.get("status")
        if status not in STATUSES:
            raise ValidationError(f"unknown status {status!r}: expected one of {sorted(STATUSES)}")
        prior = item.get("prior", ())
        if not isinstance(prior, (list, tuple)) or any(
            not isinstance(value, str) for value in prior
        ):
            raise ValidationError("prior must be a list of claim ids")
        rows.append(
            {
                "model": model,
                "status": str(status),
                "prior": list(prior),
                "justification": str(item.get("justification") or ""),
            }
        )
    return rows


def combine_novelty(verdicts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Combine per-model novelty verdicts without inventing a truth.

    A lone "known" is not knowledge: the status becomes known only when at least
    two models cite the same prior claim. Unanimity keeps a status; every other
    split is unstable, because a split between "novel" and "contested" says the
    models saw different priors, not that the priors disagree. agreement is the
    share of models carrying the most common single-model status; it describes
    the models, not the claim.
    """
    rows = _verdict_rows(verdicts)
    if len(rows) < 2:
        raise ValidationError("combining novelty needs at least two model verdicts")
    counts = Counter(row["status"] for row in rows)
    agreement = round(counts.most_common(1)[0][1] / len(rows), 3)
    known_cited = Counter(
        claim_id for row in rows if row["status"] == "known" for claim_id in set(row["prior"])
    )
    corroborated = sorted(claim_id for claim_id, seen in known_cited.items() if seen >= 2)
    if corroborated:
        status = "known"
    elif len(counts) == 1 and rows[0]["status"] != "known":
        status = rows[0]["status"]
    else:
        # All known without a shared prior, or any split: the models do not
        # corroborate one another, so the combined answer cannot be factual.
        status = "unstable"
    return {
        "status": status,
        "agreement": agreement,
        "corroborated_prior": corroborated,
        "counts": dict(sorted(counts.items())),
        "models": rows,
    }


def judge_novelty(
    store: LiseStore,
    claim_id: str,
    client: NoveltyClient,
    *,
    as_of: str | None = None,
    limit: int = 20,
    variants: int = 3,
) -> dict[str, Any]:
    """Ask the model whether one claim is new; never write to the corpus."""
    calls = prepare_novelty(store, claim_id, as_of=as_of, limit=limit, variants=variants)
    if not calls[0].priors:
        return {
            "claim_id": claim_id,
            "claim": calls[0].claim,
            "priors": 0,
            "status": "novel",
            "stability": 1.0,
            "variants": [],
        }
    raws = [client.complete(call.prompt) for call in calls]
    return report_novelty(calls, raws)
