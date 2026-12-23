import asyncio
import json
import mimetypes
import os
import threading
from collections.abc import AsyncGenerator, AsyncIterable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.utils import format_datetime
from http.cookies import SimpleCookie
from typing import IO, Any, ClassVar, Literal
from urllib.parse import quote

from ._threads import call_sync, iterate_sync
from .datastructures import Headers

__all__ = (
    "EventSourceResponse",
    "FileResponse",
    "HTMLResponse",
    "JSONResponse",
    "PlainTextResponse",
    "RedirectResponse",
    "Response",
    "ServerSentEvent",
    "StreamingResponse",
    "to_response",
)

HeadersLike = Mapping[str, str] | Iterable[tuple[str, str]] | None

try:
    import xorjson
except ImportError:  # no wheel for the platform
    xorjson = None

_json = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False)
# datetimes and dataclasses go to Python's encoder too, so they fail the same way with or without xorjson
_XORJSON_OPTIONS = xorjson.OPT_PASSTHROUGH_DATETIME | xorjson.OPT_PASSTHROUGH_DATACLASS if xorjson is not None else 0


def dumps(content: Any) -> bytes:
    """Encode as compact JSON with xorjson, or with Python's `json` for what xorjson rejects or where it is not installed."""
    if xorjson is not None:
        try:
            return xorjson.dumps(content, option=_XORJSON_OPTIONS)
        except TypeError:
            # integers beyond 64 bits, dict keys that are not strings, float subclasses, and types neither encoder knows
            pass
    return _json.encode(content).encode()


class Response:
    """A complete response body with a status and headers."""

    media_type: ClassVar[str | None] = None
    # a BackgroundTasks (or any no-argument async callable) to run after the response is sent
    background: Any = None

    def __init__(self, content: str | bytes = b"", status: int = 200, headers: HeadersLike = None, media_type: str | None = None):
        self.status = int(status)
        media_type = media_type or self.media_type
        if headers:
            self.headers = Headers(headers)
            if media_type is not None and "content-type" not in self.headers:
                self.headers.add("content-type", media_type)
        else:
            # skips Headers' input checks: the common case, on every request
            self.headers = Headers.__new__(Headers)
            self.headers._items = [("content-type", media_type)] if media_type is not None else []
        self.body = self.render(content)

    def render(self, content: Any) -> bytes:
        return content.encode() if isinstance(content, str) else bytes(content)

    @property
    def text(self) -> str:
        return self.body.decode()

    def set_cookie(
        self,
        key: str,
        value: str = "",
        *,
        max_age: int | None = None,
        expires: datetime | int | None = None,
        path: str = "/",
        domain: str | None = None,
        secure: bool = False,
        httponly: bool = False,
        samesite: Literal["lax", "strict", "none"] | None = "lax",
    ) -> None:
        """Add a `Set-Cookie` header. An int `expires` is seconds from now; a datetime must be timezone-aware."""
        cookie: SimpleCookie = SimpleCookie()
        cookie[key] = value
        morsel = cookie[key]
        if max_age is not None:
            morsel["max-age"] = max_age
        if expires is not None:
            morsel["expires"] = format_datetime(expires, usegmt=True) if isinstance(expires, datetime) else expires
        morsel["path"] = path
        if domain is not None:
            morsel["domain"] = domain
        morsel["secure"] = secure
        morsel["httponly"] = httponly
        if samesite is not None:
            morsel["samesite"] = samesite
        self.headers.add("set-cookie", morsel.OutputString())

    def delete_cookie(self, key: str, *, path: str = "/", domain: str | None = None) -> None:
        self.set_cookie(key, max_age=0, expires=0, path=path, domain=domain)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.status}, {len(self.body)} bytes)"


class PlainTextResponse(Response):
    media_type = "text/plain; charset=utf-8"


class HTMLResponse(Response):
    media_type = "text/html; charset=utf-8"


class JSONResponse(Response):
    media_type = "application/json"

    def __init__(self, content: Any, status: int = 200, headers: HeadersLike = None):
        if headers or self.media_type is None:
            super().__init__(content, status, headers)
            return
        # `Response.__init__` for the common case, inlined: a JSON response is built on most requests
        self.status = int(status)
        self.headers = Headers.__new__(Headers)
        self.headers._items = [("content-type", self.media_type)]
        self.body = self.render(content)

    def render(self, content: Any) -> bytes:
        return dumps(content)


class RedirectResponse(Response):
    def __init__(self, url: str, status: int = 307, headers: HeadersLike = None):
        super().__init__(b"", status, headers)
        self.headers["location"] = quote(str(url), safe=":/%#?=@[]!$&'()*+,;")


class StreamingResponse(Response):
    """A response whose body is produced chunk by chunk from a sync or async iterable of `str` or `bytes`."""

    def __init__(
        self,
        content: Iterable[str | bytes] | AsyncIterable[str | bytes],
        status: int = 200,
        headers: HeadersLike = None,
        media_type: str | None = None,
    ):
        super().__init__(b"", status, headers, media_type)
        self.content = content

    def _items(self) -> AsyncIterable[Any]:
        # a sync iterable is stepped in a worker thread, so a blocking iterator does not stall the event loop
        return self.content if isinstance(self.content, AsyncIterable) else iterate_sync(self.content)

    async def body_iterator(self) -> AsyncGenerator[bytes, None]:
        items = self._items()
        try:
            async for chunk in items:
                yield chunk.encode() if isinstance(chunk, str) else bytes(chunk)
        finally:
            await _aclose(items)


