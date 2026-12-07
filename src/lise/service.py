"""Provenance-checked operations on the research corpus.

This is the public write layer: every attach, evidence link or status change
validates its provenance and commits the entity, its links, its audit record
and, for hypotheses, its version row in one transaction.

Two rules are enforced here and nowhere else:

* a quote is verified against the artifact of its paper, not only against its
  own length, so a hallucinated citation cannot enter the corpus;
* an entity that already exists under its canonical identity is reused instead
  of duplicated, so five agents reading the same paper produce one node.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any

from lise.artifacts import ArtifactStore, check_quote, normalize_text, sha256_of
from lise.kernel import DuplicateKeyError, LiseStore
from lise.models import (
    CERTAINTY_LEVELS,
    CERTAINTY_REASONS,
    DIRECTIONAL_EVIDENCE_RELATIONS,
    ENTITY_TYPES,
    EVIDENCE_RELATIONS,
    FEEDBACK_VERDICTS,
    HYPOTHESIS_STATUSES,
    IDENTIFIER_FIELDS,
    IDENTIFIER_SCHEMES,
    MAX_FEEDBACK_NOTE_CHARS,
    RESOLVE_METHODS,
    Claim,
    CorpusEntity,
    EntityNode,
    Feedback,
    Lineage,
    Method,
    Paper,
    StudyContext,
    ValidationError,
    canonical_entity_names,
    canonical_identifiers,
    canonical_payload,
    citation_token,
    identity_key,
    normalize_curie,
    normalize_entity_name,
    published_day,
)
from lise.store import CorpusStore, Link, _day

__all__ = [
    "CITATION_OUTCOMES",
    "CLOSING_STATUSES",
    "EVIDENCE_RELATIONS",
    "HYPOTHESIS_STATUSES",
    "REL_CLAIM_CONTEXT",
    "REL_CLAIM_ENTITY",
    "REL_CLAIM_PAPER",
    "REL_CONTEXT_PAPER",
    "CiteCheck",
    "EntityConflictError",
    "EntityResolution",
    "Feedback",
    "add_evidence",
    "attach_claim",
    "attach_context",
    "attach_entity",
    "attach_method",
    "attach_paper",
    "citation_outcome",
    "citecheck",
    "create_hypothesis",
    "discover_supplements",
    "evidence_of",
    "expire_edges_of",
    "hypothesis_history",
    "link_mention",
    "list_entities",
    "list_feedback",
    "paper_text",
    "record_feedback",
    "resolve_entity",
    "supplements_of",
    "update_hypothesis",
]

REL_CLAIM_ENTITY = "mentions"
REL_CLAIM_PAPER = "claim_of"
REL_CONTEXT_PAPER = "context_of"
REL_CLAIM_CONTEXT = "in_context"
CLOSING_STATUSES = frozenset({"supported", "refuted"})

#: The closed set of verdicts one citation can receive; the first failure wins.
CITATION_OUTCOMES: tuple[str, ...] = (
    "verified",
    "unknown_paper",
    "retracted_paper",
    "token_mismatch",
    "offset_mismatch",
    "no_artifact_declared",
    "artifact_unchecked",
    "artifact_missing",
    "artifact_digest_mismatch",
)


@dataclass(frozen=True)
class CiteCheck:
    """The result of checking the evidence chain of one hypothesis."""

    hypothesis_id: str
    ok: bool
    problems: tuple[str, ...]
    evidence: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly report."""
        return {
            "hypothesis_id": self.hypothesis_id,
            "ok": self.ok,
            "problems": list(self.problems),
            "evidence": [dict(item) for item in self.evidence],
        }


class EntityConflictError(ValidationError):
    """Resolution found several nodes or a CURIE/name mismatch: a human decides."""

    def __init__(self, message: str, candidates: tuple[str, ...]) -> None:
        super().__init__(message)
        self.candidates = candidates


@dataclass(frozen=True)
class EntityResolution:
    """One deterministic answer to "which node is this name?"."""

    entity_id: str | None
    method: str | None
    candidates: tuple[str, ...]


def _corpus(store: LiseStore) -> CorpusStore:
    """The corpus facade of this store; the store owns the SQL, not the caller."""
    return store.corpus()


def _payload(kind: str, entity: Any) -> dict[str, Any]:
    """Validate one dataclass entity into its canonical stored payload."""
    return canonical_payload(kind, asdict(entity))


def _with_lineage(
    payload: dict[str, Any],
    lineage: Lineage | None,
    run_id: str | None,
) -> dict[str, Any]:
    """Fold the producing agent, model and run into the payload."""
    record: dict[str, Any] = {}
    if lineage is not None:
        record.update({key: value for key, value in asdict(lineage).items() if value})
    if run_id:
        record["run_id"] = run_id
    if record:
        payload["lineage"] = record
    return payload


def _live_paper(store: LiseStore, paper_id: str, *, owner: str) -> CorpusEntity:
    """Load the cited paper, rejecting an unknown or retracted one."""
    paper = _corpus(store).get(paper_id)
    if paper is None or paper.kind != "paper":
        raise ValidationError(f"{owner} cites unknown paper {paper_id}")
    if paper.payload.get("is_retracted"):
        raise ValidationError(f"paper {paper_id} is retracted: its claims are not evidence")
    return paper


#: Fields an existing paper may gain from a later, richer record. A value that
#: is already present is never overwritten: a merged record enriches, it does
#: not rewrite provenance.
_IDENTIFIER_SCHEME_BY_FIELD = {
    IDENTIFIER_FIELDS.get(scheme, scheme): scheme for scheme in IDENTIFIER_SCHEMES
}

_ENRICHABLE_PAPER_FIELDS = (
    "pmid",
    "pmcid",
    "doi",
    "openalex_id",
    "arxiv_id",
    "local_id",
    "artifact_sha256",
    "artifact_uri",
    "artifact_map_sha256",
    "license",
    "published_at",
    "retrieved_at",
    "abstract",
)


