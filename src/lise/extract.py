"""Deterministic producers for the L2 claim graph.

The extractor reads the name index the store already keeps, matches normalized
labels and aliases against normalized claim quotes, and writes only missing
``mentions`` edges. It is monotone: an edge that already exists -- written by a
human or an earlier run -- is never rewritten or versioned by the producer.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore
from lise.models import (
    LINEAGE_FIELDS,
    RESOLVE_METHODS,
    Claim,
    CorpusEntity,
    EntityNode,
    Lineage,
    ValidationError,
    canonical_payload,
    normalize_entity_name,
)
from lise.service import (
    REL_CLAIM_ENTITY,
    REL_CLAIM_PAPER,
    attach_claim,
    attach_entity,
    link_mention,
)

__all__ = [
    "EXTRACT_VERSION",
    "MIN_MENTION_NAME_CHARS",
    "BatchReport",
    "ExtractBatch",
    "MentionReport",
    "MentionRequest",
    "MentionScope",
    "RejectedClaim",
    "apply_extract_batch",
    "extract_mentions",
    "load_extract_batch",
    "parse_extract_batch",
]

#: A shorter name is too ambiguous to match deterministically: "IL" is a word,
#: "p53" is a gene. Three characters keep the useful aliases and drop the noise.
MIN_MENTION_NAME_CHARS = 3

#: Claims are read in bounded pages so a whole-corpus scan does not load the
#: corpus twice: the page cursor walks rowids, the trie is built once.
_PAGE_SIZE = 500


@dataclass(frozen=True)
class MentionScope:
    """Which claims a mention extraction run reads.

    At most one scope may be set. With no scope the Python API scans the whole
    corpus; the CLI requires an explicit scope so a stray command cannot.
    """

    session_id: str | None = None
    topic_id: str | None = None
    paper_id: str | None = None

    def __post_init__(self) -> None:
        values = [self.session_id, self.topic_id, self.paper_id]
        chosen = [value for value in values if value is not None]
        for value in chosen:
            if not isinstance(value, str) or not value.strip():
                raise ValidationError("a mention scope value must be a non-empty string")
        if len(chosen) > 1:
            raise ValidationError(
                "a mention scope accepts at most one scope: session_id, topic_id or paper_id"
            )


@dataclass(frozen=True)
class MentionReport:
    """What one extraction run read, wrote, skipped and refused to guess."""

    session_id: str | None
    run_id: str | None
    claims_scanned: int
    mentions_written: int
    mentions_existing: int
    skipped: tuple[dict[str, str], ...] = ()
    ambiguous: tuple[dict[str, Any], ...] = ()
    mentions: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly report."""
        return {
            "session_id": self.session_id,
            "run_id": self.run_id,
            "claims_scanned": self.claims_scanned,
            "mentions_written": self.mentions_written,
            "mentions_existing": self.mentions_existing,
            "skipped": [dict(item) for item in self.skipped],
            "ambiguous": [dict(item) for item in self.ambiguous],
            "mentions": [dict(item) for item in self.mentions],
        }


class _TrieNode:
    """One character of the name trie; a terminal carries the node owners."""

    __slots__ = ("children", "name", "owners")

    def __init__(self) -> None:
        self.children: dict[str, _TrieNode] = {}
        self.name = ""
        self.owners: list[tuple[str, str]] = []


def _is_name_char(char: str) -> bool:
    """A character that may not touch a matched name from the outside."""
    return char.isalnum() or char == "_"


def _bounded(text: str, start: int, end: int, name: str) -> bool:
    """Whether a match is a word, not a fragment of a longer token."""
    before_blocked = name[0].isalnum() and start > 0 and _is_name_char(text[start - 1])
    after_blocked = name[-1].isalnum() and end < len(text) and _is_name_char(text[end])
    return not (before_blocked or after_blocked)


class _MentionIndex:
    """The normalized name index, compiled once per extraction run."""

    def __init__(self, names: Iterable[tuple[str, str, str]]) -> None:
        self._root = _TrieNode()
        for entity_type, name, node_id in names:
            if len(name) < MIN_MENTION_NAME_CHARS:
                continue
            node = self._root
            for char in name:
                node = node.children.setdefault(char, _TrieNode())
            node.name = name
            owner = (entity_type, node_id)
            if owner not in node.owners:
                node.owners.append(owner)

    def matches(self, text: str) -> list[tuple[int, int, str, tuple[tuple[str, str], ...]]]:
        """Return non-overlapping leftmost-longest bounded matches."""
        found: list[tuple[int, int, str, tuple[tuple[str, str], ...]]] = []
        index = 0
        length = len(text)
        while index < length:
            node = self._root
            cursor = index
            best: tuple[int, str, tuple[tuple[str, str], ...]] | None = None
            while cursor < length and text[cursor] in node.children:
                node = node.children[text[cursor]]
                cursor += 1
                if node.owners and _bounded(text, index, cursor, node.name):
                    best = (cursor, node.name, tuple(node.owners))
            if best is None:
                index += 1
                continue
            end, name, owners = best
            found.append((index, end, name, owners))
            index = end
        return found


