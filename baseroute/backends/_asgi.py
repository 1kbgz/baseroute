"""ASGI helpers: hand a FileResponse to a server that sends files itself, and run middleware in front of mounted ASGI apps."""

import asyncio
import functools
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from typing import Any
from urllib.parse import quote

from ..datastructures import Address, Headers, QueryParams
from ..exceptions import HTTPException, WebSocketException
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse
from ..router import CallNext, CompiledMount, _close_reason, _wrap
from ..status import WebSocketClose
from ..websocket import WebSocket

PATHSEND = "http.response.pathsend"

ASGIApp = Callable[[Any, Any, Any], Awaitable[None]]


def then(app: ASGIApp, background: Any) -> ASGIApp:
    """`app`, followed by `background()` once it has sent the response."""

    async def run(scope: Any, receive: Any, send: Any) -> None:
        await app(scope, receive, send)
        await background()

    return run


def pathsend(response: FileResponse) -> ASGIApp:
    """An ASGI app sending `response` with the `http.response.pathsend` extension. Use it only when the scope lists that extension."""
    headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in response.headers.multi_items()]
    path = os.path.abspath(response.path)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": response.status, "headers": headers})
        if scope["method"] == "HEAD":
            await send({"type": "http.response.body", "body": b""})
        else:
            await send({"type": PATHSEND, "path": path})

    return app


def _url(scope: Any) -> str:
    host = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"host"), None)
    if host is None:
        server = scope.get("server") or ("localhost", None)
        host = server[0] if server[1] is None else f"{server[0]}:{server[1]}"
    query = scope.get("query_string", b"").decode("latin-1")
    return f"{scope.get('scheme', 'http')}://{host}{quote(scope['path'])}" + (f"?{query}" if query else "")


def _headers(scope: Any) -> list[tuple[str, str]]:
    return [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]]


def _raw_headers(headers: Headers) -> list[tuple[bytes, bytes]]:
    return [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.multi_items()]


async def _body(receive: Any) -> AsyncIterator[bytes]:
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return
        yield message.get("body", b"")
        if not message.get("more_body", False):
            return


def _root_path(scope: Any) -> str:
    # the app's root path, which routes at the mount's place see, without the mount path added for the mounted app
    return scope.get("app_root_path", scope.get("root_path", ""))


class ASGIRequest(Request):
    """A request read from an ASGI scope, for a plain ASGI app or the middleware in front of a mounted app."""

    def __init__(self, scope: Any, receive: Any, path_params: dict | None = None):
        self.native = scope
        self.method = scope["method"]
        self.path_params = {} if path_params is None else path_params
        self.state = {}
        self._stream = _body(receive)

    def _read_url(self) -> str:
        return _url(self.native)

    def _read_headers(self):
        return _headers(self.native)

    def _read_query(self) -> QueryParams:
        return QueryParams(self.native.get("query_string", b"").decode())

    def _read_client(self) -> Address | None:
        client = self.native.get("client")
        return Address(*client) if client else None

    def _read_root_path(self) -> str:
        return _root_path(self.native)


class ASGIWebSocket(WebSocket):
    """A websocket read from an ASGI scope, for the middleware in front of a mounted app. It can only be closed, which refuses it."""

    def __init__(self, scope: Any, send: Any, path_params: dict | None = None):
        super().__init__(
            _url(scope), path_params=path_params, headers=_headers(scope), client=scope.get("client"), root_path=_root_path(scope), native=scope
        )
        self._send_message = send

    async def _close(self, code: int, reason: str) -> None:
        await self._send_message({"type": "websocket.close", "code": code, "reason": reason})


class _Forwarded(Response):
    """A mounted app's response, held at its start until the middleware returns.

    Middleware can change its status and headers; the body then goes from the app to the client without being buffered.
    """

    def __init__(self, start: Any, task: asyncio.Future, release: asyncio.Future):
        self.status = start["status"]
        self.headers = Headers([(k.decode("latin-1"), v.decode("latin-1")) for k, v in start.get("headers", ())])
        self._start = start
        self._task = task
        self._release = release

    @property
    def body(self) -> bytes:
        raise RuntimeError("the body of a mounted app's response goes straight to the client; middleware can change only its status and headers")

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.status})"

    async def finish(self) -> None:
        self._release.set_result({**self._start, "status": self.status, "headers": _raw_headers(self.headers)})
        await self._task

    async def cancel(self) -> None:
        self._task.cancel()
        await asyncio.wait((self._task,))