def _enrich_paper(
    store: LiseStore,
    paper_id: str,
    incoming: dict[str, Any],
    *,
    session_id: str,
    run_id: str | None,
) -> bool:
    """Fill the empty fields of a known paper; return whether anything changed.

    A scout often finds a paper by DOI only, and the retriever later brings the
    full text, the PMID and the license. Returning the old id and dropping the
    richer record would leave the artifact orphaned and the paper permanently
    anonymous, so the second attach merges what the first one lacked.
    """
    corpus = _corpus(store)
    with store.write_transaction():
        entity = corpus.get(paper_id)
        if entity is None:
            return False
        current = dict(entity.payload)
        changed = False
        conflicts: list[str] = []
        for field in _ENRICHABLE_PAPER_FIELDS:
            value = incoming.get(field)
            if not value or current.get(field):
                continue
            scheme = _IDENTIFIER_SCHEME_BY_FIELD.get(field, field)
            if scheme in IDENTIFIER_SCHEMES:
                # Two records of one paper may exist when the identifiers were
                # learned separately. Merging them is a human decision: taking
                # the identifier here would steal it from the other node.
                owner = corpus.resolve_paper({scheme: str(value)})
                if owner is not None and str(owner) != paper_id:
                    conflicts.append(f"{scheme}:{value}")
                    continue
            current[field] = value
            changed = True
        if current.get("source") == "manual" and incoming.get("source") not in (
            None,
            "",
            "manual",
        ):
            current["source"] = incoming["source"]
            changed = True
        if incoming.get("is_retracted") and not current.get("is_retracted"):
            current["is_retracted"] = True
            current["retraction_checked_at"] = incoming.get("retraction_checked_at")
            changed = True
        if not changed and not conflicts:
            return False
        if changed:
            corpus.update_payload(paper_id, current)
        detail = f"paper {paper_id} enriched"
        if conflicts:
            detail += f"; identity conflicts left for a human gate: {', '.join(conflicts)}"
        store.add_audit("agent", "attach_paper", session_id, detail, run_id)
        return True


def paper_text(
    store: LiseStore,
    paper: CorpusEntity,
    *,
    artifact_store: ArtifactStore | None,
) -> str | None:
    """The text of a paper's artifact, or None when the paper declares none.

    A paper that declares an artifact must be verified against it: silently
    skipping the check would turn the declaration into decoration.
    """
    sha = paper.payload.get("artifact_sha256")
    if not isinstance(sha, str) or not sha:
        return None
    if artifact_store is None:
        raise ValidationError(
            f"paper {paper.id} declares artifact {sha}: pass artifact_store to verify its quotes"
        )
    try:
        raw = artifact_store.get(sha)
    except LookupError as exc:
        raise ValidationError(f"artifact {sha} of paper {paper.id} is missing") from exc
    text = normalize_text(raw)
    digest = sha256_of(text)
    if digest != sha:
        raise ValidationError(
            f"artifact {sha} of paper {paper.id} does not hash to its digest ({digest})"
        )
    return text


def evidence_tier(paper: CorpusEntity) -> str:
    """What a paper can carry: a verified full text, or metadata only.

    A paper without an artifact was never read: it still searches, deduplicates
    and gets a retraction verdict, but no quote of it can be checked, so it is
    not evidence. The tier is derived from the payload, never stored twice.
    """
    sha = paper.payload.get("artifact_sha256")
    return "full_text" if isinstance(sha, str) and sha else "metadata_only"


def _verify_claim(
    store: LiseStore,
    paper: CorpusEntity,
    claim: Claim | StudyContext,
    *,
    artifact_store: ArtifactStore | None,
    require_artifact: bool = True,
) -> None:
    """Refuse a quote that does not read exactly at its span in the artifact.

    A metadata-only paper cannot host evidence: the arithmetic check alone would
    let a hallucinated quote pass as provenance. `require_artifact=False` is the
    reading mode for inherited corpora, not a write mode.
    """
    text = paper_text(store, paper, artifact_store=artifact_store)
    if text is None:
        if require_artifact:
            raise ValidationError(
                f"paper {paper.id} is {evidence_tier(paper)}:"
                " a claim needs a verified artifact to be evidence"
            )
        return
    start, end = claim.quote_offsets
    problem = check_quote(text, (start, end), claim.quote)
    if problem is not None:
        raise ValidationError(f"claim quote does not match paper {claim.paper_id}: {problem}")


def _index_paper_blocks(
    corpus: CorpusStore,
    paper_id: str,
    artifact_text: str,
    artifact_map: Mapping[str, Any],
) -> int:
    """Index the addressable blocks of one artifact, from its offset map."""
    raw_blocks = artifact_map.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        return 0
    text = normalize_text(artifact_text)
    rows: list[tuple[str, str, int, int, str]] = []
    for block in raw_blocks:
        if not isinstance(block, Mapping):
            continue
        locator = block.get("locator")
        kind = block.get("kind")
        start = block.get("start")
        end = block.get("end")
        if not isinstance(locator, str) or not locator:
            continue
        if not isinstance(kind, str) or not kind:
            continue
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        if start < 0 or end <= start or end > len(text):
            continue
        rows.append((locator, kind, start, end, text[start:end]))
    return corpus.index_paper_blocks(paper_id, rows)


def _canonical_json(payload: Mapping[str, Any]) -> str:
    """Serialise an artifact payload deterministically, so its digest is stable."""
    try:
        return json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"artifact_map is not JSON-serialisable: {exc}") from exc


def discover_supplements(
    store: LiseStore,
    paper_id: str,
    entries: Sequence[Mapping[str, Any]],
    *,
    session_id: str,
    run_id: str | None = None,
) -> int:
    """Record the supplements a source promised for a paper, fetching nothing.

    Discovery is metadata work: the source already named the files, so the corpus
    can say what exists and under which licence without pulling a single byte.
    """
    # Imported here: lise.ingest imports this module, so a top-level import of
    # the licence classifier would close the cycle.
    from lise.ingest.license import classify_license

    corpus = _corpus(store)
    if corpus.get(paper_id) is None:
        raise ValidationError(f"unknown paper {paper_id!r}")
    recorded = 0
    seen: set[str] = set()
    with store.write_transaction():
        for entry in entries:
            filename = str(entry.get("filename") or "")
            source_url = str(entry.get("source_url") or "")
            if not filename or not source_url:
                continue
            license_text = str(entry.get("license") or "")
            seen.add(filename)
            corpus.add_supplement(
                paper_id,
                filename=filename,
                source_url=source_url,
                media_type=str(entry.get("media_type") or ""),
                license=license_text,
                # The licence decides what may be fetched, never the caller's
                # label: a spoofed allowed_use must not open a closed file.
                allowed_use=classify_license(license_text),
            )
            recorded += 1
        # A file the source no longer lists stops being a promise; bytes that
        # were never fetched go with it.
        corpus.drop_discovered_supplements(paper_id, keep=sorted(seen))
        store.add_audit(
            "agent",
            "discover_supplements",
            session_id,
            f"paper {paper_id}: {recorded} supplements",
            run_id,
        )
    return recorded


def supplements_of(store: LiseStore, paper_id: str) -> list[dict[str, Any]]:
    """The supplements recorded for one paper."""
    return _corpus(store).supplements_of(paper_id)