class FileResponse(StreamingResponse):
    """Stream a file from disk. With `filename`, browsers download it under that name.

    Adapters send `path` with the framework's own file sending where one exists; elsewhere the body is `body_iterator()`.
    """

    # each chunk is read in a worker thread on async frameworks, so larger chunks mean fewer thread hops
    chunk_size = 1024 * 1024

    def __init__(
        self,
        path: str | os.PathLike[str],
        status: int = 200,
        headers: HeadersLike = None,
        media_type: str | None = None,
        filename: str | None = None,
    ):
        self.path = os.fspath(path)
        media_type = media_type or mimetypes.guess_type(filename or self.path)[0] or "application/octet-stream"
        # the body comes from body_iterator() or the framework, not from content
        super().__init__((), status, headers, media_type)
        self._size = os.stat(self.path).st_size
        self.headers["content-length"] = str(self._size)
        if filename is not None:
            self.headers["content-disposition"] = f"attachment; filename*=utf-8''{quote(filename)}"

    async def _in_memory(self) -> Response:
        """A plain response holding the file, read in one step, if it fits in one chunk; otherwise this response.

        Frameworks send a plain response with less work than a stream. It has no `content-length`: the framework sets it from the body.
        """
        if self._size > self.chunk_size:
            return self
        out = Response(await call_sync(_read_file, self.path, self.chunk_size), self.status)
        out.headers = Headers(self.headers.multi_items())
        del out.headers["content-length"]
        return out

    async def body_iterator(self) -> AsyncGenerator[bytes, None]:
        chunks = _FileChunks(self.path, self.chunk_size)
        try:
            while chunk := await call_sync(chunks.read):
                yield chunk
                if chunks.done:
                    return
        finally:
            if not chunks.done:
                # not awaited, like iterate_sync: the caller may be cancelled while a read is still running in its thread
                asyncio.get_running_loop().run_in_executor(None, chunks.close)


def _read_file(path: str, size: int) -> bytes:
    with open(path, "rb") as f:
        return f.read(size)


class _FileChunks:
    """Read a file in chunks: the first read opens it, and the read that reaches its end closes it.

    A read shorter than the chunk size means the end, so a file that fits in one chunk takes one read.
    """

    def __init__(self, path: str, size: int):
        self.path = path
        self.size = size
        self.file: IO[bytes] | None = None
        self.done = False
        self.lock = threading.Lock()

    def read(self) -> bytes:
        with self.lock:
            if self.done:
                return b""
            if self.file is None:
                self.file = open(self.path, "rb")  # noqa: SIM115 closed by _close()
            chunk = self.file.read(self.size)
            if len(chunk) < self.size:
                self._close()
            return chunk

    def close(self) -> None:
        with self.lock:
            self._close()

    def _close(self) -> None:
        self.done = True
        if self.file is not None:
            self.file.close()


@dataclass
class ServerSentEvent:
    """One server-sent event. Non-string `data` is sent as JSON."""

    data: Any = None
    event: str | None = None
    id: str | None = None
    retry: int | None = None
    comment: str | None = None

    def encode(self) -> bytes:
        lines = []
        if self.comment is not None:
            lines += [f": {line}" for line in self.comment.splitlines()]
        if self.event is not None:
            lines.append(f"event: {self.event}")
        if self.id is not None:
            lines.append(f"id: {self.id}")
        if self.retry is not None:
            lines.append(f"retry: {self.retry}")
        if self.data is not None:
            data = self.data if isinstance(self.data, str) else json.dumps(self.data, separators=(",", ":"))
            lines += [f"data: {line}" for line in data.splitlines() or [""]]
        return ("\n".join(lines) + "\n\n").encode()


class EventSourceResponse(StreamingResponse):
    """Stream server-sent events. Each item may be a ServerSentEvent, or a value used as its `data`."""

    media_type = "text/event-stream"

    def __init__(self, content: Iterable[Any] | AsyncIterable[Any], status: int = 200, headers: HeadersLike = None):
        super().__init__(content, status, headers)
        self.headers["cache-control"] = "no-cache"
        self.headers["x-accel-buffering"] = "no"

    async def body_iterator(self) -> AsyncGenerator[bytes, None]:
        items = self._items()
        try:
            async for item in items:
                yield _event(item)
        finally:
            await _aclose(items)


async def _aclose(items: AsyncIterable[Any]) -> None:
    # `async for` does not close what it iterates, so a stream stopped early closes the handler's generator here
    if isinstance(items, AsyncGenerator):
        await items.aclose()


def _event(item: Any) -> bytes:
    return (item if isinstance(item, ServerSentEvent) else ServerSentEvent(item)).encode()


def to_response(result: Any) -> Response:
    """Coerce a handler return value: Response, None (204), dict/list (JSON), str (text), bytes, or (body, status[, headers])."""
    if isinstance(result, Response):
        return result
    if isinstance(result, (dict, list)):
        return JSONResponse(result)
    if isinstance(result, tuple) and 2 <= len(result) <= 3:
        response = to_response(result[0])
        response.status = int(result[1])
        for k, v in (result[2] if len(result) == 3 else {}).items():
            response.headers[k] = v
        return response
    if result is None:
        return Response(status=204)
    if isinstance(result, (bytes, bytearray, memoryview)):
        return Response(bytes(result), media_type="application/octet-stream")
    if isinstance(result, str):
        return PlainTextResponse(result)
    return JSONResponse(result)
