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
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from lise.ingest.errors import TransportError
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

#: The live counters the usage frames accumulate; they never collide with the
#: wave counters because a wave names papers, claims, contexts or zoom claims.
_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "extractor_calls")

# Raw exception text never crosses the wire: it may carry paths, prompt data or
# upstream keys. The full traceback goes to the server log only. Each entry is
# (code, human hint); the client renders the hint, never the exception.
_ERRORS: dict[str, tuple[str, str]] = {
    "EmptyPoolError": (
        "empty_pool",
        "no paper matched the question; widen the years, the domain or the pool",
    ),
    "ValidationError": ("invalid_pipeline", "the run could not be validated"),
    "LookupError": ("missing_source", "a corpus source required by the run is missing"),
    "TimeoutError": ("upstream_timeout", "the model provider did not answer in time"),
    "CancelledError": ("cancelled", "the run was cancelled"),
}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _transport_parts(reason: str) -> tuple[str, str]:
    """Classify one model-transport failure without echoing its text.

    The provider's raw reason can carry a key or a path, so only the class of
    failure crosses the wire; the reason itself stays in the server log.
    """
    lowered = reason.lower()
    if re.search(r"http (401|403)", lowered) or "api key" in lowered or "unauthorized" in lowered:
        return (
            "missing_key",
            "the model API key is missing or rejected; put it in the environment variable",
        )
    if "http 429" in lowered:
        return "rate_limited", "the model provider is rate limiting; retry in a minute"
    if "network failure" in lowered or "timed out" in lowered or "timeout" in lowered:
        return "upstream_timeout", "the model provider did not answer in time; retry the run"
    return "upstream_error", "the model provider returned an error; see the server log"


