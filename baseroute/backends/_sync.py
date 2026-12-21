"""Run async dispatchers from WSGI frameworks (Flask, falcon.App)."""

import asyncio
from collections.abc import AsyncIterator, Coroutine, Iterator
from typing import IO, Any

from ..responses import Response, StreamingResponse


async def read_chunks(stream: IO[bytes], size: int = 64 * 1024) -> AsyncIterator[bytes]:
    while chunk := stream.read(size):
        yield chunk


def run_response(dispatch: Coroutine[Any, Any, Response]) -> tuple[Response, Iterator[bytes] | None]:
    """Run `dispatch` and, for a streaming response, return a sync iterator over its body.

    The event loop stays open until that iterator is exhausted or closed, so async generators keep working.
    """
    runner = asyncio.Runner()
    try:
        response = runner.run(dispatch)
    except BaseException:
        runner.close()
        raise
    if not isinstance(response, StreamingResponse):
        runner.close()
        return response, None
    return response, _drain(runner, response.body_iterator())


def _drain(runner: asyncio.Runner, chunks: AsyncIterator[bytes]) -> Iterator[bytes]:
    async def step() -> bytes | None:
        return await anext(chunks, None)

    try:
        while (chunk := runner.run(step())) is not None:
            yield chunk
    finally:
        runner.close()