def attach_paper(
    store: LiseStore,
    paper: Paper,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
    artifact_store: ArtifactStore | None = None,
    artifact_text: str | None = None,
    artifact_map: Mapping[str, Any] | None = None,
    lineage: Lineage | None = None,
    run_id: str | None = None,
) -> str:
    """Attach one publication and return its id, reusing a known one.

    A paper is identified by its canonical external identifier: attaching the
    same paper again returns the existing node instead of a duplicate. With
    artifact_text the text is stored content-addressed, registered in the
    corpus and bound to the paper, so its quotes can be verified later.
    """
    # A local paper's text is its only evidence, so its digest comes from the
    # text the caller brought: demanding that every caller precompute it would
    # make the natural call fail.
    if artifact_text is not None and not paper.artifact_sha256:
        paper = replace(paper, artifact_sha256=sha256_of(normalize_text(artifact_text)))
    # Validate the record before touching any store: an invalid paper must not
    # leave an artifact row behind.
    validated = _payload("paper", paper)
    if artifact_map is not None and artifact_text is None:
        raise ValidationError(
            "artifact_map needs artifact_text: a map describes the text it indexes"
        )
    corpus = _corpus(store)
    existing = corpus.resolve_paper(canonical_identifiers(validated))
    if existing is not None:
        current = corpus.get(str(existing))
        if current is not None:
            known_ids = canonical_identifiers(current.payload)
            if "local" in known_ids and set(known_ids) == {"local"}:
                declared = current.payload.get("artifact_sha256")
                # Either the text or the declared digest may carry the claim;
                # both must agree with the text already attached.
                incoming = (
                    sha256_of(normalize_text(artifact_text))
                    if artifact_text is not None
                    else validated.get("artifact_sha256")
                )
                if isinstance(incoming, str) and incoming and declared != incoming:
                    raise ValidationError(
                        f"local paper {existing} already has text digest {declared};"
                        " import the new text under a new local id"
                    )
        if current is not None and current.payload.get("artifact_sha256"):
            # A known paper keeps its first artifact: enrichment never rewrites
            # it, so storing the new text would only leave an orphan blob and a
            # digest the corpus will never point at. Its blocks are still worth
            # indexing when the caller brought the map for the first time.
            if existing is not None and artifact_text is not None and artifact_map is not None:
                _index_paper_blocks(_corpus(store), str(existing), artifact_text, artifact_map)
            artifact_text = None
            artifact_map = None
    if artifact_text is not None:
        if artifact_store is None:
            raise ValidationError("artifact_text needs an artifact store")
        reference = artifact_store.put(artifact_text)
        paper = replace(
            paper,
            artifact_sha256=reference.sha256,
            artifact_uri=reference.uri,
        )
        store.put_artifact(
            reference.sha256,
            uri=reference.uri,
            chars=reference.chars,
            size=reference.bytes,
        )
        if artifact_map is not None:
            map_reference = artifact_store.put(_canonical_json(artifact_map))
            paper = replace(paper, artifact_map_sha256=map_reference.sha256)
            store.put_artifact(
                map_reference.sha256,
                uri=map_reference.uri,
                chars=map_reference.chars,
                size=map_reference.bytes,
            )
    payload = _with_lineage(_payload("paper", paper), lineage, run_id)
    identifiers = canonical_identifiers(payload)
    if existing is None and set(identifiers) == {"local"}:
        # A local id names no fetchable source: if its text is not in the store,
        # nothing in the corpus can prove the paper exists.
        digest = payload.get("artifact_sha256")
        if not isinstance(digest, str) or artifact_store is None or not artifact_store.has(digest):
            raise ValidationError(
                "a local paper needs its text in the artifact store:"
                " pass artifact_text and the store that holds it"
            )
    if existing is not None:
        enriched = _enrich_paper(
            store, str(existing), payload, session_id=session_id, run_id=run_id
        )
        if not enriched:
            store.add_audit(
                "agent", "attach_paper", session_id, audit or f"paper {existing} reused", run_id
            )
        return str(existing)
    key = identity_key("paper", payload)
    try:
        with store.write_transaction():
            entity_id = corpus.add_entity(
                "paper",
                payload,
                topic_id=topic_id,
                session_id=session_id,
                dedupe_key=key,
                run_id=run_id,
            )
            corpus.index_identifiers(entity_id, identifiers)
            if artifact_text is not None and artifact_map is not None:
                _index_paper_blocks(corpus, entity_id, artifact_text, artifact_map)
            store.add_audit(
                "agent", "attach_paper", session_id, audit or f"paper {entity_id}", run_id
            )
    except DuplicateKeyError:
        # Two agents inserted the same paper at once: the loser reuses the winner.
        existing = corpus.resolve_paper(identifiers)
        if existing is None:
            raise
        return str(existing)
    return entity_id


def attach_claim(
    store: LiseStore,
    claim: Claim,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
    artifact_store: ArtifactStore | None = None,
    lineage: Lineage | None = None,
    run_id: str | None = None,
    require_artifact: bool = True,
) -> str:
    """Attach a claim to an existing, non-retracted paper and link the two.

    The quote is verified against the paper artifact, which the paper must have:
    a metadata-only paper is not evidence, so a claim on it is refused unless
    the caller explicitly reads an inherited corpus. A claim that already exists
    under its citation token is reused.
    """
    payload = _with_lineage(_payload("claim", claim), lineage, run_id)
    corpus = _corpus(store)
    key = identity_key("claim", payload)
    try:
        with store.write_transaction():
            paper = _live_paper(store, claim.paper_id, owner="claim")
            _verify_claim(
                store,
                paper,
                claim,
                artifact_store=artifact_store,
                require_artifact=require_artifact,
            )
            existing = corpus.find_by_dedupe_key(key) if key is not None else None
            if existing is not None:
                store.add_audit(
                    "agent",
                    "attach_claim",
                    session_id,
                    audit or f"claim {existing.id} reused",
                    run_id,
                )
                return str(existing.id)
            entity_id = corpus.add_entity(
                "claim",
                payload,
                topic_id=topic_id,
                session_id=session_id,
                dedupe_key=key,
                run_id=run_id,
            )
            corpus.link(
                entity_id,
                claim.paper_id,
                REL_CLAIM_PAPER,
                justification=claim.quote,
                source=claim.paper_id,
                run_id=run_id,
                valid_from=published_day(paper.payload),
            )
            if claim.context_id:
                context_node = corpus.get(claim.context_id)
                if context_node is None or context_node.kind != "context":
                    raise ValidationError(
                        f"claim context {claim.context_id!r} is not a study context"
                    )
                if context_node.payload.get("paper_id") != claim.paper_id:
                    raise ValidationError(
                        f"claim context {claim.context_id!r} belongs to another paper"
                    )
                corpus.link(
                    entity_id,
                    claim.context_id,
                    REL_CLAIM_CONTEXT,
                    justification="claim read in this experiment",
                    source=claim.paper_id,
                    run_id=run_id,
                )
            store.add_audit(
                "agent", "attach_claim", session_id, audit or f"claim {entity_id}", run_id
            )
    except DuplicateKeyError:
        # A concurrent writer inserted the same span first: reuse its row.
        existing = corpus.find_by_dedupe_key(key) if key is not None else None
        if existing is None:
            raise
        return str(existing.id)
    return entity_id


