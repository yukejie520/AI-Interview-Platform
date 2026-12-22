"""Dedicated bounded executor for SSE database polling.

SSE streams must never occupy the event loop or the default ``asyncio`` thread
pool with long-lived SQLite polling.  This pool owns a small configurable
``ThreadPoolExecutor``, limits active polls and queued waiters, and keeps enough
metrics to verify capacity and disconnect cleanup.

Cancellation of a coroutine waiting on :meth:`SsePollingPool.run` never cancels
an already-running database thread: the worker function owns and closes its
Session in that thread, and a done-callback releases the capacity slot only
after the thread has finished.
"""
from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")

DEFAULT_MAX_WORKERS = 4
DEFAULT_QUEUE_MAX = 128


class SsePollingOverloaded(RuntimeError):
    """Raised when the bounded SSE polling queue is full."""


class SsePollingClosed(RuntimeError):
    """Raised when a poll is submitted after the pool was shut down."""


def _percentile(samples: list[float], percentile: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * percentile) - 1))
    return ordered[idx]


class SsePollingPool:
    def __init__(
        self,
        *,
        max_workers: int = DEFAULT_MAX_WORKERS,
        queue_max: int = DEFAULT_QUEUE_MAX,
        thread_name_prefix: str = "zhimian-sse",
        sample_capacity: int = 4096,
    ) -> None:
        if int(max_workers) < 1:
            raise ValueError("max_workers must be >= 1")
        if int(queue_max) < 0:
            raise ValueError("queue_max must be >= 0")
        self.max_workers = int(max_workers)
        self.queue_max = int(queue_max)
        self.thread_name_prefix = thread_name_prefix
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._closed = False
        self._active = 0
        self._waiting = 0
        self._waiters: set[asyncio.Task] = set()
        self._completed = 0
        self._failed = 0
        self._rejected = 0
        self._max_active_observed = 0
        self._max_waiting_observed = 0
        self._wait_samples: deque[float] = deque(maxlen=sample_capacity)
        self._duration_samples: deque[float] = deque(maxlen=sample_capacity)

    def _bind_loop(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
            self._semaphore = asyncio.Semaphore(self.max_workers)
        elif self._loop is not loop:
            raise RuntimeError("SsePollingPool cannot be shared across event loops")
        assert self._semaphore is not None
        return self._semaphore

    async def run(self, fn: Callable[[], T]) -> T:
        if self._closed:
            raise SsePollingClosed("SSE polling pool is closed")
        semaphore = self._bind_loop()
        if self._active + self._waiting >= self.max_workers + self.queue_max:
            self._rejected += 1
            raise SsePollingOverloaded(
                f"SSE polling capacity exhausted active={self._active} waiting={self._waiting} "
                f"queue_max={self.queue_max}"
            )

        self._waiting += 1
        self._max_waiting_observed = max(self._max_waiting_observed, self._waiting)
        enqueued_at = time.perf_counter()
        waiter = asyncio.current_task()
        self._waiters.add(waiter)
        acquired = False
        try:
            await semaphore.acquire()
            acquired = True
        except asyncio.CancelledError:
            if self._closed:
                raise SsePollingClosed("SSE polling pool is closed") from None
            raise
        finally:
            self._waiters.discard(waiter)
            if not acquired:
                self._waiting = max(0, self._waiting - 1)

        self._waiting = max(0, self._waiting - 1)
        if self._closed:
            semaphore.release()
            raise SsePollingClosed("SSE polling pool is closed")

        self._active += 1
        self._max_active_observed = max(self._max_active_observed, self._active)
        self._wait_samples.append((time.perf_counter() - enqueued_at) * 1000.0)
        started_at = time.perf_counter()
        loop = self._loop
        if loop is None:  # pragma: no cover - defensive; _bind_loop sets it
            self._active = max(0, self._active - 1)
            semaphore.release()
            raise RuntimeError("SSE polling loop is not bound")
        # No future exists on synchronous submission failure. Only a successful
        # submission transfers ownership of the slot to its completion callback.
        try:
            future = loop.run_in_executor(self._executor, fn)
        except BaseException:
            self._active -= 1
            self._failed += 1
            semaphore.release()
            raise

        def _done(completed_future: asyncio.Future[Any]) -> None:
            self._active = max(0, self._active - 1)
            self._completed += 1
            self._duration_samples.append((time.perf_counter() - started_at) * 1000.0)
            semaphore.release()
            try:
                if not completed_future.cancelled() and completed_future.exception() is not None:
                    self._failed += 1
            except BaseException:
                self._failed += 1

        future.add_done_callback(_done)
        try:
            # Shield the executor future: cancelling the request must not make
            # the pool forget an in-flight SQLite query.  The done-callback
            # releases the slot only after the thread closes its Session.
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            raise

    def reset_stats(self) -> None:
        self._completed = 0
        self._failed = 0
        self._rejected = 0
        self._max_active_observed = self._active
        self._max_waiting_observed = self._waiting
        self._wait_samples.clear()
        self._duration_samples.clear()

    def snapshot(self) -> dict[str, Any]:
        waits = list(self._wait_samples)
        durations = list(self._duration_samples)
        return {
            "max_workers": self.max_workers,
            "queue_max": self.queue_max,
            "active": self._active,
            "waiting": self._waiting,
            "completed": self._completed,
            "failed": self._failed,
            "rejected": self._rejected,
            "max_active_observed": self._max_active_observed,
            "max_waiting_observed": self._max_waiting_observed,
            "wait_samples": len(waits),
            "avg_wait_ms": round(sum(waits) / len(waits), 3) if waits else 0.0,
            "p95_wait_ms": round(_percentile(waits, 0.95), 3),
            "avg_duration_ms": round(sum(durations) / len(durations), 3) if durations else 0.0,
            "p95_duration_ms": round(_percentile(durations, 0.95), 3),
            "closed": self._closed,
        }

    def begin_shutdown(self) -> None:
        """Close admission on the owner loop; never cancel a running DB job."""
        if not self._closed:
            self._closed = True
            for waiter in tuple(self._waiters):
                waiter.cancel()

    def join(self) -> None:
        """Blocking join after begin_shutdown (off the event loop in lifespan)."""
        self._executor.shutdown(wait=True, cancel_futures=True)

    def shutdown(self, *, wait: bool = True) -> None:
        self.begin_shutdown()
        self._executor.shutdown(wait=wait, cancel_futures=True)
