"""In-memory run registry and the event bus behind the SSE endpoint.

One run owns one asyncio task. Wave events are appended by the swarm's
synchronous callback and handed to every connected client; a late client gets
every frame after `Last-Event-ID`. Only this module decides when a run is
complete, so a completion frame is written exactly once.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from lise.models import ValidationError
from lise_swarm.models import ResearchQuery, ResearchResult, SwarmEvent
from lise_swarm.prisma_log import ensure_prisma_table
from lise_web.services import WebServices

__all__ = ["HEARTBEAT_SECONDS", "MAX_EVENTS", "RunEvent", "RunRecord", "RunRegistry"]

_LOG = logging.getLogger("lise_web.runs")
MAX_EVENTS = 1_000
MAX_HISTORY = 200
HEARTBEAT_SECONDS = 15

_WAVE_STAGES = frozenset(
    {"wave_0_pool", "wave_1_abstract_map", "wave_2_deep_delta", "section_zoom"}
)

# Raw exception text never crosses the wire: it may carry paths, prompt data or
# upstream keys. The full traceback goes to the server log only.
_ERRORS: dict[str, tuple[str, str]] = {
    "ValidationError": ("invalid_pipeline", "the run could not be validated"),
    "LookupError": ("missing_source", "a corpus source required by the run is missing"),
    "TimeoutError": ("timeout", "the run exceeded its time budget"),
    "CancelledError": ("cancelled", "the run was cancelled"),
}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _error_parts(exc: BaseException) -> tuple[str, str]:
    for cls in type(exc).__mro__:
        found = _ERRORS.get(cls.__name__)
        if found is not None:
            return found
    return "internal_error", "the run failed; see the server log"


@dataclass(frozen=True)
class RunEvent:
    """One wire frame, with a stable monotonic id for replay."""

    seq: int
    name: str
    data: dict[str, Any]

    def frame(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return f"id: {self.seq}\nevent: {self.name}\ndata: {payload}\n\n"


@dataclass
class RunRecord:
    """Mutable state of one run; only the registry mutates it."""

    run_id: str
    question: str
    plan: dict[str, Any]
    created_at: str
    status: str = "running"
    events: list[RunEvent] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=dict)
    seq: int = 0
    result: ResearchResult | None = None
    error: str | None = None
    finished_at: str | None = None
    topic_id: str | None = None
    swarm_run_id: str = ""
    #: The explicit pool this run was given; the matrix is scoped to it.
    paper_ids: tuple[str, ...] = ()
    notify: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    #: The follow-up zoom of a finished run; one at a time per run.
    zoom_task: asyncio.Task[None] | None = field(default=None, repr=False)

    def list_item(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "question": self.question,
            "status": self.status,
            "created_at": self.created_at,
        }


class RunRegistry:
    """Owns run records, their tasks and the fan-out of their events."""

    def __init__(self, services: WebServices, *, max_history: int = MAX_HISTORY) -> None:
        self._services = services
        self._runs: dict[str, RunRecord] = {}
        self._order: list[str] = []
        self._max_history = max(1, max_history)
        self._lock = asyncio.Lock()

    @staticmethod
    def _new_id(question: str) -> str:
        digest = hashlib.sha256(question.encode("utf-8")).hexdigest()[:12]
        return f"web-{digest}"

    async def create(
        self,
        query: ResearchQuery,
        plan: dict[str, Any],
        *,
        topic_id: str | None = None,
    ) -> RunRecord:
        """Register a running run and return the id the client can poll."""
        async with self._lock:
            base = self._new_id(query.question)
            candidate = base
            suffix = 2
            while candidate in self._runs:
                candidate = f"{base}-{suffix}"
                suffix += 1
            record = RunRecord(
                run_id=candidate,
                question=query.question,
                plan=dict(plan),
                created_at=_now(),
                topic_id=topic_id,
            )
            self._runs[candidate] = record
            self._order.append(candidate)
            while len(self._order) > self._max_history:
                # Never drop a running run: its task would keep appending to a
                # record nobody can read. Only terminal history is evicted.
                stale = next(
                    (run_id for run_id in self._order if self._runs[run_id].status != "running"),
                    None,
                )
                if stale is None:
                    break
                self._order.remove(stale)
                self._runs.pop(stale, None)
            return record

    async def shutdown(self) -> None:
        """Cancel every in-flight run and wait for it; called on app shutdown.

        Web runs are fire-and-forget tasks: without this the portal/loop can
        close while a run is inside the single-writer committer, cancelling the
        worker at an arbitrary await and hanging teardown. Cancelling the run
        task lets the committer's own cleanup run while the loop is still alive.
        """
        async with self._lock:
            tasks = [
                record.task
                for record in self._runs.values()
                if record.task is not None and not record.task.done()
            ]
        zooms = [
            record.zoom_task
            for record in self._runs.values()
            if record.zoom_task is not None and not record.zoom_task.done()
        ]
        tasks.extend(zooms)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def peek(self, run_id: str) -> RunRecord | None:
        """A synchronous lookup for read-only route handlers."""
        return self._runs.get(run_id)

    async def get(self, run_id: str) -> RunRecord | None:
        async with self._lock:
            return self._runs.get(run_id)

    async def list_runs(self) -> list[RunRecord]:
        async with self._lock:
            return [self._runs[run_id] for run_id in reversed(self._order) if run_id in self._runs]

    def summary(self, record: RunRecord) -> dict[str, Any]:
        """Run summary, including the funnel the telemetry rail renders."""
        result = record.result
        return {
            "run_id": record.run_id,
            "status": record.status,
            "question": record.question,
            "plan": dict(record.plan),
            "created_at": record.created_at,
            "finished_at": record.finished_at,
            "error": record.error,
            "prisma": self._funnel(record),
            "spend": result.spend_summary.as_dict() if result is not None else {},
            "counters": dict(record.counters),
            "topic_id": record.topic_id,
            "manifest_sha256": result.manifest_sha256 if result is not None else None,
        }

    def _funnel(self, record: RunRecord) -> dict[str, Any]:
        """Derive PRISMA funnel counts from the log, never from a remembered counter."""
        raw = dict(record.result.prisma_summary) if record.result is not None else {}
        identified = int(raw.get("pool", 0))
        screened = max(
            0, identified - int(raw.get("excluded_retracted", 0)) - int(raw.get("excluded_year", 0))
        )
        eligible = 0
        included = 0
        run_id = record.swarm_run_id
        if run_id:
            ensure_prisma_table(self._services.store)
            with self._services.store.locked() as conn:
                row = conn.execute(
                    "SELECT COUNT(DISTINCT paper_id) AS n FROM run_selection_log"
                    " WHERE run_id = ? AND stage IN ('abstract_triage', 'deep_read', 'section_zoom')",
                    (run_id,),
                ).fetchone()
                eligible = int(row["n"]) if row is not None else 0
                row = conn.execute(
                    "SELECT COUNT(DISTINCT json_extract(payload, '$.paper_id')) AS n"
                    " FROM corpus_entities WHERE kind = 'claim'"
                    " AND json_extract(payload, '$.lineage.run_id') = ?",
                    (run_id,),
                ).fetchone()
                included = int(row["n"]) if row is not None else 0
        return {
            "identified": identified,
            "screened": screened,
            "eligible": eligible,
            "included": included,
            "stages": dict(raw),
            "summary": dict(raw),
        }

    def start(
        self,
        record: RunRecord,
        query: ResearchQuery,
        paper_ids: tuple[str, ...] | None,
    ) -> None:
        """Create one task for one run; the task owns the whole lifecycle."""
        record.paper_ids = tuple(paper_ids or ())
        record.task = asyncio.create_task(
            self._execute(record, query, paper_ids), name=f"lise-run-{record.run_id}"
        )

    def start_zoom(self, record: RunRecord, focus_query: str, max_blocks: int) -> bool:
        """Queue one follow-up zoom; a second concurrent one is refused."""
        if record.status != "completed":
            return False
        if record.zoom_task is not None and not record.zoom_task.done():
            return False
        record.zoom_task = asyncio.create_task(
            self._zoom(record, focus_query, max_blocks),
            name=f"lise-zoom-{record.run_id}",
        )
        return True

    async def _zoom(self, record: RunRecord, focus_query: str, max_blocks: int) -> None:
        run_id = record.swarm_run_id or record.run_id
        try:
            swarm = self._services.swarm_factory()
            report = await swarm.zoom(
                run_id,
                focus_query,
                max_blocks=max_blocks,
                paper_ids=record.paper_ids or None,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.exception("zoom of run %s failed", record.run_id)
            await self._append_event(
                record,
                RunEvent(
                    seq=0,
                    name="error",
                    data={
                        "status": "failed",
                        "code": "zoom_failed",
                        "message": "the follow-up zoom failed; see the server log",
                        "run_id": record.run_id,
                    },
                ),
            )
            return
        await self._append_event(
            record,
            RunEvent(
                seq=0,
                name="wave",
                data={
                    "stage": "section_zoom",
                    "message": "follow-up zoom complete",
                    "counters": {
                        **record.counters,
                        "zoom_claims": (record.counters.get("zoom_claims", 0) + report.claims),
                    },
                },
            ),
        )

    async def _append_event(self, record: RunRecord, frame: RunEvent) -> None:
        async with self._lock:
            record.seq += 1
            self._store_event(record, RunEvent(seq=record.seq, name=frame.name, data=frame.data))
            for key, value in (frame.data.get("counters") or {}).items():
                record.counters[str(key)] = int(value)
            record.notify.set()

    def append(self, record: RunRecord, event: SwarmEvent) -> None:
        """Append a wave frame from the swarm's synchronous callback.

        The callback runs on this event loop and this method has no `await`, so
        the mutation is atomic without taking the async lock.
        """
        if event.stage not in _WAVE_STAGES:
            return
        for key, value in event.counters.items():
            record.counters[str(key)] = record.counters.get(str(key), 0) + int(value)
        record.seq += 1
        self._store_event(
            record,
            RunEvent(
                seq=record.seq,
                name="wave",
                data={
                    "stage": event.stage,
                    "message": event.message,
                    "counters": dict(record.counters),
                },
            ),
        )
        record.notify.set()

    async def finish(self, record: RunRecord, result: ResearchResult) -> None:
        """Complete a run once; a second call is a no-op."""
        async with self._lock:
            if record.status != "running":
                return
            record.status = "completed"
            record.result = result
            record.swarm_run_id = result.run_id
            record.finished_at = _now()
            record.seq += 1
            self._store_event(
                record,
                RunEvent(
                    seq=record.seq,
                    name="done",
                    data={"status": "completed", "run_id": record.run_id},
                ),
            )
            record.notify.set()

    async def fail(self, record: RunRecord, exc: BaseException) -> None:
        """Fail a run once with a short, wire-safe error."""
        code, message = _error_parts(exc)
        async with self._lock:
            if record.status != "running":
                return
            record.status = "failed"
            record.error = code
            record.finished_at = _now()
            record.seq += 1
            self._store_event(
                record,
                RunEvent(
                    seq=record.seq,
                    name="error",
                    data={
                        "status": "failed",
                        "code": code,
                        "message": message,
                        "run_id": record.run_id,
                    },
                ),
            )
            record.notify.set()

    @staticmethod
    def _store_event(record: RunRecord, frame: RunEvent) -> None:
        record.events.append(frame)
        if len(record.events) > MAX_EVENTS:
            del record.events[: len(record.events) - MAX_EVENTS]

    async def frames(self, record: RunRecord, *, after_seq: int = -1) -> AsyncIterator[str]:
        """Replay from `after_seq + 1`, then stream live frames.

        There is no `await` between checking the event list and clearing the
        wake-up flag, so a frame appended by the swarm callback (which runs on
        this same event loop) can never be lost in the gap.
        """
        next_seq = max(-1, after_seq) + 1
        sent_terminal = False
        while True:
            pending = [frame for frame in record.events if frame.seq >= next_seq]
            if pending:
                for frame in pending:
                    yield frame.frame()
                    next_seq = frame.seq + 1
                    if frame.name in ("done", "error"):
                        sent_terminal = True
                continue
            if record.status != "running":
                # A client that reconnects after the terminal frame (Last-Event-ID
                # past it) must still learn that the run ended, otherwise the UI
                # waits forever; the terminal frame is idempotent.
                if not sent_terminal:
                    terminal = next(
                        (frame for frame in record.events if frame.name in ("done", "error")),
                        None,
                    )
                    if terminal is not None:
                        yield terminal.frame()
                return
            waiter = record.notify
            waiter.clear()
            try:
                await asyncio.wait_for(waiter.wait(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ": ping\n\n"

    async def _execute(
        self,
        record: RunRecord,
        query: ResearchQuery,
        paper_ids: tuple[str, ...] | None,
    ) -> None:
        try:
            swarm = self._services.swarm_factory()
            result = await swarm.run(
                query,
                on_event=lambda event: self.append(record, event),
                paper_ids=paper_ids,
            )
            await self.finish(record, result)
        except asyncio.CancelledError:
            _LOG.warning("run %s cancelled", record.run_id)
            await self.fail(record, asyncio.CancelledError())
            raise
        except ValidationError as exc:
            _LOG.warning("run %s rejected: %s", record.run_id, exc)
            await self.fail(record, exc)
        except Exception:
            _LOG.exception("run %s failed", record.run_id)
            await self.fail(record, RuntimeError("run failed"))