def attach_context(
    store: LiseStore,
    context: StudyContext,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
    artifact_store: ArtifactStore | None = None,
    lineage: Lineage | None = None,
    run_id: str | None = None,
    require_artifact: bool = True,
) -> str:
    """Attach one quoted experiment and link it to its paper.

    The context quote is verified against the same artifact as a claim quote:
    conditions read from Methods are evidence, and evidence needs the bytes it
    was read from. The record has no natural key, so a repeat call writes a new
    node rather than guessing that two contexts describe one experiment.
    """
    payload = _with_lineage(_payload("context", context), lineage, run_id)
    corpus = _corpus(store)
    with store.write_transaction():
        paper = _live_paper(store, context.paper_id, owner="context")
        _verify_claim(
            store,
            paper,
            context,
            artifact_store=artifact_store,
            require_artifact=require_artifact,
        )
        entity_id = corpus.add_entity(
            "context",
            payload,
            topic_id=topic_id,
            session_id=session_id,
            run_id=run_id,
        )
        corpus.link(
            entity_id,
            context.paper_id,
            REL_CONTEXT_PAPER,
            justification=context.quote,
            source=context.paper_id,
            run_id=run_id,
            valid_from=published_day(paper.payload),
        )
        store.add_audit(
            "agent", "attach_context", session_id, audit or f"context {entity_id}", run_id
        )
    return entity_id


def _entity_conflict(
    entity_type: str, label: str, candidates: tuple[str, ...]
) -> EntityConflictError:
    """The shared human-gate error for a name that points at several nodes."""
    ids = ", ".join(candidates)
    return EntityConflictError(
        f"entity {entity_type} {label!r} needs a human decision: candidates: {ids}", candidates
    )


def _resolve_body(store: LiseStore, body: Mapping[str, Any]) -> EntityResolution:
    """Resolve the canonical payload of an incoming entity."""
    return resolve_entity(
        store,
        entity_type=str(body["type"]),
        label=str(body["label"]),
        curie=body.get("curie"),
        aliases=body.get("aliases") or (),
    )


def resolve_entity(
    store: LiseStore,
    *,
    entity_type: str,
    label: str,
    curie: str | None = None,
    aliases: Sequence[str] = (),
) -> EntityResolution:
    """Resolve one name and optional CURIE to a node, without writing.

    A CURIE owns its node; a name may point at one node, or at several, in which
    case the candidates are returned for a human rather than guessed at.
    """
    entity_type = entity_type.casefold()
    if entity_type not in ENTITY_TYPES:
        raise ValidationError(
            f"unknown entity type {entity_type!r}: expected one of {sorted(ENTITY_TYPES)}"
        )
    normalized_label = normalize_entity_name(label)
    names = [normalized_label]
    for alias in aliases:
        name = normalize_entity_name(alias)
        if name not in names:
            names.append(name)
    normalized_curie = normalize_curie(curie) if curie is not None else None

    corpus = _corpus(store)
    curie_owner: str | None = None
    if normalized_curie is not None:
        key = identity_key("entity", {"type": entity_type, "curie": normalized_curie})
        assert key is not None
        owner = corpus.find_by_dedupe_key(key)
        if owner is not None:
            curie_owner = owner.id
    by_name = corpus.find_entities_by_names(entity_type, names)
    owners = set(by_name.values())

    if curie_owner is not None:
        others = owners - {curie_owner}
        if others:
            return EntityResolution(None, None, tuple(sorted({curie_owner, *others})))
        return EntityResolution(curie_owner, "curie", ())

    if normalized_curie is not None:
        # A new CURIE cannot take over a node that is only known by name.
        return EntityResolution(None, None, tuple(sorted(owners)))

    if not owners:
        return EntityResolution(None, None, ())
    if len(owners) > 1:
        return EntityResolution(None, None, tuple(sorted(owners)))

    owner_id = next(iter(owners))
    node = corpus.get(owner_id)
    stored_label = node.payload.get("label") if node is not None else None
    method = (
        "label"
        if isinstance(stored_label, str) and normalize_entity_name(stored_label) == normalized_label
        else "alias"
    )
    return EntityResolution(owner_id, method, ())


def _merge_entity(
    store: LiseStore,
    corpus: Any,
    resolution: EntityResolution,
    incoming: Mapping[str, Any],
    *,
    session_id: str,
    audit: str,
    run_id: str | None,
) -> tuple[str, str]:
    """Enrich a matched node, never overwriting the provenance already stored."""
    node_id = str(resolution.entity_id)
    label = str(incoming["label"])
    if resolution.method == "alias" and normalize_entity_name(label) not in corpus.names_of_entity(
        node_id
    ):
        # A hit on somebody else's alias cannot silently rename that node: the
        # new label and the alias may name two different things.
        raise EntityConflictError(
            f"entity {incoming['type']} {label!r} would rename node {node_id}: a human decides",
            (node_id,),
        )
    node = corpus.get(node_id)
    if node is None:
        raise ValidationError(f"resolved entity {node_id} no longer exists")
    merged = dict(node.payload)
    aliases = list(merged.get("aliases") or ())
    seen = set(canonical_entity_names(merged))
    for name in (*(incoming.get("aliases") or ()), label):
        normalized = normalize_entity_name(name)
        if normalized in seen:
            continue
        seen.add(normalized)
        aliases.append(name)
    merged["aliases"] = aliases
    for field in ("source", "license", "lineage"):
        if not merged.get(field) and incoming.get(field):
            merged[field] = incoming[field]
    body = canonical_payload("entity", merged)
    if body != node.payload:
        corpus.update_payload(node_id, body)
    store.add_audit(
        "agent", "attach_entity", session_id, audit or f"entity {node_id} reused", run_id
    )
    return node_id, str(resolution.method)


def ground_entity(
    store: LiseStore,
    entity_id: str,
    curie: str,
    *,
    session_id: str,
    run_id: str | None = None,
    source: str = "ontology",
) -> dict[str, Any]:
    """Give an existing entity node its ontology identity, once.

    The node keeps its local label and aliases; the CURIE becomes the identity
    key, so a later attachment that carries the same CURIE merges into this node
    even under a different spelling. A CURIE that already belongs to another
    node is a human decision: the function refuses instead of merging, because a
    wrong merge is a false identity in every future contradiction.
    """
    if not isinstance(source, str) or not source.strip():
        raise ValidationError("ground_entity needs a non-empty source")
    corpus = _corpus(store)
    with store.write_transaction():
        entity = corpus.get(entity_id)
        if entity is None or entity.kind != "entity":
            raise ValidationError(f"grounding {entity_id!r} is not an entity")
        normalized = normalize_curie(curie)
        current = entity.payload.get("curie")
        if isinstance(current, str) and current.strip():
            if normalize_curie(current) == normalized:
                return {"entity_id": entity_id, "curie": normalized, "status": "already"}
            raise ValidationError(
                f"entity {entity_id} is already grounded as {current}; grounding is not a rename"
            )
        owner_key = identity_key("entity", {"type": entity.payload["type"], "curie": normalized})
        owner = corpus.find_by_dedupe_key(owner_key) if owner_key is not None else None
        if owner is not None and owner.id != entity_id:
            raise EntityConflictError(
                f"curie {normalized} already belongs to {owner.id}: a human decides",
                (owner.id,),
            )
        body = dict(entity.payload)
        body["curie"] = normalized
        corpus.update_payload(entity_id, canonical_payload("entity", body))
        store.add_audit(
            "agent",
            "ground_entity",
            session_id,
            f"entity {entity_id} grounded as {normalized} ({source})",
            run_id,
        )
    return {"entity_id": entity_id, "curie": normalized, "status": "grounded"}