async def _forward(app: ASGIApp, scope: Any, receive: Any, send: Any) -> _Forwarded:
    """Run `app` until it starts its response."""
    loop = asyncio.get_running_loop()
    started, release = loop.create_future(), loop.create_future()

    async def held(message: Any) -> None:
        if message["type"] == "http.response.start":
            started.set_result(message)
            message = await release
        await send(message)

    task = asyncio.ensure_future(app(scope, receive, held))
    try:
        await asyncio.wait((started, task), return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        task.cancel()
        raise
    if not started.done():
        task.result()
        raise RuntimeError(f"mounted app {app!r} returned without a response")
    return _Forwarded(started.result(), task, release)


def _replay(body: bytes, receive: Any) -> Any:
    """`receive`, after one message with the body middleware has already read."""
    sent = False

    async def replay() -> Any:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


async def _stream(response: StreamingResponse, send: Any) -> None:
    async with aclosing(response.body_iterator()) as chunks:
        async for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})


async def _until_disconnect(receive: Any) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


async def _stream_until_disconnect(response: StreamingResponse, send: Any, receive: Any) -> bool:
    """Stream the body, stopping it if the client leaves first, since servers drop what is sent after that. True if the body was sent."""
    sending = asyncio.ensure_future(_stream(response, send))
    watching = asyncio.ensure_future(_until_disconnect(receive))
    try:
        await asyncio.wait((sending, watching), return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (sending, watching):
            task.cancel()
        await asyncio.wait((sending, watching))
    if sending.cancelled():
        return False
    sending.result()
    return True


async def send_response(response: Response, scope: Any, send: Any, receive: Any = None) -> None:
    """Send `response`. With `receive`, a streaming body stops when the client leaves."""
    headers = _raw_headers(response.headers)
    head = scope["method"] == "HEAD"
    if not isinstance(response, StreamingResponse):
        if response.status >= 200 and response.status not in (204, 304) and "content-length" not in response.headers:
            headers.append((b"content-length", str(len(response.body)).encode("latin-1")))
        await send({"type": "http.response.start", "status": response.status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if head else response.body})
        return
    await send({"type": "http.response.start", "status": response.status, "headers": headers})
    if not head:
        if receive is None:
            await _stream(response, send)
        elif not await _stream_until_disconnect(response, send, receive):
            return
    await send({"type": "http.response.body", "body": b""})


async def _mounted_http(mount: CompiledMount, scope: Any, receive: Any, send: Any) -> None:
    request = ASGIRequest(scope, receive)
    forwarded: _Forwarded | None = None

    async def forward(request: Request) -> Response:
        nonlocal forwarded
        # middleware that read the body with body() has it sent to the app again
        app_receive = receive if request._stream is not None else _replay(request._body or b"", receive)
        forwarded = await _forward(mount.app, scope, app_receive, send)
        return forwarded

    chain: CallNext = forward
    for mw in reversed(mount.middleware):
        chain = _wrap(mw.http, chain)
    try:
        response = await chain(request)
    except BaseException:
        if forwarded is not None:
            await forwarded.cancel()
        raise
    if response is forwarded:
        await forwarded.finish()
        return
    if forwarded is not None:
        # middleware answered with a response of its own
        await forwarded.cancel()
    await send_response(response, scope, send)


async def _mounted_websocket(mount: CompiledMount, scope: Any, receive: Any, send: Any) -> None:
    ws = ASGIWebSocket(scope, send)
    forwarded = False

    async def forward(ws: WebSocket) -> None:
        nonlocal forwarded
        forwarded = True
        await mount.app(scope, receive, send)

    chain: Callable[[WebSocket], Awaitable[None]] = forward
    for mw in reversed(mount.middleware):
        chain = functools.partial(mw.websocket, call_next=chain)
    try:
        await chain(ws)
    except WebSocketException as e:
        if forwarded:
            raise
        await ws.close(e.code, e.reason)
    except HTTPException as e:
        if forwarded:
            raise
        await ws.close(WebSocketClose.POLICY_VIOLATION, _close_reason(e))
    finally:
        if not forwarded:
            await ws.close()


def mounted(mount: CompiledMount) -> ASGIApp:
    """The mount's app behind its middleware, for a scope whose root_path already ends with the mount path."""
    if not mount.middleware:
        return mount.app

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            await _mounted_http(mount, scope, receive, send)
        elif scope["type"] == "websocket":
            await _mounted_websocket(mount, scope, receive, send)
        else:
            await mount.app(scope, receive, send)

    return app


def dispatch_mounts(mounts: list[CompiledMount], app: ASGIApp) -> ASGIApp:
    """`app`, with requests under a mount's path sent to the mount instead, with the scope Starlette's `Mount` would give it."""
    apps = [(m.path + "/", m.path, mounted(m)) for m in mounts]

    async def dispatch(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            path, root_path = scope["path"], scope.get("root_path", "")
            route = path[len(root_path) :] if root_path and path.startswith(root_path + "/") else path
            for prefix, mount_path, mount_app in apps:
                if route.startswith(prefix):
                    child = {**scope, "app_root_path": scope.get("app_root_path", root_path), "root_path": root_path + mount_path}
                    await mount_app(child, receive, send)
                    return
        await app(scope, receive, send)

    return dispatch
