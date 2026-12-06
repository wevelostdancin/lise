"""Planner and Tier0: fix the plan, then split the pool by what memory knows.

The planner is deterministic: the same question yields the same plan, which is
written into the manifest before any model call. Tier0 reads the coverage
ledger once for the whole pool, so a re-run over the same lake does not repeat
work the corpus already paid for.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from lise.domains import get_domain_pack
from lise.models import ValidationError
from lise.store import CorpusStore
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.models import ResearchPlan, ResearchQuery
from lise_swarm.prisma_log import SelectionEntry

__all__ = ["PoolSplit", "QueryPlanner", "Tier0Selector"]

_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "does",
        "with",
        "from",
        "what",
        "which",
        "into",
        "over",
        "versus",
        "vs",
        "for",
        "are",
        "is",
        "of",
        "in",
        "on",
        "to",
    }
)


def _window_text(year_from: int | None, year_to: int | None) -> str:
    if year_from is None and year_to is None:
        return "any publication year"
    return f"published {year_from if year_from is not None else '...'}..{year_to if year_to is not None else '...'}"


def _terms(text: str) -> list[str]:
    """Content tokens of a phrase: lowercased, stopwords dropped."""
    return [
        token.lower()
        for token in _TOKEN.findall(text)
        if len(token) > 2 and token.lower() not in _STOPWORDS
    ]


@dataclass(frozen=True)
class PoolSplit:
    """The three streams of Tier0 plus the exclusions the log must keep."""

    covered: tuple[str, ...] = ()
    abstract_only: tuple[str, ...] = ()
    fresh: tuple[str, ...] = ()
    deep_read: tuple[str, ...] = ()
    zoom_candidates: tuple[tuple[str, str], ...] = ()
    excluded_retracted: tuple[str, ...] = ()
    excluded_year: tuple[str, ...] = ()
    decisions: tuple[SelectionEntry, ...] = field(default=())


class QueryPlanner:
    """Turn one question into the deterministic plan the manifest stores."""

    def build(
        self, query: ResearchQuery, *, grounder: OntologyGrounder | None = None
    ) -> ResearchPlan:
        question = " ".join(query.question.split())
        if not question:
            raise ValidationError("a research question must be non-empty")
        pack = get_domain_pack(query.domain)
        terms = _terms(question)
        expanded = list(terms)
        entities: list[str] = []
        if grounder is not None:
            for term in terms:
                result = grounder.ground(term)
                if result.status == "matched" and result.curie:
                    entities.append(result.curie)
                    expanded.extend(_terms(result.label))
        inclusion = (
            f"domain: {pack.id}",
            "not retracted",
            _window_text(query.year_from, query.year_to),
            "study type in: " + ", ".join(sorted(pack.study_types)),
        )
        exclusion = (
            "retracted",
            "outside the year window",
            "study type outside the domain pack",
        )
        return ResearchPlan(
            question=question,
            domain=query.domain,
            year_from=query.year_from,
            year_to=query.year_to,
            terms=tuple(dict.fromkeys(expanded)),
            entities=tuple(dict.fromkeys(entities)),
            inclusion=inclusion,
            exclusion=exclusion,
            max_abstracts=query.max_abstracts,
            max_fulltexts=query.max_fulltexts,
            token_budget=query.token_budget,
        )


class Tier0Selector:
    """Split a pool into memorised, abstract-only, fresh and deep-read streams."""

    def __init__(self, corpus: CorpusStore) -> None:
        self._corpus = corpus

    def split(
        self,
        paper_ids: Sequence[str],
        *,
        domain: str = "biomed",
        year_from: int | None = None,
        year_to: int | None = None,
        zoom_terms: Sequence[str] = (),
        zoom_limit: int = 20,
    ) -> PoolSplit:
        """One coverage query decides what to skip and what to read."""
        ids = list(dict.fromkeys(str(paper_id) for paper_id in paper_ids))
        if not ids:
            return PoolSplit()
        rows = self._corpus.get_many(ids)
        coverage = self._corpus.coverage_of_many(ids, domain=domain)
        covered: list[str] = []
        abstract_only: list[str] = []
        fresh: list[str] = []
        deep_read: list[str] = []
        retired: list[str] = []
        out_of_window: list[str] = []
        decisions: list[SelectionEntry] = []
        for paper_id in ids:
            row = rows.get(paper_id)
            if row is None:
                continue
            payload = row.payload
            decisions.append(SelectionEntry(paper_id, "pool"))
            if payload.get("is_retracted"):
                retired.append(paper_id)
                decisions.append(SelectionEntry(paper_id, "excluded_retracted", reason="retracted"))
                continue
            year = payload.get("year")
            if isinstance(year, int):
                if year_from is not None and year < year_from:
                    out_of_window.append(paper_id)
                    decisions.append(
                        SelectionEntry(paper_id, "excluded_year", reason=f"year {year}")
                    )
                    continue
                if year_to is not None and year > year_to:
                    out_of_window.append(paper_id)
                    decisions.append(
                        SelectionEntry(paper_id, "excluded_year", reason=f"year {year}")
                    )
                    continue
            passes = coverage.get(paper_id, [])
            if any(record.pass_kind == "canonical_fulltext" for record in passes):
                covered.append(paper_id)
                decisions.append(
                    SelectionEntry(paper_id, "excluded_covered", reason="canonical_fulltext")
                )
            elif any(record.pass_kind == "abstract_triage" for record in passes):
                abstract_only.append(paper_id)
                decisions.append(
                    SelectionEntry(paper_id, "excluded_covered", reason="abstract_triage")
                )
                deep_read.append(paper_id)
            else:
                fresh.append(paper_id)
                deep_read.append(paper_id)
        zoom: list[tuple[str, str]] = []
        if zoom_terms and covered:
            # The block search takes one phrase; a narrow query is a set of
            # terms, so each term is searched and the hits are merged by locator.
            # A block a previous run already zoomed is not read again: the same
            # memory rule the deep read follows has to hold for sections too.
            read_blocks = {
                (paper_id, record.scope_key)
                for paper_id in covered
                for record in coverage.get(paper_id, [])
                if record.pass_kind == "section_zoom"
            }
            seen: set[tuple[str, str]] = set()
            ranked: list[tuple[float, str, str]] = []
            for term in dict.fromkeys(str(item) for item in zoom_terms if str(item).strip()):
                for hit in self._corpus.search_paper_blocks(
                    term, paper_ids=covered, limit=zoom_limit
                ):
                    key = (hit.paper_id, hit.locator)
                    if key in seen or key in read_blocks:
                        continue
                    seen.add(key)
                    ranked.append((hit.rank, hit.paper_id, hit.locator))
            ranked.sort()
            zoom = [(paper_id, locator) for _rank, paper_id, locator in ranked[:zoom_limit]]
            for paper_id, locator in zoom:
                decisions.append(SelectionEntry(paper_id, "section_zoom", reason=locator))
        return PoolSplit(
            covered=tuple(covered),
            abstract_only=tuple(abstract_only),
            fresh=tuple(fresh),
            deep_read=tuple(deep_read),
            zoom_candidates=tuple(zoom),
            excluded_retracted=tuple(retired),
            excluded_year=tuple(out_of_window),
            decisions=tuple(decisions),
        )