def attach_entity(
    store: LiseStore,
    entity: EntityNode,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
    lineage: Lineage | None = None,
    run_id: str | None = None,
) -> tuple[str, str]:
    """Attach one entity node, reusing a resolved node when there is one."""
    body = canonical_payload("entity", _with_lineage(_payload("entity", entity), lineage, run_id))
    corpus = _corpus(store)
    entity_type = str(body["type"])
    label = str(body["label"])
    try:
        with store.write_transaction():
            resolution = _resolve_body(store, body)
            if resolution.candidates:
                raise _entity_conflict(entity_type, label, resolution.candidates)
            if resolution.entity_id is not None:
                return _merge_entity(
                    store,
                    corpus,
                    resolution,
                    body,
                    session_id=session_id,
                    audit=audit,
                    run_id=run_id,
                )
            entity_id = corpus.add_entity(
                "entity",
                body,
                topic_id=topic_id,
                session_id=session_id,
                dedupe_key=identity_key("entity", body),
                run_id=run_id,
            )
            store.add_audit(
                "agent", "attach_entity", session_id, audit or f"entity {entity_id}", run_id
            )
            return entity_id, "curie" if body["curie"] else "label"
    except DuplicateKeyError as exc:
        # A concurrent writer won the dedupe race: resolve its row once more.
        resolution = _resolve_body(store, body)
        if resolution.candidates:
            raise _entity_conflict(entity_type, label, resolution.candidates) from exc
        if resolution.entity_id is None:
            raise
        with store.write_transaction():
            return _merge_entity(
                store,
                corpus,
                resolution,
                body,
                session_id=session_id,
                audit=audit,
                run_id=run_id,
            )


def link_mention(
    store: LiseStore,
    claim_id: str,
    entity_id: str,
    *,
    resolve_method: str,
    justification: str | None = None,
    confidence: float = 1.0,
    reviewer: str = "agent",
    session_id: str,
    audit: str = "",
    run_id: str | None = None,
) -> dict[str, Any]:
    """Link a claim to the entity its text mentions, with the edge's provenance.

    The justification defaults to the claim's quote and the source to its paper;
    neither is taken from the caller, so a mention cannot cite a foreign paper.
    Re-asserting the same edge is a no-op; a changed justification or resolve
    method appends a version.
    """
    if resolve_method not in RESOLVE_METHODS:
        raise ValidationError(
            f"unknown resolve_method {resolve_method!r}: expected one of {sorted(RESOLVE_METHODS)}"
        )
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValidationError(f"confidence {confidence!r} must be a number in 0.0..1.0")
    value = float(confidence)
    if not 0.0 <= value <= 1.0:
        raise ValidationError(f"confidence {confidence!r} is outside 0.0..1.0")
    corpus = _corpus(store)
    with store.write_transaction():
        entity = corpus.get(entity_id)
        if entity is None or entity.kind != "entity":
            raise ValidationError(f"mention target {entity_id!r} is not an entity")
        claim = corpus.get(claim_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"mention {claim_id!r} is not a claim")
        reason = (
            justification if justification is not None else str(claim.payload.get("quote") or "")
        ).strip()
        if not reason:
            raise ValidationError("link_mention needs a justification")
        paper_id = claim.payload.get("paper_id")
        if not isinstance(paper_id, str) or not paper_id:
            raise ValidationError(f"mention {claim_id!r} cites unknown paper {paper_id}")
        paper = _live_paper(store, paper_id, owner=f"claim {claim_id}")
        corpus.link(
            claim_id,
            entity_id,
            REL_CLAIM_ENTITY,
            justification=reason,
            source=paper_id,
            confidence=value,
            reviewer_id=reviewer,
            run_id=run_id,
            resolve_method=resolve_method,
            valid_from=published_day(paper.payload),
        )
        store.add_audit(
            "agent",
            "link_mention",
            session_id,
            audit or f"mention {entity_id} in {claim_id} by {resolve_method}",
            run_id,
        )
    return {
        "claim_id": claim_id,
        "entity_id": entity_id,
        "relation": REL_CLAIM_ENTITY,
        "resolve_method": resolve_method,
        "justification": reason,
        "confidence": value,
        "reviewer": reviewer,
    }


def expire_edges_of(
    store: LiseStore,
    paper_id: str,
    *,
    day: str,
    session_id: str,
    run_id: str | None = None,
    audit: str = "",
) -> int:
    """Close every latest edge this paper asserted, as of `day`.

    The paper's claims are found through their claim_of edges; each claim's
    outgoing edges, the claim_of edges themselves and the evidence edges that
    name this paper as their source are re-asserted with valid_to=day, so the
    append-only store records a new version rather than rewriting history. Already-closed edges are left alone. A legacy edge with
    no usable justification or source cannot be re-asserted: it is counted in
    the audit detail and left untouched. Returns the number of edges closed.
    """
    valid_to = _day(day, "day")
    with store.write_transaction():
        corpus = _corpus(store)
        paper = corpus.get(paper_id)
        if paper is None:
            raise ValidationError(f"expire_edges_of: unknown paper {paper_id!r}")
        if paper.kind != "paper":
            raise ValidationError(f"expire_edges_of: {paper_id!r} is not a paper")

        edges: list[Link] = []
        seen: set[tuple[str, str, str]] = set()

        def collect(edge: Link) -> None:
            key = (edge.src_id, edge.dst_id, edge.rel)
            if key not in seen:
                seen.add(key)
                edges.append(edge)

        for claim_of in corpus.links_to(paper_id, rel=REL_CLAIM_PAPER):
            claim_id = claim_of.src_id
            collect(claim_of)
            for edge in corpus.links_of(claim_id):
                collect(edge)
            # An evidence edge points at the claim and names this paper as its
            # source; a claim cited by another paper keeps that paper's edge.
            for edge in corpus.links_to(claim_id):
                if edge.source in (None, paper_id):
                    collect(edge)

        closed = 0
        skipped: list[str] = []
        for edge in edges:
            if edge.valid_to is not None:
                continue
            justification = edge.justification or ""
            source = edge.source or ""
            if not justification.strip() or not source.strip():
                skipped.append(f"{edge.src_id}->{edge.dst_id} {edge.rel}")
                continue
            corpus.link(
                edge.src_id,
                edge.dst_id,
                edge.rel,
                justification=justification,
                source=source,
                confidence=edge.confidence,
                reviewer_id=edge.reviewer_id,
                resolve_method=edge.resolve_method,
                run_id=run_id,
                valid_from=edge.valid_from,
                valid_to=valid_to,
            )
            closed += 1

        detail = audit or f"closed {closed} edges"
        if skipped:
            detail += f", skipped {len(skipped)} without provenance: {', '.join(skipped)}"
        store.add_audit("agent", "expire_edges_of", session_id, detail, run_id)
    return closed