def _match_quote(index: _MentionIndex, quote: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Return the node ids a quote mentions and the names that need a human."""
    try:
        text = normalize_entity_name(quote)
    except ValidationError:
        return [], []
    targets: list[str] = []
    ambiguous: list[dict[str, Any]] = []
    seen_ambiguous: set[str] = set()
    for _, _, name, owners in index.matches(text):
        node_ids = {node_id for _, node_id in owners}
        if len(node_ids) > 1:
            if name not in seen_ambiguous:
                seen_ambiguous.add(name)
                ambiguous.append({"name": name, "candidates": sorted(node_ids)})
            continue
        node_id = next(iter(node_ids))
        if node_id not in targets:
            targets.append(node_id)
    return targets, ambiguous


def _claims_in_scope(store: LiseStore, scope: MentionScope) -> list[CorpusEntity]:
    """Load the claims of one scope in deterministic order."""
    corpus = store.corpus()
    if scope.paper_id is not None:
        paper = corpus.get(scope.paper_id)
        if paper is None or paper.kind != "paper":
            raise ValidationError(f"unknown paper {scope.paper_id!r} in mention scope")
        links = corpus.links_to(scope.paper_id, rel=REL_CLAIM_PAPER)
        found = corpus.get_many([link.src_id for link in links])
        paper_claims = [entity for entity in found.values() if entity.kind == "claim"]
        return sorted(paper_claims, key=lambda entity: (entity.created_at, entity.id))

    claims: list[CorpusEntity] = []
    before_id: str | None = None
    while True:
        page = corpus.page(
            kind="claim",
            session_id=scope.session_id,
            topic_id=scope.topic_id,
            limit=_PAGE_SIZE,
            before_id=before_id,
        )
        if not page:
            break
        claims.extend(page)
        before_id = page[-1].id
    return sorted(claims, key=lambda entity: (entity.created_at, entity.id))


def _papers_of(corpus: Any, claims: Iterable[CorpusEntity]) -> dict[str, CorpusEntity]:
    """Fetch every cited paper in one query."""
    paper_ids: list[str] = []
    for claim in claims:
        paper_id = claim.payload.get("paper_id")
        if isinstance(paper_id, str):
            paper_ids.append(paper_id)
    return corpus.get_many(paper_ids)


def extract_mentions(
    store: LiseStore,
    scope: MentionScope,
    *,
    run_id: str | None = None,
) -> MentionReport:
    """Write the missing ``mentions`` edges of one scope, deterministically.

    The producer is monotone: a claim/entity pair that already has a mention
    edge is counted as existing and left untouched, so re-running an extraction
    cannot version a better justification away. Ambiguous names and retracted
    papers are reported, not guessed at.
    """
    if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
        raise ValidationError("run_id must be a non-empty string or None")

    corpus = store.corpus()
    skipped: list[dict[str, str]] = []
    ambiguous_rows: list[dict[str, Any]] = []
    written_rows: list[dict[str, Any]] = []
    scanned = existing = written = 0

    with store.write_transaction():
        index = _MentionIndex(corpus.all_entity_names())
        claims = _claims_in_scope(store, scope)
        papers = _papers_of(corpus, claims)
        for claim in claims:
            scanned += 1
            claim_id = claim.id
            paper_id = claim.payload.get("paper_id")
            paper = papers.get(paper_id) if isinstance(paper_id, str) else None
            if paper is None or paper.kind != "paper":
                skipped.append({"claim_id": claim_id, "reason": "unknown paper"})
                continue
            if paper.payload.get("is_retracted"):
                skipped.append({"claim_id": claim_id, "reason": "retracted paper"})
                continue
            quote = claim.payload.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                skipped.append({"claim_id": claim_id, "reason": "empty quote"})
                continue
            targets, ambiguous = _match_quote(index, quote)
            facet_targets: list[str] = []
            facets = claim.payload.get("facets")
            if isinstance(facets, Mapping):
                for key in ("intervention", "outcome", "system"):
                    value = facets.get(key)
                    if not isinstance(value, str):
                        continue
                    found, found_ambiguous = _match_quote(index, value)
                    for item in found_ambiguous:
                        if item not in ambiguous:
                            ambiguous.append(item)
                    for node_id in found:
                        if node_id not in targets and node_id not in facet_targets:
                            facet_targets.append(node_id)
            for item in ambiguous:
                ambiguous_rows.append({"claim_id": claim_id, **item})
            if not targets and not facet_targets:
                continue
            current = {link.dst_id for link in corpus.links_of(claim_id, rel=REL_CLAIM_ENTITY)}
            for method, ids in (("alias", targets), ("facet", facet_targets)):
                for entity_id in ids:
                    if entity_id in current:
                        existing += 1
                        continue
                    written_rows.append(
                        link_mention(
                            store,
                            claim_id,
                            entity_id,
                            resolve_method=method,
                            confidence=1.0,
                            session_id=scope.session_id or claim.session_id or "",
                            audit=f"extract_mentions {run_id or '-'}",
                            run_id=run_id,
                        )
                    )
                    written += 1
        store.add_audit(
            "agent",
            "extract_mentions",
            scope.session_id,
            f"{written} mentions from {scanned} claims",
            run_id,
        )

    return MentionReport(
        session_id=scope.session_id,
        run_id=run_id,
        claims_scanned=scanned,
        mentions_written=written,
        mentions_existing=existing,
        skipped=tuple(skipped),
        ambiguous=tuple(ambiguous_rows),
        mentions=tuple(written_rows),
    )


#: The only batch contract version this package understands.
EXTRACT_VERSION = 1

_BATCH_KEYS = frozenset(
    {"version", "session_id", "topic_id", "run_id", "lineage", "claims", "entities", "mentions"}
)
_MENTION_KEYS = frozenset({"claim", "entity", "resolve_method", "confidence"})


@dataclass(frozen=True)
class MentionRequest:
    """One mention asserted by an extractor batch."""

    claim_index: int
    entity_index: int
    resolve_method: str = "alias"
    confidence: float = 1.0


@dataclass(frozen=True)
class RejectedClaim:
    """One claim a salvage run refused, with the reason and its original index."""

    index: int
    reason: str


@dataclass(frozen=True)
class ExtractBatch:
    """A validated claims + entities + mentions package."""

    session_id: str
    claims: tuple[Mapping[str, Any], ...]
    entities: tuple[Mapping[str, Any], ...]
    mentions: tuple[MentionRequest, ...]
    topic_id: str | None = None
    run_id: str | None = None
    lineage: Lineage | None = None
    #: Only a salvage run fills this; a strict run either keeps every claim or
    #: raises, so an empty tuple is the honest default.
    rejected: tuple[RejectedClaim, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """The version-1 wire shape, accepted unchanged by parse_extract_batch."""
        lineage = asdict(self.lineage) if self.lineage is not None else {}
        return {
            "version": EXTRACT_VERSION,
            "session_id": self.session_id,
            "topic_id": self.topic_id,
            "run_id": self.run_id,
            "lineage": {key: value for key, value in lineage.items() if value} or None,
            "claims": [dict(claim) for claim in self.claims],
            "entities": [dict(entity) for entity in self.entities],
            "mentions": [
                {
                    "claim": mention.claim_index,
                    "entity": mention.entity_index,
                    "resolve_method": mention.resolve_method,
                    "confidence": mention.confidence,
                }
                for mention in self.mentions
            ],
        }


@dataclass(frozen=True)
class BatchReport:
    """What one batch wrote, reusing and leaving existing mentions alone."""

    session_id: str
    run_id: str | None
    claims: tuple[str, ...]
    entities: tuple[str, ...]
    mentions: tuple[dict[str, Any], ...]
    mentions_written: int
    mentions_existing: int

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly report."""
        return {
            "session_id": self.session_id,
            "run_id": self.run_id,
            "claims": list(self.claims),
            "entities": list(self.entities),
            "mentions": [dict(item) for item in self.mentions],
            "mentions_written": self.mentions_written,
            "mentions_existing": self.mentions_existing,
        }


def _mapping(value: object, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError(f"{field} must be an object")
    return value


def _batch_list(value: object, field: str) -> Sequence[Any]:
    if not isinstance(value, (list, tuple)):
        raise ValidationError(f"{field} must be a list")
    return value


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, field)


def _parse_lineage(value: object) -> Lineage | None:
    if value is None:
        return None
    raw = _mapping(value, "lineage")
    unknown = set(raw) - set(LINEAGE_FIELDS)
    if unknown:
        raise ValidationError(f"unknown lineage field(s) {', '.join(sorted(unknown))}")
    record: dict[str, str] = {}
    for key, item in raw.items():
        if item is None:
            continue
        if not isinstance(item, str):
            raise ValidationError(f"lineage field {key!r} must be a string")
        if item.strip():
            record[key] = item.strip()
    return Lineage(
        agent=record.get("agent", ""),
        model=record.get("model", ""),
        prompt_version=record.get("prompt_version", ""),
        tool=record.get("tool", ""),
        query=record.get("query", ""),
        run_id=record.get("run_id", ""),
    )


def _parse_claim(raw: object, index: int) -> dict[str, Any]:
    try:
        return canonical_payload("claim", _mapping(raw, "claim"))
    except ValidationError as exc:
        raise ValidationError(f"batch claims[{index}]: {exc}") from exc


def _parse_entity(raw: object, index: int) -> dict[str, Any]:
    try:
        return canonical_payload("entity", _mapping(raw, "entity"))
    except ValidationError as exc:
        raise ValidationError(f"batch entities[{index}]: {exc}") from exc


def _index(value: object, field: str, count: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} index must be an integer")
    if not 0 <= value < count:
        raise ValidationError(f"{field} index {value} is out of range 0..{count - 1}")
    return value


def _parse_mention(raw: object, index: int, claim_count: int, entity_count: int) -> MentionRequest:
    try:
        body = _mapping(raw, "mention")
        unknown = set(body) - _MENTION_KEYS
        if unknown:
            raise ValidationError(f"unknown key(s) {', '.join(sorted(unknown))}")
        claim_index = _index(body.get("claim"), "claim", claim_count)
        entity_index = _index(body.get("entity"), "entity", entity_count)
        resolve_method = body.get("resolve_method", "alias")
        if not isinstance(resolve_method, str) or resolve_method not in RESOLVE_METHODS:
            raise ValidationError(
                f"unknown resolve_method {resolve_method!r}: "
                f"expected one of {sorted(RESOLVE_METHODS)}"
            )
        confidence = body.get("confidence", 1.0)
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ValidationError("confidence must be a number in 0.0..1.0")
        value = float(confidence)
        if not 0.0 <= value <= 1.0:
            raise ValidationError("confidence must be a number in 0.0..1.0")
    except ValidationError as exc:
        raise ValidationError(f"batch mentions[{index}]: {exc}") from exc
    return MentionRequest(claim_index, entity_index, resolve_method, value)


def _reject_duplicate_mentions(mentions: Sequence[MentionRequest]) -> None:
    seen: set[tuple[int, int]] = set()
    for request in mentions:
        pair = (request.claim_index, request.entity_index)
        if pair in seen:
            raise ValidationError(f"batch: duplicate claim/entity pair {pair}")
        seen.add(pair)


def parse_extract_batch(data: object) -> ExtractBatch:
    """Validate a version-1 extractor package without touching the store."""
    if not isinstance(data, Mapping):
        raise ValidationError("batch must be a JSON object")
    unknown = set(data) - _BATCH_KEYS
    if unknown:
        raise ValidationError(f"batch: unknown key(s) {', '.join(sorted(unknown))}")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != EXTRACT_VERSION:
        raise ValidationError(f"batch: version must be {EXTRACT_VERSION}")
    session_id = _required_text(data.get("session_id"), "batch session_id")
    topic_id = _optional_text(data.get("topic_id"), "batch topic_id")
    run_id = _optional_text(data.get("run_id"), "batch run_id")
    try:
        lineage = _parse_lineage(data.get("lineage"))
    except ValidationError as exc:
        raise ValidationError(f"batch lineage: {exc}") from exc
    raw_claims = _batch_list(data.get("claims"), "batch claims")
    raw_entities = _batch_list(data.get("entities"), "batch entities")
    raw_mentions = _batch_list(data.get("mentions"), "batch mentions")
    claims = tuple(_parse_claim(raw, index) for index, raw in enumerate(raw_claims))
    entities = tuple(_parse_entity(raw, index) for index, raw in enumerate(raw_entities))
    mentions = tuple(
        _parse_mention(raw, index, len(claims), len(entities))
        for index, raw in enumerate(raw_mentions)
    )
    _reject_duplicate_mentions(mentions)
    return ExtractBatch(
        session_id=session_id,
        claims=claims,
        entities=entities,
        mentions=mentions,
        topic_id=topic_id,
        run_id=run_id,
        lineage=lineage,
    )


def load_extract_batch(path: Path) -> ExtractBatch:
    """Read and validate one UTF-8 JSON batch file."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"batch file {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"batch file {path}: {exc}") from exc
    return parse_extract_batch(data)


def _lineage_from_payload(value: object) -> Lineage | None:
    if not isinstance(value, Mapping):
        return None
    return _parse_lineage(dict(value))


def _claim_from_body(body: Mapping[str, Any]) -> Claim:
    facets = body.get("facets")
    offsets = body["quote_offsets"]
    start, end = int(offsets[0]), int(offsets[1])
    return Claim(
        text=str(body["text"]),
        paper_id=str(body["paper_id"]),
        locator=str(body["locator"]),
        quote=str(body["quote"]),
        quote_offsets=(start, end),
        citation_token=str(body.get("citation_token") or ""),
        lineage=_lineage_from_payload(body.get("lineage")),
        facets=dict(facets) if isinstance(facets, Mapping) else None,
    )


def _entity_from_body(body: Mapping[str, Any]) -> EntityNode:
    aliases = body.get("aliases")
    curie = body.get("curie")
    return EntityNode(
        type=str(body["type"]),
        label=str(body["label"]),
        curie=str(curie) if isinstance(curie, str) else None,
        aliases=tuple(str(item) for item in aliases) if isinstance(aliases, (list, tuple)) else (),
        source=str(body.get("source") or "manual"),
        license=str(body.get("license") or ""),
        lineage=_lineage_from_payload(body.get("lineage")),
    )


def _effective_lineage(
    body: Mapping[str, Any], batch_lineage: Lineage | None, run_id: str | None
) -> Lineage | None:
    """Batch lineage is a default; per-payload lineage wins field by field."""
    record: dict[str, str] = {}
    if batch_lineage is not None:
        record.update({key: value for key, value in asdict(batch_lineage).items() if value})
    payload_lineage = body.get("lineage")
    if isinstance(payload_lineage, Mapping):
        record.update({str(key): str(value) for key, value in payload_lineage.items() if value})
    if run_id:
        record["run_id"] = run_id
    if not record:
        return None
    return Lineage(
        agent=record.get("agent", ""),
        model=record.get("model", ""),
        prompt_version=record.get("prompt_version", ""),
        tool=record.get("tool", ""),
        query=record.get("query", ""),
        run_id=record.get("run_id", ""),
    )


def apply_extract_batch(
    store: LiseStore,
    batch: ExtractBatch,
    *,
    artifact_store: ArtifactStore | None = None,
    require_artifact: bool = True,
) -> BatchReport:
    """Apply one validated batch in one transaction; a failure writes nothing.

    Every claim is verified against its paper's artifact, so a batch whose paper
    is metadata-only is refused: a batch is a write of evidence, and inherited
    corpora are read with `require_artifact=False`, not extended that way.
    """
    corpus = store.corpus()
    claim_ids: list[str] = []
    entity_ids: list[str] = []
    mention_rows: list[dict[str, Any]] = []
    existing = 0

    with store.write_transaction():
        for body in batch.claims:
            claim_ids.append(
                attach_claim(
                    store,
                    _claim_from_body(body),
                    session_id=batch.session_id,
                    topic_id=batch.topic_id,
                    lineage=_effective_lineage(body, batch.lineage, batch.run_id),
                    run_id=batch.run_id,
                    artifact_store=artifact_store,
                    require_artifact=require_artifact,
                )
            )
        for body in batch.entities:
            entity_id, _ = attach_entity(
                store,
                _entity_from_body(body),
                session_id=batch.session_id,
                topic_id=batch.topic_id,
                lineage=_effective_lineage(body, batch.lineage, batch.run_id),
                run_id=batch.run_id,
            )
            entity_ids.append(entity_id)
        for request in batch.mentions:
            claim_id = claim_ids[request.claim_index]
            entity_id = entity_ids[request.entity_index]
            current = {link.dst_id for link in corpus.links_of(claim_id, rel=REL_CLAIM_ENTITY)}
            if entity_id in current:
                existing += 1
                continue
            mention_rows.append(
                link_mention(
                    store,
                    claim_id,
                    entity_id,
                    resolve_method=request.resolve_method,
                    confidence=request.confidence,
                    session_id=batch.session_id,
                    run_id=batch.run_id,
                )
            )
        store.add_audit(
            "agent",
            "extract_batch",
            batch.session_id,
            f"{len(claim_ids)} claims, {len(entity_ids)} entities, {len(mention_rows)} mentions",
            batch.run_id,
        )

    return BatchReport(
        session_id=batch.session_id,
        run_id=batch.run_id,
        claims=tuple(claim_ids),
        entities=tuple(entity_ids),
        mentions=tuple(mention_rows),
        mentions_written=len(mention_rows),
        mentions_existing=existing,
    )