def _error_parts(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, TransportError):
        return _transport_parts(exc.reason)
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
    #: The wire-safe human hint for the error code; the raw exception never travels.
    error_message: str | None = None
    finished_at: str | None = None
    topic_id: str | None = None
    swarm_run_id: str = ""
    #: The explicit pool this run was given; the matrix is scoped to it.
    paper_ids: tuple[str, ...] = ()
    #: idle, running or failed; a client polls this instead of guessing.
    zoom_status: str = "idle"
    zoom_error: str | None = None
    #: Restored from corpus_runs at startup; its result replays lazily.
    restored: bool = False
    replay_attempted: bool = False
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
        #: A finished run is reachable by its web id and by its swarm id; the
        #: restart lists only the swarm id, so the old link must keep working.
        self._aliases: dict[str, str] = {}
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

    async def hydrate(self, limit: int = MAX_HISTORY) -> int:
        """Rebuild the history from corpus_runs at startup.

        Only manifests are read here: the matrix and the PRISMA funnel of an
        old run are rebuilt by the first request that asks for them, through
        the same replay a CLI uses. A database that cannot be read is logged
        and leaves an empty history instead of blocking the portal.
        """
        if limit <= 0:
            return 0
        try:
            rows = self._services.store.list_runs(limit=limit)
        except Exception:
            _LOG.exception("could not read the run history; starting with an empty one")
            return 0
        added = 0
        async with self._lock:
            # list_runs returns newest first; the insertion order is oldest
            # first, which is what list_runs() reverses for the client.
            for row in reversed(rows):
                run_id = str(row.get("id") or "")
                if not run_id or run_id in self._runs:
                    continue
                payload = row.get("payload")
                if not isinstance(payload, Mapping):
                    continue
                plan = payload.get("plan")
                if not isinstance(plan, Mapping):
                    plan = {}
                self._runs[run_id] = RunRecord(
                    run_id=run_id,
                    question=str(plan.get("question") or ""),
                    plan=dict(plan),
                    created_at=str(row.get("created_at") or ""),
                    status="completed",
                    swarm_run_id=run_id,
                    paper_ids=self._pool_of(run_id),
                    restored=True,
                )
                self._order.append(run_id)
                added += 1
            while len(self._order) > self._max_history:
                stale = next(
                    (run_id for run_id in self._order if self._runs[run_id].status != "running"),
                    None,
                )
                if stale is None:
                    break
                self._order.remove(stale)
                self._runs.pop(stale, None)
        _LOG.info("restored %d run(s) from the database", added)
        return added

    def _pool_of(self, run_id: str) -> tuple[str, ...]:
        """The papers a stored run was given, from its own selection log."""
        try:
            with self._services.store.locked() as conn:
                rows = conn.execute(
                    "SELECT DISTINCT paper_id FROM run_selection_log"
                    " WHERE run_id = ? AND stage = 'pool' ORDER BY paper_id",
                    (run_id,),
                ).fetchall()
        except Exception:  # a database written before the PRISMA log existed
            _LOG.warning("could not read the pool of run %s", run_id)
            return ()
        return tuple(str(row["paper_id"]) for row in rows)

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

    def _canonical_id(self, run_id: str) -> str:
        return self._aliases.get(run_id, run_id)

    def peek(self, run_id: str) -> RunRecord | None:
        """A synchronous lookup for read-only route handlers."""
        return self._runs.get(self._canonical_id(run_id))

    async def get(self, run_id: str) -> RunRecord | None:
        async with self._lock:
            return self._runs.get(self._canonical_id(run_id))

    def cancel_target(self, run_id: str) -> RunRecord | None:
        """The record a DELETE names, by web id or by swarm id."""
        return self._runs.get(self._canonical_id(run_id))

    async def list_runs(self) -> list[RunRecord]:
        async with self._lock:
            return [self._runs[run_id] for run_id in reversed(self._order) if run_id in self._runs]

    def summary(self, record: RunRecord) -> dict[str, Any]:
        """Run summary, including the funnel the telemetry rail renders."""
        self._ensure_result(record)
        result = record.result
        return {
            "run_id": record.run_id,
            "status": record.status,
            "question": record.question,
            "plan": dict(record.plan),
            "created_at": record.created_at,
            "finished_at": record.finished_at,
            "error": record.error,
            "error_message": record.error_message,
            "prisma": self._funnel(record),
            "spend": result.spend_summary.as_dict() if result is not None else {},
            "spend_live": self._live_spend(record),
            "counters": dict(record.counters),
            "topic_id": record.topic_id,
            "manifest_sha256": result.manifest_sha256 if result is not None else None,
            "zoom_status": record.zoom_status,
            "zoom_error": record.zoom_error,
            "warnings": self._warnings(record),
            "restored": record.restored,
        }

    @staticmethod
    def _live_spend(record: RunRecord) -> dict[str, int]:
        """The tokens this run has really spent so far, from usage frames."""
        counters = record.counters
        return {
            "prompt_tokens": int(counters.get("prompt_tokens", 0)),
            "completion_tokens": int(counters.get("completion_tokens", 0)),
            "extractor_calls": int(counters.get("extractor_calls", 0)),
        }

    @staticmethod
    def _warnings(record: RunRecord) -> list[dict[str, str]]:
        """Honest states that are not failures but must not look like evidence."""
        if record.status != "completed" or record.result is None:
            return []
        stages = dict(record.result.prisma_summary)
        if int(stages.get("pool", 0)) > 0 and int(stages.get("deep_read", 0)) == 0:
            return [
                {
                    "code": "no_fulltext",
                    "message": (
                        "no open full text was readable for this run;"
                        " the matrix holds abstract evidence only"
                    ),
                }
            ]
        return []

    def _ensure_result(self, record: RunRecord) -> None:
        """Replay a restored run's manifest once, on first read.

        Replay is the same call the CLI makes: it recomputes the manifest
        digest and refuses a payload that no longer matches it. A mismatch is
        a failed run, not a remembered success.
        """
        if record.result is not None or not record.restored or record.replay_attempted:
            return
        record.replay_attempted = True
        try:
            result = self._services.swarm_factory().replay(record.swarm_run_id)
        except ValidationError as exc:
            _LOG.warning("stored manifest of run %s cannot be replayed: %s", record.run_id, exc)
            record.status = "failed"
            record.error = "manifest_mismatch"
            record.error_message = "the stored manifest no longer matches its digest"
        except Exception:
            _LOG.exception("could not replay run %s", record.run_id)
            record.status = "failed"
            record.error = "manifest_unavailable"
            record.error_message = "the stored manifest could not be read"
        else:
            record.result = result
            # A restored run has no live frames; its counter starts at what the
            # manifest says it spent, so the UI never shows zero next to a spend.
            if not record.counters:
                spend = result.spend_summary
                record.counters.update(
                    {
                        "prompt_tokens": spend.prompt_tokens,
                        "completion_tokens": spend.completion_tokens,
                        "extractor_calls": spend.extractor_calls,
                    }
                )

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
        # Set before the task starts: the 202 that follows must already be
        # observable as status "running", not race the first model call.
        record.zoom_status = "running"
        record.zoom_error = None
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
                on_event=lambda event: self.append(record, event),
            )
        except asyncio.CancelledError:
            record.zoom_status = "idle"
            raise
        except Exception:
            _LOG.exception("zoom of run %s failed", record.run_id)
            record.zoom_status = "failed"
            record.zoom_error = "zoom_failed"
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
        record.zoom_status = "idle"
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
        if event.stage == "usage":
            # Usage counters are per-call increments: summing them here makes
            # the frame's totals cumulative and lets a zoom add on top.
            for key in _USAGE_KEYS:
                record.counters[key] = record.counters.get(key, 0) + int(event.counters.get(key, 0))
            record.seq += 1
            self._store_event(
                record,
                RunEvent(seq=record.seq, name="usage", data=self._live_spend(record)),
            )
            record.notify.set()
            return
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
            # The swarm id is how the same run is listed after a restart.
            self._aliases.setdefault(result.run_id, record.run_id)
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

    async def cancel(self, record: RunRecord) -> str:
        """Stop a run and its follow-up zoom; the tokens already spent stay.

        Returns "cancelling" when a live task was stopped and "finished" when
        there was nothing to stop. The wait is bounded: a cleanup that does not
        finish in two seconds must not keep the DELETE request open, so the
        registry marks the record cancelled itself.
        """
        async with self._lock:
            live = record.status == "running"
            tasks = [
                task
                for task in (record.task, record.zoom_task)
                if task is not None and not task.done()
            ]
        if not live and not tasks:
            return "finished"
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=2.0)
        await self._mark_cancelled(record)
        return "cancelling"

    async def _mark_cancelled(self, record: RunRecord) -> None:
        async with self._lock:
            if record.zoom_status == "running":
                record.zoom_status = "idle"
            if record.status != "running":
                return
            record.status = "cancelled"
            record.error = "cancelled"
            record.error_message = "the run was cancelled; the tokens it spent are kept"
            record.finished_at = _now()
            record.seq += 1
            # A client still streaming must learn that the run stopped; done
            # with a non-completed status is the terminal frame of a cancel.
            self._store_event(
                record,
                RunEvent(
                    seq=record.seq,
                    name="done",
                    data={"status": "cancelled", "run_id": record.run_id},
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
            record.error_message = message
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
                    else:
                        # A run restored from the database has no in-memory
                        # frames; a late client still learns it is terminal.
                        yield RunEvent(
                            seq=record.seq,
                            name="done",
                            data={"status": record.status, "run_id": record.run_id},
                        ).frame()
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
            await self._mark_cancelled(record)
            raise
        except ValidationError as exc:
            _LOG.warning("run %s rejected: %s", record.run_id, exc)
            await self.fail(record, exc)
        except Exception as exc:
            # The exception is classified, never stringified onto the wire:
            # fail() takes its class and answers with a fixed code and hint.
            _LOG.exception("run %s failed", record.run_id)
            await self.fail(record, exc)
