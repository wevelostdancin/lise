"""One writer for the corpus: every wave submits, a single worker commits.

SQLite takes one writer at a time. Instead of retrying on "database is locked",
the swarm funnels every write through one queue: a hundred coroutines can
submit, but exactly one of them touches the database at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from lise.kernel import LiseStore
from lise.models import ValidationError
from lise_swarm.models import SpendSummary

__all__ = ["SingleWriterCommitter", "SpendLedger"]

T = TypeVar("T")


@dataclass
class _Job:
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    future: asyncio.Future[Any]


class SingleWriterCommitter:
    """A serial queue around a blocking store, safe for concurrent coroutines."""

    def __init__(self, store: LiseStore) -> None:
        self._store = store
        self._queue: asyncio.Queue[_Job | None] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self._closed = False
        self._submitted = 0

    async def __aenter__(self) -> SingleWriterCommitter:
        self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        # A cancelled caller must still stop the worker; shield the cleanup so
        # the cancellation cannot interrupt it halfway.
        await asyncio.shield(self.close())

    def start(self) -> None:
        """Start the worker task on the running loop (idempotent)."""
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())

    @property
    def submitted(self) -> int:
        return self._submitted

    async def _run(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                if job is None:
                    return
                try:
                    result = await asyncio.to_thread(job.fn, *job.args, **job.kwargs)
                except BaseException as exc:
                    # A cancelled submit may have resolved the future already:
                    # setting it again raises InvalidStateError and would kill
                    # the only writer, hanging every later submit forever.
                    if not job.future.done():
                        job.future.set_exception(exc)
                else:
                    if not job.future.done():
                        job.future.set_result(result)
            finally:
                self._queue.task_done()

    async def submit(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run one callable on the single writer and return its result."""
        if self._closed:
            raise ValidationError("the committer is closed")
        self.start()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        self._submitted += 1
        await self._queue.put(_Job(fn=fn, args=args, kwargs=kwargs, future=future))
        return await future

    async def flush(self) -> None:
        """Wait until every submitted job has been executed."""
        await self._queue.join()

    async def close(self) -> None:
        """Stop the worker without ever joining a task that was cancelled.

        Cancelling the run (or the event loop closing) may cancel the worker
        while it sits in `queue.get()`; a `queue.join()` after that would wait
        for a `task_done` that can never arrive and hang teardown. Drain the
        queue explicitly instead, fail the futures nobody will run, and only
        await a worker that is still alive.
        """
        if self._closed:
            return
        self._closed = True
        worker, self._worker = self._worker, None
        if worker is not None and not worker.done():
            await self._queue.put(None)
            try:
                await worker
            except (asyncio.CancelledError, Exception):
                worker.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await worker
        while not self._queue.empty():
            job = self._queue.get_nowait()
            try:
                if job is not None and not job.future.done():
                    job.future.set_exception(
                        ValidationError("the committer closed before this write ran")
                    )
            finally:
                self._queue.task_done()


class SpendLedger:
    """Token and call accounting for one run, fed from the extractor responses."""

    def __init__(self, on_call: Callable[[int, int], None] | None = None) -> None:
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.extractor_calls = 0
        self.resumed_papers = 0
        self.rejected_claims = 0
        self.refused_arms = 0
        #: Decision rows owed to the journal; flushed after the run is registered.
        self.decisions: list[dict[str, Any]] = []
        #: Called on the event loop after every recorded call with that call's
        #: increments; the web layer turns it into a live usage frame.
        self._on_call = on_call

    def record_call(self, *, prompt_tokens: int, completion_tokens: int) -> None:
        prompt = max(0, int(prompt_tokens))
        completion = max(0, int(completion_tokens))
        self.extractor_calls += 1
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        if self._on_call is not None:
            self._on_call(prompt, completion)

    def record_resume(self, papers: int = 1) -> None:
        self.resumed_papers += max(0, int(papers))

    def record_rejections(self, count: int) -> None:
        self.rejected_claims += max(0, int(count))

    def record_refused_arms(self, count: int) -> None:
        self.refused_arms += max(0, int(count))

    @property
    def spend_usd(self) -> float:
        """Cost is zero until a price table exists; zero is not a guessed price."""
        return 0.0

    @property
    def spent_tokens(self) -> int:
        """Prompt plus completion tokens: the budget is a total, not a half."""
        return self.prompt_tokens + self.completion_tokens

    def summary(self) -> SpendSummary:
        return SpendSummary(
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            extractor_calls=self.extractor_calls,
            resumed_papers=self.resumed_papers,
            rejected_claims=self.rejected_claims,
            refused_arms=self.refused_arms,
        )
