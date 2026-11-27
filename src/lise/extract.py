"""Deterministic producers for the L2 claim graph.

The extractor reads the name index the store already keeps, matches normalized
labels and aliases against normalized claim quotes, and writes only missing
``mentions`` edges. It is monotone: an edge that already exists -- written by a
human or an earlier run -- is never rewritten or versioned by the producer.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from lise.kernel import LiseStore
from lise.models import CorpusEntity, ValidationError, normalize_entity_name
from lise.service import REL_CLAIM_ENTITY, REL_CLAIM_PAPER, link_mention

__all__ = [
    "MIN_MENTION_NAME_CHARS",
    "MentionReport",
    "MentionScope",
    "extract_mentions",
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
        return sorted(found.values(), key=lambda entity: (entity.created_at, entity.id))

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
            for item in ambiguous:
                ambiguous_rows.append({"claim_id": claim_id, **item})
            if not targets:
                continue
            current = {link.dst_id for link in corpus.links_of(claim_id, rel=REL_CLAIM_ENTITY)}
            for entity_id in targets:
                if entity_id in current:
                    existing += 1
                    continue
                written_rows.append(
                    link_mention(
                        store,
                        claim_id,
                        entity_id,
                        resolve_method="alias",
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