def attach_method(
    store: LiseStore,
    method: Method,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
    lineage: Lineage | None = None,
    run_id: str | None = None,
) -> str:
    """Attach a method that cites an existing paper."""
    payload = _with_lineage(_payload("method", method), lineage, run_id)
    with store.write_transaction():
        _live_paper(store, method.paper_id, owner="method")
        entity_id = _corpus(store).add_entity(
            "method",
            payload,
            topic_id=topic_id,
            session_id=session_id,
            run_id=run_id,
        )
        store.add_audit(
            "agent", "attach_method", session_id, audit or f"method {entity_id}", run_id
        )
    return entity_id


def create_hypothesis(
    store: LiseStore,
    text: str,
    *,
    session_id: str,
    topic_id: str | None = None,
    note: str | None = None,
    lineage: Lineage | None = None,
    run_id: str | None = None,
    dedupe_key: str | None = None,
) -> str:
    """Open a hypothesis at version 1 with its first history row.

    A dedupe_key is only for candidate materialization: a repeated call with
    the same key returns the stored id instead of cloning the hypothesis.
    Without a key the duplicate behaviour is unchanged.
    """
    payload = _with_lineage(
        canonical_payload(
            "hypothesis", {"text": text, "status": "open", "version": 1, "note": note}
        ),
        lineage,
        run_id,
    )
    corpus = _corpus(store)
    try:
        with store.write_transaction():
            entity_id = corpus.add_entity(
                "hypothesis",
                payload,
                topic_id=topic_id,
                session_id=session_id,
                run_id=run_id,
                dedupe_key=dedupe_key,
            )
            corpus.add_hypothesis_version(
                entity_id,
                version=1,
                status="open",
                note=note,
                evidence_count=0,
                actor="agent",
                run_id=run_id,
            )
            store.add_audit(
                "agent", "create_hypothesis", session_id, f"hypothesis {entity_id}", run_id
            )
        return entity_id
    except DuplicateKeyError:
        if dedupe_key is None:
            raise
        existing = corpus.find_by_dedupe_key(dedupe_key)
        if existing is None:
            raise
        return str(existing.id)


def add_evidence(
    store: LiseStore,
    hypothesis_id: str,
    claim_id: str,
    *,
    relation: str = "supports",
    confidence: float = 1.0,
    certainty: str = "high",
    certainty_reasons: Iterable[str] = (),
    reviewer: str = "agent",
    justification: str,
    session_id: str,
    audit: str = "",
    run_id: str | None = None,
) -> dict[str, Any]:
    """Link a claim to a hypothesis; a repeated call appends a link version.

    A downgrade from high is only allowed with named GRADE-lite reasons; an
    unexplained downgrade is a provenance violation, not a lower score.
    """
    if relation not in EVIDENCE_RELATIONS:
        raise ValidationError(
            f"unknown evidence relation {relation!r}: expected one of {sorted(EVIDENCE_RELATIONS)}"
        )
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValidationError(f"confidence {confidence!r} must be a number in 0.0..1.0")
    value = float(confidence)
    if not 0.0 <= value <= 1.0:
        raise ValidationError(f"confidence {confidence!r} is outside 0.0..1.0")
    if certainty not in CERTAINTY_LEVELS:
        raise ValidationError(
            f"unknown certainty {certainty!r}: expected one of {list(CERTAINTY_LEVELS)}"
        )
    if isinstance(certainty_reasons, (str, bytes)):
        raise ValidationError("certainty_reasons must be an iterable of reason codes")
    reasons = sorted(set(certainty_reasons))
    for reason_code in reasons:
        if reason_code not in CERTAINTY_REASONS:
            raise ValidationError(
                f"unknown certainty reason {reason_code!r}: "
                f"expected one of {sorted(CERTAINTY_REASONS)}"
            )
    if certainty == "high" and reasons:
        raise ValidationError("high certainty cannot carry downgrade reasons")
    if certainty != "high" and not reasons:
        raise ValidationError(f"certainty {certainty!r} needs at least one reason")
    reason = justification.strip()
    if not reason:
        raise ValidationError("add_evidence needs a justification")

    with store.write_transaction():
        corpus = _corpus(store)
        hypothesis = corpus.get(hypothesis_id)
        if hypothesis is None or hypothesis.kind != "hypothesis":
            raise ValidationError(f"unknown hypothesis {hypothesis_id!r}")
        status = hypothesis.payload.get("status")
        if status in CLOSING_STATUSES:
            raise ValidationError(
                f"hypothesis {hypothesis_id} is {status}: reopen it before adding evidence,"
                " otherwise the recorded verdict and its evidence count drift apart"
            )
        claim = corpus.get(claim_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"evidence {claim_id!r} is not a claim")
        paper_id = claim.payload.get("paper_id")
        if not isinstance(paper_id, str):
            raise ValidationError(f"evidence {claim_id!r} cites unknown paper {paper_id}")
        paper = _live_paper(store, paper_id, owner=f"claim {claim_id}")
        corpus.link(
            hypothesis_id,
            claim_id,
            relation,
            justification=reason,
            source=paper_id,
            confidence=value,
            reviewer_id=reviewer,
            run_id=run_id,
            valid_from=published_day(paper.payload),
            certainty=certainty,
            certainty_reasons=json.dumps(reasons, ensure_ascii=False),
        )
        store.add_audit(
            "agent",
            "add_evidence",
            session_id,
            audit or f"evidence {claim_id} {relation} {hypothesis_id}",
            run_id,
        )
    return {
        "hypothesis_id": hypothesis_id,
        "claim_id": claim_id,
        "relation": relation,
        "confidence": value,
        "certainty": certainty,
        "certainty_reasons": reasons,
        "reviewer": reviewer,
        "justification": reason,
    }


def _verified_evidence(store: LiseStore, hypothesis_id: str) -> list[dict[str, Any]]:
    """Recheck every evidence edge and return the rendered evidence rows."""
    rows, claims, papers = _evidence_rows(store, hypothesis_id)
    for item in rows:
        claim_id = str(item["claim_id"])
        claim = claims.get(claim_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"evidence {claim_id} does not exist")
        paper_id = item["paper_id"]
        paper = papers.get(paper_id) if isinstance(paper_id, str) else None
        if paper is None or paper.kind != "paper":
            raise ValidationError(f"evidence {claim_id} cites unknown paper {paper_id}")
        if paper.payload.get("is_retracted"):
            raise ValidationError(f"evidence {claim_id} cites retracted paper {paper_id}")
    return rows


