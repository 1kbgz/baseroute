"""Run async dispatchers from WSGI frameworks (Flask, falcon.App)."""

import asyncio
import contextvars
import inspect
import threading
from collections.abc import AsyncIterator, Coroutine, Generator
from typing import IO, Any, TypeVar

from .._threads import sync_inline
from ..responses import Response, StreamingResponse

T = TypeVar("T")


class _ThreadRunner(asyncio.Runner):  # ty: ignore[subclass-of-final-class]
    def __del__(self) -> None:
        # runs on the owning thread as it exits, when its thread-local state is dropped
        self.close()


class _Local(threading.local):
    def __init__(self) -> None:
        self.runner = _ThreadRunner()


# one event loop per server thread, reused for every request that thread handles
_local = _Local()


async def read_chunks(stream: IO[bytes], size: int = 64 * 1024) -> AsyncIterator[bytes]:
    while chunk := stream.read(size):
        yield chunk


def run(coro: Coroutine[Any, Any, T]) -> T:
    """Run `coro` on this thread's event loop in a copy of the current context, like `asyncio.run` without a new loop."""
    runner = _local.runner
    try:
        return runner.run(coro)
    finally:
        _cancel_leftovers(runner)


def run_response(dispatch: Coroutine[Any, Any, Response]) -> tuple[Response, Generator[bytes, None, None] | None]:
    """Run `dispatch` and, for a streaming response, return a sync iterator over its body.

    The body runs on the same loop and context as `dispatch`, so async generators keep working.
    """
    runner = _local.runner
    context = contextvars.copy_context()
    context.run(sync_inline.set, True)
    try:
        response = runner.run(dispatch, context=context)
    except BaseException:
        _cancel_leftovers(runner)
        raise
    if not isinstance(response, StreamingResponse):
        _cancel_leftovers(runner)
        return response, None
    return response, _drain(runner, context, response)


def _drain(runner: asyncio.Runner, context: contextvars.Context, response: StreamingResponse) -> Generator[bytes, None, None]:
    chunks = response.body_iterator()

    async def step() -> bytes | None:
        return await anext(chunks, None)

    async def close() -> None:
        await chunks.aclose()
        if inspect.isasyncgen(response.content):
            await response.content.aclose()

    try:
        while (chunk := runner.run(step(), context=context)) is not None:
            yield chunk
    except GeneratorExit:
        # the server stopped early (usually the client left): let the handler's generator clean up now
        runner.run(close(), context=context)
        raise
    finally:
        _cancel_leftovers(runner)


def _cancel_leftovers(runner: asyncio.Runner) -> None:
    """Cancel tasks the request left running, as closing a per-request loop would."""
    if tasks := asyncio.all_tasks(runner.get_loop()):
        runner.run(_cancel(tasks))


async def _cancel(tasks: set[asyncio.Task]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
