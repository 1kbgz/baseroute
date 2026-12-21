"""Run user-supplied sync code off the event loop."""

import asyncio
import threading
from collections.abc import AsyncIterator, Callable, Iterable
from contextvars import ContextVar
from typing import Any, TypeVar

T = TypeVar("T")

# WSGI backends set this: each request already has its own thread, so sync code is called on it
sync_inline: ContextVar[bool] = ContextVar("sync_inline", default=False)

_DONE: Any = object()


async def call_sync(fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Call `fn` in a worker thread, or directly when `sync_inline` is set."""
    if sync_inline.get():
        return fn(*args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)


async def iterate_sync(iterable: Iterable[T]) -> AsyncIterator[T]:
    """Iterate `iterable` with each `next()` in a worker thread, or directly for a list or tuple or when `sync_inline` is set.

    When iteration stops early, the iterator's `close()` runs in a worker thread after any `next()` still in flight.
    """
    # a list or tuple is already in memory, so iterating it cannot block
    if sync_inline.get() or isinstance(iterable, (list, tuple)):
        for item in iterable:
            yield item
        return
    iterator = iter(iterable)
    close = getattr(iterator, "close", None)
    lock = threading.Lock()
    item = None

    def locked(fn: Callable[..., Any], *args: Any) -> Any:
        with lock:
            return fn(*args)

    try:
        while (item := await asyncio.to_thread(locked, next, iterator, _DONE)) is not _DONE:
            yield item
    finally:
        if item is not _DONE and close is not None:
            # not awaited: the caller may be cancelled while a next() is still running in its thread
            asyncio.get_running_loop().run_in_executor(None, locked, close)
