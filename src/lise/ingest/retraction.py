"""Retraction and correction checking: three-valued, sourced, and auditable.

A boolean "is_retracted" is not enough for an evidence store. If a source is
down, the honest answer is "unknown", not "clean"; if one source says retracted
and another says nothing, the retraction stands. This module turns the source
flags into a verdict that names what was checked, what failed, which notices
were seen, and when the check happened, and it writes that evidence as a
content-addressed artifact plus an append-only audit row.

The watcher is also the only writer of the paper's retraction fields: a source
flag during ingest is a hint, not a check.

Checks run in two phases. Batched sources answer about the whole set at once and
run first; the deferred, one-request-per-identifier sources (Crossref resolves a
single DOI per request) are asked only about the papers the batch could not
clear. A clean batched answer is final, so it costs no per-DOI request; a gap, a
failure or a positive signal still gets a second opinion, and only the sources
actually consulted are recorded in ``sources_checked``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from lise.artifacts import ArtifactStore
from lise.ingest.records import SourceId
from lise.ingest.sources.base import FetchOutcome, SourceAdapter
from lise.kernel import LiseStore
from lise.models import canonical_identifiers

__all__ = [
    "DEFAULT_RETRACTION_SOURCES",
    "DEFERRED_SOURCES",
    "RetractionReport",
    "RetractionSignal",
    "RetractionVerdict",
    "RetractionWatcher",
]

#: Sources consulted by default, in priority order. A source that does not know
#: an identifier answers "not found", which is a gap, not a clean bill.
DEFAULT_RETRACTION_SOURCES: tuple[str, ...] = ("openalex", "crossref", "pubmed", "europepmc")

#: Sources that cost one request per identifier: they are deferred to a second
#: phase and asked only about the papers the batched sources could not clear.
DEFERRED_SOURCES: tuple[str, ...] = ("crossref",)

#: How long a check stays fresh before a recheck is due.
DEFAULT_MAX_AGE = 7 * 24 * 3600

_ID_SCHEMES: tuple[str, ...] = ("pmid", "doi", "pmcid", "openalex_id", "arxiv")


def _now() -> datetime:
    return datetime.now(UTC)


def _dedupe(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))


def _canonical(payload: Mapping[str, object]) -> str:
    return json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@dataclass(frozen=True)
class RetractionSignal:
    """What one source said about one paper."""

    source: str
    #: "retracted", "clean", "not_found" or "error".
    status: str
    notices: tuple[str, ...] = ()
    corrections: tuple[str, ...] = ()
    concerns: tuple[str, ...] = ()
    problem: str = ""


@dataclass(frozen=True)
class RetractionVerdict:
    """The aggregated, dated answer of all consulted sources."""

    #: "retracted", "clean" or "unknown".
    status: str
    checked_at: str
    signals: tuple[RetractionSignal, ...]
    sources_checked: tuple[str, ...]
    sources_failed: tuple[str, ...]
    notices: tuple[str, ...]
    corrections: tuple[str, ...]
    concerns: tuple[str, ...]
    disputed: bool = False

    def is_retracted(self) -> bool:
        """Whether the verdict is a confirmed retraction."""
        return self.status == "retracted"

    def as_dict(self) -> dict[str, object]:
        """A JSON-friendly report, stored as the evidence artifact."""
        return {
            "schema": "lise.retraction/1",
            "status": self.status,
            "checked_at": self.checked_at,
            "sources_checked": list(self.sources_checked),
            "sources_failed": list(self.sources_failed),
            "notices": list(self.notices),
            "corrections": list(self.corrections),
            "concerns": list(self.concerns),
            "disputed": self.disputed,
            "signals": [
                {
                    "source": signal.source,
                    "status": signal.status,
                    "notices": list(signal.notices),
                    "corrections": list(signal.corrections),
                    "concerns": list(signal.concerns),
                    "problem": signal.problem,
                }
                for signal in self.signals
            ],
        }


@dataclass(frozen=True)
class RetractionReport:
    """What a corpus recheck touched and concluded."""

    scanned: int
    checked: int
    retracted: int
    clean: int
    unknown: int
    actions: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, object]:
        """A JSON-friendly summary."""
        return {
            "scanned": self.scanned,
            "checked": self.checked,
            "retracted": self.retracted,
            "clean": self.clean,
            "unknown": self.unknown,
            "actions": [
                {"paper_id": paper_id, "action": action} for paper_id, action in self.actions
            ],
        }


class RetractionWatcher:
    """Checks retraction state against several sources and records the evidence."""

    def __init__(
        self,
        adapters: Mapping[str, SourceAdapter],
        *,
        sources: Sequence[str] = DEFAULT_RETRACTION_SOURCES,
    ) -> None:
        self._adapters = dict(adapters)
        self._sources = tuple(name for name in sources if name in self._adapters)

    def check(
        self, identifiers: Mapping[str, str], *, now: datetime | None = None
    ) -> RetractionVerdict:
        """Check one paper and return its dated verdict."""
        return self.check_many([identifiers], now=now)[0]

    def check_many(
        self, identifiers: Sequence[Mapping[str, str]], *, now: datetime | None = None
    ) -> list[RetractionVerdict]:
        """Check several papers, batching each source once across all of them.

        Batched sources run first; the deferred ones are asked only about the
        papers the batch could not clear, so a clean answer costs no per-identifier
        request while a gap still gets a second opinion.
        """
        moment = now or _now()
        per_paper = [_source_ids(mapping) for mapping in identifiers]
        collected: list[dict[str, RetractionSignal]] = [{} for _ in per_paper]
        batched = [name for name in self._sources if name not in DEFERRED_SOURCES]
        deferred = [name for name in self._sources if name in DEFERRED_SOURCES]
        self._collect(batched, per_paper, collected, moment)
        verdicts = [_aggregate(_ordered(self._sources, signals), moment) for signals in collected]
        pending = [index for index, verdict in enumerate(verdicts) if verdict.status != "clean"]
        if pending and deferred:
            self._collect(
                deferred,
                [per_paper[index] for index in pending],
                [collected[index] for index in pending],
                moment,
            )
            for index in pending:
                verdicts[index] = _aggregate(_ordered(self._sources, collected[index]), moment)
        return verdicts

    def _collect(
        self,
        names: Sequence[str],
        rows: Sequence[Sequence[SourceId]],
        targets: Sequence[dict[str, RetractionSignal]],
        moment: datetime,
    ) -> None:
        """Ask each named source once about every row and file the signals away."""
        for name in names:
            unique = list(dict.fromkeys(sid for ids in rows for sid in ids))
            outcomes = self._adapters[name].fetch(unique, now=moment) if unique else []
            by_key = {outcome.source_id.key: outcome for outcome in outcomes}
            for ids, target in zip(rows, targets, strict=True):
                target[name] = self._signal(name, by_key, ids)

    def apply(
        self,
        store: LiseStore,
        paper_id: str,
        verdict: RetractionVerdict,
        *,
        session_id: str,
        artifacts: ArtifactStore | None = None,
        run_id: str | None = None,
        actor: str = "agent",
    ) -> str:
        """Write the verdict into the paper and its audit trail; return the action.

        Actions: "retracted", "clean", "kept" (a clean recheck never clears an
        established retraction) and "unknown" (nothing is changed).
        """
        corpus = store.corpus()
        entity = corpus.get(paper_id)
        if entity is None or entity.kind != "paper":
            raise ValueError(f"unknown paper {paper_id!r}")
        payload = dict(entity.payload)
        previous = bool(payload.get("is_retracted"))
        action = "unknown"
        already_written = payload.get("retraction_checked_at") == verdict.checked_at
        if verdict.status == "retracted":
            if previous and already_written:
                action = "already_retracted"
            else:
                payload["is_retracted"] = True
                payload["retraction_checked_at"] = verdict.checked_at
                corpus.update_payload(paper_id, payload)
                action = "retracted" if not previous else "already_retracted"
        elif verdict.status == "clean":
            if previous:
                action = "kept"
            elif already_written and payload.get("is_retracted") is False:
                # The ingest pipeline already committed this verdict with the
                # paper; rewriting it would re-index the row and fire the FTS
                # trigger for no change.
                action = "clean"
            else:
                payload["is_retracted"] = False
                payload["retraction_checked_at"] = verdict.checked_at
                corpus.update_payload(paper_id, payload)
                action = "clean"
        evidence = self._write_evidence(store, paper_id, verdict, artifacts)
        detail = {
            "status": verdict.status,
            "action": action,
            "sources_checked": list(verdict.sources_checked),
            "sources_failed": list(verdict.sources_failed),
            "notices": list(verdict.notices),
            "corrections": list(verdict.corrections),
            "concerns": list(verdict.concerns),
            "disputed": verdict.disputed,
            "evidence": evidence,
        }
        store.add_audit(actor, "retraction_check", session_id, _canonical(detail), run_id)
        return action

    def recheck(
        self,
        store: LiseStore,
        *,
        session_id: str,
        artifacts: ArtifactStore | None = None,
        max_age_seconds: float = DEFAULT_MAX_AGE,
        limit: int = 100,
        run_id: str | None = None,
        now: datetime | None = None,
    ) -> RetractionReport:
        """Recheck the papers whose last successful check is older than the TTL."""
        moment = now or _now()
        corpus = store.corpus()
        due: list[tuple[str, dict[str, str]]] = []
        scanned = 0
        offset = 0
        while len(due) < max(1, limit):
            page = corpus.page(kind="paper", limit=200, offset=offset)
            if not page:
                break
            scanned += len(page)
            for entity in page:
                if not _is_due(entity.payload, moment, max_age_seconds):
                    continue
                identifiers = canonical_identifiers(entity.payload)
                if not identifiers:
                    continue
                if not _source_ids(identifiers):
                    # A local paper has no network identity to recheck; leaving it
                    # due forever would starve real papers under a small limit.
                    continue
                due.append((entity.id, identifiers))
                if len(due) >= max(1, limit):
                    break
            offset += len(page)
        if not due:
            return RetractionReport(scanned=scanned, checked=0, retracted=0, clean=0, unknown=0)
        verdicts = self.check_many([identifiers for _, identifiers in due], now=moment)
        actions: list[tuple[str, str]] = []
        counts = {"retracted": 0, "clean": 0, "unknown": 0}
        for (paper_id, _), verdict in zip(due, verdicts, strict=True):
            action = self.apply(
                store,
                paper_id,
                verdict,
                session_id=session_id,
                artifacts=artifacts,
                run_id=run_id,
            )
            actions.append((paper_id, action))
            if verdict.status == "retracted":
                counts["retracted"] += 1
            elif verdict.status == "clean":
                counts["clean"] += 1
            else:
                counts["unknown"] += 1
        return RetractionReport(
            scanned=scanned,
            checked=len(due),
            retracted=counts["retracted"],
            clean=counts["clean"],
            unknown=counts["unknown"],
            actions=tuple(actions),
        )

    # -- internals ------------------------------------------------------

    def _signal(
        self, name: str, outcomes: Mapping[str, FetchOutcome], ids: Sequence[SourceId]
    ) -> RetractionSignal:
        record = None
        failure: FetchOutcome | None = None
        for sid in ids:
            outcome = outcomes.get(sid.key)
            if outcome is None:
                continue
            if outcome.status == "ok" and outcome.record is not None:
                # A retraction on any identifier wins; a clean answer on one
                # identifier does not excuse a failed check on another.
                if record is None or outcome.record.is_retracted:
                    record = outcome.record
            elif outcome.status == "error" and failure is None:
                failure = outcome
        if record is not None and record.is_retracted:
            return RetractionSignal(
                source=name,
                status="retracted",
                notices=record.retraction_notices,
                corrections=record.correction_notices,
                concerns=record.concern_notices,
            )
        if failure is not None:
            return RetractionSignal(source=name, status="error", problem=failure.problem)
        if record is not None:
            return RetractionSignal(
                source=name,
                status="clean",
                notices=record.retraction_notices,
                corrections=record.correction_notices,
                concerns=record.concern_notices,
            )
        return RetractionSignal(source=name, status="not_found")

    def _write_evidence(
        self,
        store: LiseStore,
        paper_id: str,
        verdict: RetractionVerdict,
        artifacts: ArtifactStore | None,
    ) -> str:
        if artifacts is None:
            return ""
        reference = artifacts.put(_canonical({**verdict.as_dict(), "paper_id": paper_id}))
        store.put_artifact(
            reference.sha256,
            uri=reference.uri,
            chars=reference.chars,
            size=reference.bytes,
        )
        return reference.sha256


def _source_ids(identifiers: Mapping[str, str]) -> list[SourceId]:
    ids: list[SourceId] = []
    for scheme in _ID_SCHEMES:
        value = identifiers.get(scheme)
        if not value:
            continue
        try:
            ids.append(SourceId(scheme, str(value)))
        except ValueError:
            continue
    return ids


def _ordered(
    sources: Sequence[str], signals: Mapping[str, RetractionSignal]
) -> list[RetractionSignal]:
    """Signals in source priority order, skipping the sources not consulted."""
    return [signals[name] for name in sources if name in signals]


def _aggregate(signals: Sequence[RetractionSignal], moment: datetime) -> RetractionVerdict:
    positive = [signal for signal in signals if signal.status == "retracted"]
    clean = [signal for signal in signals if signal.status == "clean"]
    failed = [signal for signal in signals if signal.status == "error"]
    if positive:
        status = "retracted"
    elif failed:
        status = "unknown"
    elif clean:
        status = "clean"
    else:
        status = "unknown"
    return RetractionVerdict(
        status=status,
        checked_at=moment.isoformat(),
        signals=tuple(signals),
        sources_checked=tuple(signal.source for signal in signals),
        sources_failed=tuple(signal.source for signal in failed),
        notices=_dedupe([notice for signal in positive for notice in signal.notices]),
        corrections=_dedupe([notice for signal in signals for notice in signal.corrections]),
        concerns=_dedupe([notice for signal in signals for notice in signal.concerns]),
        disputed=bool(positive) and bool(clean),
    )


def _is_due(payload: Mapping[str, object], moment: datetime, max_age_seconds: float) -> bool:
    checked = payload.get("retraction_checked_at")
    if not isinstance(checked, str) or not checked:
        return True
    text = checked[:-1] + "+00:00" if checked.endswith("Z") else checked
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return moment - parsed > timedelta(seconds=max(0.0, max_age_seconds))