def update_hypothesis(
    store: LiseStore,
    hypothesis_id: str,
    *,
    status: str,
    note: str | None = None,
    blocked_reason: str | None = None,
    session_id: str,
    actor: str = "agent",
    run_id: str | None = None,
) -> dict[str, Any]:
    """Append one status version, after validating the closing evidence."""
    corpus = _corpus(store)
    with store.write_transaction():
        entity = corpus.get(hypothesis_id)
        if entity is None or entity.kind != "hypothesis":
            raise ValidationError(f"unknown hypothesis {hypothesis_id!r}")
        if status not in HYPOTHESIS_STATUSES:
            raise ValidationError(
                f"unknown hypothesis status {status!r}: "
                f"expected one of {sorted(HYPOTHESIS_STATUSES)}"
            )
        if status == "blocked":
            if blocked_reason is None or not blocked_reason.strip():
                raise ValidationError("a blocked hypothesis needs a blocked_reason")
            reason: str | None = blocked_reason.strip()
        else:
            if blocked_reason is not None:
                raise ValidationError("only a blocked hypothesis carries a blocked_reason")
            reason = None

        if status in CLOSING_STATUSES:
            needed = "supports" if status == "supported" else "refutes"
            if not [link for link in corpus.links_of(hypothesis_id) if link.rel == needed]:
                raise ValidationError(f"a {status} hypothesis needs at least one {needed} relation")
            evidence = _verified_evidence(store, hypothesis_id)
        else:
            evidence = evidence_of(store, hypothesis_id)

        version = int(entity.payload.get("version", 1)) + 1
        corpus.update_payload(
            hypothesis_id,
            {
                **entity.payload,
                "status": status,
                "version": version,
                "note": note,
                "blocked_reason": reason,
            },
        )
        corpus.add_hypothesis_version(
            hypothesis_id,
            version=version,
            status=status,
            note=note,
            evidence_count=len(evidence),
            actor=actor,
            run_id=run_id,
        )
        store.add_audit(
            actor,
            "update_hypothesis",
            session_id,
            f"hypothesis {hypothesis_id} {status} v{version}",
            run_id,
        )
    return {
        "hypothesis_id": hypothesis_id,
        "status": status,
        "version": version,
        "note": note,
        "blocked_reason": reason,
        "evidence": evidence,
        "evidence_count": len(evidence),
    }


def hypothesis_history(store: LiseStore, hypothesis_id: str) -> list[dict[str, Any]]:
    """Return the append-only version history, oldest first."""
    return list(_corpus(store).hypothesis_versions(hypothesis_id))


def _evidence_rows(
    store: LiseStore,
    hypothesis_id: str,
) -> tuple[list[dict[str, Any]], dict[str, CorpusEntity], dict[str, CorpusEntity]]:
    """Read every evidence edge of a hypothesis in a bounded number of queries.

    A hypothesis with a hundred evidence edges must not cost two hundred
    queries: the claims and their papers are fetched in two batched reads.
    """
    corpus = _corpus(store)
    links = [
        link
        for link in corpus.links_of(hypothesis_id)
        if link.rel in DIRECTIONAL_EVIDENCE_RELATIONS
    ]
    if not links:
        return [], {}, {}
    claims = corpus.get_many([link.dst_id for link in links])
    paper_ids: list[str] = []
    for claim_row in claims.values():
        paper_id = claim_row.payload.get("paper_id")
        if isinstance(paper_id, str):
            paper_ids.append(paper_id)
    papers = corpus.get_many(paper_ids)
    result: list[dict[str, Any]] = []
    for link in links:
        claim = claims.get(link.dst_id)
        claim_payload = claim.payload if claim is not None and claim.kind == "claim" else {}
        paper_id = claim_payload.get("paper_id")
        paper = papers.get(paper_id) if isinstance(paper_id, str) else None
        paper_payload = paper.payload if paper is not None and paper.kind == "paper" else {}
        result.append(
            {
                "claim_id": link.dst_id,
                "relation": link.rel,
                "confidence": link.confidence,
                "certainty": link.certainty,
                "certainty_reasons": json.loads(link.certainty_reasons),
                "reviewer_id": link.reviewer_id,
                "created_at": link.created_at,
                "version": link.version,
                "run_id": link.run_id,
                "justification": link.justification,
                "source": link.source,
                "resolve_method": link.resolve_method,
                "citation_token": claim_payload.get("citation_token"),
                "paper_id": paper_id,
                "paper_title": paper_payload.get("title"),
                "locator": claim_payload.get("locator"),
                "quote_offsets": claim_payload.get("quote_offsets"),
                "is_retracted": paper_payload.get("is_retracted"),
                "artifact_sha256": paper_payload.get("artifact_sha256"),
            }
        )
    return result, claims, papers


def citation_outcome(
    claim: CorpusEntity,
    paper: CorpusEntity | None,
    *,
    label: str = "claim",
    artifact_store: ArtifactStore | None = None,
    require_artifact: bool = True,
    text_cache: MutableMapping[str, tuple[str, str] | None] | None = None,
) -> tuple[str, tuple[str, ...]]:
    """(outcome, every reason this claim cannot be cited).

    The outcome is the first failure in the order below; the problems keep that
    same order so a reader sees everything wrong with one citation at once. A
    shared text_cache reads and hashes each artifact only once per run.
    """
    payload = claim.payload
    paper_id = payload.get("paper_id")
    if paper is None or paper.kind != "paper":
        return "unknown_paper", (f"{label} {claim.id} cites unknown paper {paper_id}",)

    outcome = "verified"
    problems: list[str] = []
    if paper.payload.get("is_retracted"):
        problems.append(f"{label} {claim.id} cites retracted paper {paper.id}")
        outcome = "retracted_paper"

    token = payload.get("citation_token")
    offsets = payload.get("quote_offsets")
    quote = payload.get("quote")
    span: tuple[int, int] | None = None
    if isinstance(offsets, (list, tuple)) and len(offsets) == 2:
        try:
            span = (int(offsets[0]), int(offsets[1]))
        except (TypeError, ValueError):
            span = None
    if not token:
        problems.append(f"{label} {claim.id} has no citation token")
        if outcome == "verified":
            outcome = "token_mismatch"
    if span is None:
        problems.append(f"{label} {claim.id} has no quote offsets")
        if outcome == "verified":
            outcome = "offset_mismatch"
    elif token and token != citation_token(str(paper_id), span, str(quote)):
        problems.append(f"{label} {claim.id} citation token does not match its span")
        if outcome == "verified":
            outcome = "token_mismatch"

    sha = paper.payload.get("artifact_sha256")
    if not isinstance(sha, str) or not sha:
        if require_artifact:
            problems.append(
                f"{label} {claim.id} cites paper {paper.id} without an artifact:"
                " the quote was never checked against the text"
            )
            if outcome == "verified":
                outcome = "no_artifact_declared"
        return outcome, tuple(problems)
    if artifact_store is None:
        problems.append(
            f"{label} {claim.id} cites paper {paper.id} whose artifact {sha} was not checked"
        )
        if outcome == "verified":
            outcome = "artifact_unchecked"
        return outcome, tuple(problems)

    cache = text_cache if text_cache is not None else {}
    if sha not in cache:
        try:
            raw = artifact_store.get(sha)
        except LookupError:
            cache[sha] = None
        else:
            text = normalize_text(raw)
            cache[sha] = (text, sha256_of(text))
    cached = cache[sha]
    if cached is None:
        problems.append(f"{label} {claim.id} artifact {sha} is missing")
        if outcome == "verified":
            outcome = "artifact_missing"
        return outcome, tuple(problems)
    text, digest = cached
    if digest != sha:
        # Report the broken digest and still check the span: both facts help a
        # reader decide whether the store or the quote is at fault.
        problems.append(
            f"{label} {claim.id} artifact {sha} does not hash to its sha256 digest ({digest})"
        )
        if outcome == "verified":
            outcome = "artifact_digest_mismatch"
    if span is not None:
        problem = check_quote(text, span, str(quote))
        if problem is not None:
            problems.append(f"{label} {claim.id} quote does not match artifact {sha}: {problem}")
            if outcome == "verified":
                outcome = "offset_mismatch"
    return outcome, tuple(problems)


