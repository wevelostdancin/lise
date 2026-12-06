"""Ground corpus names to CURIEs: offline, deterministic, never guessing.

A name that could be two things is reported as ambiguous with both candidates;
picking one silently would merge an interleukin with its receptor, so the code
has no branch that does it. Entity type and organism hints are the caller's,
the article's own abbreviations are the caller's too - grounding adds no
knowledge the corpus did not supply.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lise.kernel import LiseStore
from lise.matching import match_form
from lise.models import CorpusEntity, ValidationError
from lise.service import REL_CLAIM_PAPER
from lise.store import CorpusStore
from lise_ontology.schema import SCHEMA_VERSION, connect_ontology

GroundingStatus = Literal["matched", "ambiguous", "unmatched"]

_PAGE_SIZE = 500


@dataclass(frozen=True)
class GroundingResult:
    """What one name resolved to, or why it did not."""

    status: GroundingStatus
    curie: str | None
    label: str
    ontology: str
    candidates: tuple[str, ...]
    #: The ontology's own type for a matched term; empty when unmatched.
    entity_type: str = ""


@dataclass(frozen=True)
class GroundingBatchReport:
    """One grounding pass over a corpus scope."""

    checked: int
    matched: int
    ambiguous: int
    unmatched: int
    resolved: Mapping[str, str]


class OntologyGrounder:
    """Query the local index; every answer is a lookup, never a network call."""

    def __init__(self, db_path: str | Path) -> None:
        path = Path(db_path)
        if not path.is_file():
            raise ValidationError(f"ontology database {path} does not exist")
        self._path = path
        self._conn = connect_ontology(path)
        row = self._conn.execute(
            "SELECT value FROM ontology_meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None or int(row[0]) != SCHEMA_VERSION:
            self._conn.close()
            raise ValidationError(
                f"{path} is not a version {SCHEMA_VERSION} ontology index; rebuild it"
            )

    def __enter__(self) -> OntologyGrounder:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    @property
    def terms(self) -> int:
        """How many (form, curie) rows the index holds."""
        row = self._conn.execute("SELECT COUNT(*) FROM ontology_terms").fetchone()
        return int(row[0])

    def _rows(
        self,
        name: str,
        *,
        entity_type: str | None,
        organism_hint: str | None,
    ) -> list[sqlite3.Row]:
        form = match_form(name)
        if not form:
            return []
        rows = self._conn.execute(
            "SELECT form, label, curie, ontology, entity_type, organism, synonym"
            " FROM ontology_terms WHERE form = ?",
            (form,),
        ).fetchall()
        if entity_type:
            wanted_type = entity_type.strip().casefold()
            rows = [
                row
                for row in rows
                if not row["entity_type"] or str(row["entity_type"]).casefold() == wanted_type
            ]
        if organism_hint:
            wanted = organism_hint.casefold()
            rows = [
                row
                for row in rows
                if not row["organism"] or str(row["organism"]).casefold() == wanted
            ]
        return rows

    def ground(
        self,
        name: str,
        *,
        entity_type: str | None = None,
        organism_hint: str | None = None,
        local_abbrevs: Mapping[str, str] | None = None,
    ) -> GroundingResult:
        """Resolve one name; ambiguity is reported, never silently decided.

        Args:
            name: The name as the corpus spells it.
            entity_type: Restricts to gene/protein/chemical/... rows; empty
                entity types act as wildcards.
            organism_hint: Restricts by the article's species, e.g. "mouse".
            local_abbrevs: The article's own abbreviation table; it is expanded
                before the query, and the original spelling is tried second.
        """
        spellings: list[str] = [name]
        if local_abbrevs is not None:
            expanded = local_abbrevs.get(name)
            if expanded and expanded != name:
                spellings.insert(0, expanded)
        rows: Sequence[sqlite3.Row] = []
        for spelling in spellings:
            rows = self._rows(spelling, entity_type=entity_type, organism_hint=organism_hint)
            if rows:
                break
        curies = sorted({str(row["curie"]) for row in rows})
        if not curies:
            return GroundingResult(
                status="unmatched", curie=None, label=name, ontology="", candidates=()
            )
        if len(curies) > 1:
            return GroundingResult(
                status="ambiguous",
                curie=None,
                label=name,
                ontology="",
                candidates=tuple(curies),
            )
        chosen = next(row for row in rows if str(row["curie"]) == curies[0])
        return GroundingResult(
            status="matched",
            curie=curies[0],
            label=str(chosen["label"]),
            ontology=str(chosen["ontology"]),
            candidates=(),
            entity_type=str(chosen["entity_type"] or ""),
        )

    def ground_corpus(
        self,
        store: LiseStore,
        *,
        topic_id: str | None = None,
        run_id: str | None = None,
    ) -> GroundingBatchReport:
        """Ground entity nodes in scope and write the resolved CURIEs.

        With a run_id the scope narrows to the facet values of that run's
        claims: grounding a whole corpus from one run would resolve entities
        the run never read. Without a run_id the legacy corpus-wide pass is
        unchanged.
        """
        corpus = store.corpus()
        entities = _entities_in_scope(corpus, topic_id=topic_id)
        if run_id is not None:
            labels = _run_claim_labels(store, run_id)
            entities = [
                entity for entity in entities if str(entity.payload.get("label") or "") in labels
            ]
        matched = ambiguous = unmatched = 0
        resolved: dict[str, str] = {}
        for entity in entities:
            payload = entity.payload
            result = self.ground(
                str(payload.get("label") or ""),
                entity_type=str(payload.get("type") or "") or None,
            )
            if result.status == "matched":
                matched += 1
                assert result.curie is not None
                existing = payload.get("curie")
                if not existing:
                    corpus.update_payload(entity.id, {**payload, "curie": result.curie})
                    resolved[entity.id] = result.curie
                elif existing == result.curie:
                    resolved[entity.id] = result.curie
                # An existing different CURIE is not overwritten and not
                # reported as resolved: the grounder does not silently rewrite
                # another pass's decision.
            elif result.status == "ambiguous":
                ambiguous += 1
            else:
                unmatched += 1
        return GroundingBatchReport(
            checked=len(entities),
            matched=matched,
            ambiguous=ambiguous,
            unmatched=unmatched,
            resolved=resolved,
        )


def _run_claim_labels(store: LiseStore, run_id: str) -> set[str]:
    """Facet values written by one run; other runs' claims are not its scope."""
    with store.locked() as conn:
        rows = conn.execute(
            "SELECT src_id FROM corpus_links WHERE rel = ? AND run_id = ?",
            (REL_CLAIM_PAPER, run_id),
        ).fetchall()
    claims = store.corpus().get_many([str(row["src_id"]) for row in rows])
    labels: set[str] = set()
    for claim in claims.values():
        facets = claim.payload.get("facets")
        if not isinstance(facets, Mapping):
            continue
        for key in ("system", "intervention", "outcome"):
            value = facets.get(key)
            if isinstance(value, str) and value.strip():
                labels.add(value.strip())
    return labels


def _entities_in_scope(corpus: CorpusStore, *, topic_id: str | None) -> list[CorpusEntity]:
    entities: list[CorpusEntity] = []
    cursor: str | None = None
    while True:
        batch = corpus.page(kind="entity", topic_id=topic_id, limit=_PAGE_SIZE, before_id=cursor)
        entities.extend(batch)
        if len(batch) < _PAGE_SIZE:
            return entities
        cursor = batch[-1].id
