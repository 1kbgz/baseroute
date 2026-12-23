"""Run async dispatchers from WSGI frameworks (Flask, falcon.App)."""

import asyncio
import atexit
import contextvars
import sys
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Generator, Iterable
from typing import IO, Any, TypeVar

from .._threads import sync_inline
from ..requests import Request
from ..responses import FileResponse, StreamingResponse

T = TypeVar("T")


class _Runner(asyncio.Runner):  # ty: ignore[subclass-of-final-class]
    # whether the loop ran since the runner was last released, so a task the request started may still be pending
    ran = False

    def __del__(self) -> None:
        # a runner is only dropped when a request does not give it back, or when the interpreter exits
        self.close()


# idle event loops, shared by all server threads. Each request takes one and gives it back when it is done,
# so a server that starts a thread per connection, like Werkzeug's, does not create a loop per connection.
_idle: list[_Runner] = []


@atexit.register
def _close_idle() -> None:
    # close the idle loops before the interpreter finalizes: closing one from `__del__` then hangs on Python 3.11,
    # because shutting down its default executor starts a thread
    while _idle:
        _idle.pop().close()


def _acquire() -> _Runner:
    try:
        return _idle.pop()
    except IndexError:
        return _Runner()


async def read_chunks(stream: IO[bytes], size: int = 64 * 1024) -> AsyncIterator[bytes]:
    while chunk := stream.read(size):
        yield chunk


class LazyChunks:
    """The chunks of `open(native)`, a WSGI input stream that is only opened when the body is read."""

    __slots__ = ("_native", "_open")

    def __init__(self, open: Callable[[Any], IO[bytes]], native: Any):
        self._open = open
        self._native = native

    def __aiter__(self) -> AsyncIterator[bytes]:
        return read_chunks(self._open(self._native))

    def read(self) -> bytes:
        return self._open(self._native).read()


class WSGIRequest(Request):
    """A request whose body is a WSGI input stream, which a sync server has ready to read at once."""

    _stream: Any

    async def body(self) -> bytes:
        if self._body is None and self.max_body_size is None and isinstance(self._stream, LazyChunks):
            self._body, self._stream = self._stream.read(), None
            return self._body
        return await super().body()


# Python 3.12 can take a task's first step when it is created, without scheduling it on the loop
_EAGER = sys.version_info >= (3, 12)


def _complete(runner: _Runner, coro: Coroutine[Any, Any, T], context: contextvars.Context) -> T:
    """Run `coro` as a task on the runner's loop, taking its first step on this thread without running the loop.

    Most requests never wait on anything, so they finish in that step. The loop runs only when the task is not done,
    or when the step left work for the loop, like a task it started or a timer it cancelled.
    """
    if asyncio.events._get_running_loop() is not None:
        raise RuntimeError("a WSGI app cannot be called from a running event loop")
    loop: Any = runner.get_loop()
    if not isinstance(loop, asyncio.BaseEventLoop):
        # the step below uses asyncio's own loop internals; other loops, like uvloop's, run the whole task
        runner.ran = True
        return runner.run(coro, context=context)
    # take the task's first step on this thread, as the loop's own iteration would, with the loop marked as running
    loop._thread_id = threading.get_ident()
    asyncio.events._set_running_loop(loop)
    try:
        if not _EAGER:
            task = loop.create_task(coro, context=context)
            loop._ready.pop()._run()
        else:  # pragma: no cover - only Python 3.12 and later take this branch, and CI measures coverage on 3.11
            task = asyncio.Task(coro, loop=loop, context=context, eager_start=True)
    finally:
        asyncio.events._set_running_loop(None)
        loop._thread_id = None
    if task.done() and not loop._ready and not loop._scheduled:
        # a task the step started would still be waiting in `_ready`, so none is pending
        return task.result()
    runner.ran = True
    return loop.run_until_complete(task)


def run(coro: Coroutine[Any, Any, T]) -> T:
    """Run `coro` on an idle event loop in a copy of the current context, like `asyncio.run` without a new loop."""
    runner = _acquire()
    try:
        return _complete(runner, coro, contextvars.copy_context())
    finally:
        _release(runner)


def run_response(dispatch: Coroutine[Any, Any, Any]) -> tuple[Any, Generator[bytes, None, None] | None]:
    """Run `dispatch` and, for a streaming response other than a file, return a sync iterator over its body.

    `dispatch` returns a Response, or what the adapter made of a plain dict or list result.

    The body runs on the same loop and context as `dispatch`, so async generators keep working.
    """
    runner = _acquire()
    context = contextvars.copy_context()
    context.run(sync_inline.set, True)
    try:
        response = _complete(runner, dispatch, context)
    except BaseException:
        _release(runner)
        raise
    if not isinstance(response, StreamingResponse) or isinstance(response, FileResponse):
        _release(runner)
        return response, None
    return response, _drain(runner, context, response.body_iterator())


def _drain(runner: _Runner, context: contextvars.Context, chunks: AsyncGenerator[bytes, None]) -> Generator[bytes, None, None]:

    async def step() -> bytes | None:
        return await anext(chunks, None)

    try:
        while (chunk := _complete(runner, step(), context)) is not None:
            yield chunk
    except GeneratorExit:
        # the server stopped early (usually the client left): let the handler's generator clean up now
        _complete(runner, chunks.aclose(), context)
        raise
    finally:
        _release(runner)


def _release(runner: _Runner) -> None:
    """Cancel tasks the request left running, as closing a per-request loop would, and make the loop idle again."""
    if runner.ran:
        runner.ran = False
        if tasks := asyncio.all_tasks(runner.get_loop()):
            runner.run(_cancel(tasks))
    _idle.append(runner)


async def _cancel(tasks: set[asyncio.Task]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class AfterClose:
    """A WSGI body that runs `background()` when the server closes it, which it does once the body is sent."""

    def __init__(self, body: Iterable[bytes], background: Any):
        self.body = body
        self.background = background

    def __iter__(self):
        return iter(self.body)

    def close(self) -> None:
        try:
            close = getattr(self.body, "close", None)
            if close is not None:
                close()
        finally:
            run(self.background())
