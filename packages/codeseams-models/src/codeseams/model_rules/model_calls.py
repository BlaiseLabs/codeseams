"""Run independent model calls a few at a time and hand back their results in the order they were asked."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from itertools import islice
from typing import Any

_DONE = object()  # marks the end of the items


class _Later:
    """A call made only when its result is asked for, so one worker behaves exactly as a plain loop."""

    def __init__(self, work: Callable[[Any], Any], item: Any) -> None:
        self._work, self._item = work, item

    def result(self) -> Any:
        """Make the call now and return its result."""
        return self._work(self._item)


def workers_of(model: object) -> int:
    """Return how many calls Seams may send the model at once, one unless its counted wrapper says more."""
    workers = getattr(model, "workers", 1)
    return workers if isinstance(workers, int) and not isinstance(workers, bool) and workers > 1 else 1


@contextmanager
def in_order(work: Callable[[Any], Any], items: Sequence[Any], workers: int) -> Iterator[Iterator[Any]]:
    """Yield the pending results, one per item in the items' order, with up to *workers* calls running at once.

    Each pending result has result(), which returns the call's result or raises what the call raised. Only the
    item being read and the next *workers* minus 1 are ever sent, so when the caller stops early, by raising or
    leaving the block, at most *workers* minus 1 calls past the last one read are made. With one worker each call
    runs only when its result is read, exactly like a loop.
    """
    if workers <= 1 or len(items) <= 1:
        yield (_Later(work, item) for item in items)
        return
    pool = ThreadPoolExecutor(max_workers=min(workers, len(items)), thread_name_prefix="seams-model")
    try:
        yield _window(pool, work, items, workers)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _window(pool: ThreadPoolExecutor, work: Callable[[Any], Any], items: Sequence[Any], workers: int) -> Iterator[Any]:
    """Hand out futures in order, sending the next item only once the caller has moved past an earlier one."""
    upcoming = iter(items)
    sent: deque[Future[Any]] = deque(pool.submit(work, item) for item in islice(upcoming, workers))
    while sent:
        yield sent.popleft()
        following = next(upcoming, _DONE)
        if following is not _DONE:
            sent.append(pool.submit(work, following))