def evidence_of(store: LiseStore, hypothesis_id: str) -> list[dict[str, Any]]:
    """Render the evidence edges of a hypothesis with their citation data."""
    return _evidence_rows(store, hypothesis_id)[0]


def citecheck(
    store: LiseStore,
    hypothesis_id: str,
    *,
    artifact_store: ArtifactStore | None = None,
    require_artifact: bool = True,
    require_edge_provenance: bool = False,
) -> CiteCheck:
    """Check that every evidence edge still resolves to a citable claim.

    With an artifact store the check goes further than resolution: the quote
    must read exactly at its offsets in the paper text. A paper without an
    artifact cannot carry verified evidence, so citing one fails by default;
    `require_artifact=False` reads an inherited corpus without claiming it is
    proven. Stricter callers can also require every edge to carry a
    justification and a source; legacy v3 edges have neither, so that check
    stays opt-in.
    """
    evidence, claims, papers = _evidence_rows(store, hypothesis_id)
    problems: list[str] = []
    # A hypothesis usually cites one paper many times. Reading and hashing the
    # same artifact once per edge makes citecheck O(edges x text) instead of
    # O(papers x text); the cache is per call, so a changed file is still read
    # on the next check.
    text_cache: dict[str, tuple[str, str] | None] = {}
    if not evidence:
        problems.append("the hypothesis cites no evidence")
    for item in evidence:
        claim_id = str(item["claim_id"])
        claim = claims.get(claim_id)
        if claim is None or claim.kind != "claim":
            problems.append(f"evidence {claim_id} does not exist")
            continue
        paper_id = item["paper_id"]
        paper = papers.get(paper_id) if isinstance(paper_id, str) else None
        outcome, citation_problems = citation_outcome(
            claim,
            paper,
            label="evidence",
            artifact_store=artifact_store,
            require_artifact=require_artifact,
            text_cache=text_cache,
        )
        if outcome == "unknown_paper":
            problems.extend(citation_problems)
            continue
        # Citecheck has always printed the retraction verdict before the edge
        # checks and every other citation problem after them.
        if outcome == "retracted_paper":
            problems.append(citation_problems[0])
            citation_problems = citation_problems[1:]
        source = item["source"]
        if source is not None and source != paper_id:
            problems.append(
                f"evidence {claim_id} edge source {source} does not match its paper {paper_id}"
            )
        if require_edge_provenance:
            if not item["justification"]:
                problems.append(f"evidence {claim_id} edge has no justification")
            if not source:
                problems.append(f"evidence {claim_id} edge has no source")
        problems.extend(citation_problems)
    return CiteCheck(
        hypothesis_id=hypothesis_id,
        ok=not problems,
        problems=tuple(problems),
        evidence=tuple(evidence),
    )


def list_entities(
    store: LiseStore,
    *,
    session_id: str | None = None,
    topic_id: str | None = None,
    kind: str | None = None,
    limit: int = 50,
    offset: int = 0,
    before_id: str | None = None,
    published_before: str | None = None,
) -> list[dict[str, Any]]:
    """List one page of matching entities, newest first.

    ``before_id`` continues from the id of the last row of the previous page and
    replaces ``offset``, so paging stays flat instead of rescanning the prefix.
    """
    entities = _corpus(store).page(
        kind=kind,
        topic_id=topic_id,
        session_id=session_id,
        limit=limit,
        offset=offset,
        before_id=before_id,
        published_before=published_before,
    )
    return [
        {
            "id": entity.id,
            "kind": entity.kind,
            "topic_id": entity.topic_id,
            "session_id": entity.session_id,
            "created_at": entity.created_at,
            "payload": entity.payload,
        }
        for entity in entities
    ]


def _claim_run_id(store: LiseStore, claim_id: str) -> str | None:
    """Resolve the run a verdict belongs to from the claim's own lineage."""
    claim = _corpus(store).get(claim_id)
    if claim is None:
        raise ValidationError(f"unknown claim {claim_id!r}")
    if claim.kind != "claim":
        raise ValidationError(f"feedback target {claim_id!r} is not a claim")
    lineage = claim.payload.get("lineage")
    if not isinstance(lineage, Mapping):
        return None
    run_id = lineage.get("run_id")
    return run_id if isinstance(run_id, str) and run_id else None


def record_feedback(
    store: LiseStore,
    claim_id: str,
    verdict: str,
    note: str | None = None,
    run_id: str | None = None,
) -> Feedback:
    """Append one researcher verdict on an existing claim.

    A claim that does not exist is refused: feedback on a hallucinated id would
    be worse than no feedback. Without an explicit run_id the verdict inherits
    the run recorded in the claim's lineage, so a run's feedback can be read
    back without the client having to remember it.
    """
    if verdict not in FEEDBACK_VERDICTS:
        raise ValidationError(f"verdict {verdict!r} must be one of {FEEDBACK_VERDICTS}")
    if note is not None:
        if not isinstance(note, str):
            raise ValidationError("feedback note must be a string or None")
        if len(note) > MAX_FEEDBACK_NOTE_CHARS:
            raise ValidationError(
                f"feedback note is {len(note)} characters; the limit is {MAX_FEEDBACK_NOTE_CHARS}"
            )
    inherited = _claim_run_id(store, claim_id)
    return _corpus(store).add_feedback(
        claim_id, verdict, note=note, run_id=inherited if run_id is None else run_id
    )


def list_feedback(
    store: LiseStore, run_id: str | None = None, claim_id: str | None = None
) -> list[Feedback]:
    """Return verdicts, oldest first, optionally scoped to a run or a claim."""
    return _corpus(store).feedback(run_id=run_id, claim_id=claim_id)
