"""Serve a FastMCP server from an ordinary route, by calling its ASGI app in process."""

import asyncio
import atexit
import contextvars
import functools
import inspect
import threading
import typing
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any, TypeVar

from ._threads import sync_inline
from .connection import Identity
from .requests import Request
from .responses import Response, StreamingResponse
from .signature import _optional_base, _unwrap

if TYPE_CHECKING:
    from fastmcp import FastMCP

__all__ = ("current_request",)

T = TypeVar("T")
ASGIApp = Callable[[Any, Any, Any], Awaitable[None]]
MCPRoute = tuple[str, tuple[str, ...], Callable[[Request], Awaitable[Response]], bool]
"""A path, its methods, its handler, and whether it is served without the router's middleware."""

_REQUEST_KEY = "baseroute.request"
# backends add the length themselves, and WSGI servers refuse the headers that belong to the connection
_DROPPED_HEADERS = {"content-length", "connection", "transfer-encoding"}


def create_server(**options: Any) -> "FastMCP":
    try:
        from fastmcp import FastMCP
        from fastmcp.tools import Tool
    except ImportError:
        raise ImportError("router.mcp() needs FastMCP: pip install baseroute[mcp]") from None

    class Server(FastMCP):
        """A FastMCP server that refuses tools whose `Identity` the client would send."""

        def add_tool(self, tool: Any) -> Any:
            fn = getattr(tool, "fn", None) if isinstance(tool, Tool) else tool
            if fn is not None:
                _check_identity(fn)
            return super().add_tool(tool)

        def tool(self, name_or_fn: Any = None, **options: Any) -> Any:
            if name_or_fn is not None and not isinstance(name_or_fn, str):
                _check_identity(name_or_fn)
                return super().tool(name_or_fn, **options)
            register: Any = super().tool(name_or_fn, **options)

            def decorator(fn: Any) -> Any:
                _check_identity(fn)
                return register(fn)

            return decorator

    options.setdefault("mask_error_details", True)
    return Server(**options)


def _check_identity(fn: Callable[..., Any]) -> None:
    from fastmcp.server.dependencies import without_injected_parameters

    while isinstance(fn, functools.partial):
        fn = fn.func
    exposed = without_injected_parameters(fn if inspect.isroutine(fn) else fn.__call__)
    hints = typing.get_type_hints(exposed, include_extras=True)
    for name, annotation in hints.items():
        if name != "return" and _optional_base(_unwrap(annotation)[0]) is Identity:
            raise TypeError(f"MCP clients would choose {name!r} of {fn!r} themselves; read current_request().identity in the tool instead")


def current_request() -> Request:
    """The request that called the MCP tool now running. Raises `RuntimeError` outside a tool."""
    try:
        from fastmcp.server.dependencies import get_http_request

        return get_http_request().scope[_REQUEST_KEY]
    except (ImportError, RuntimeError, KeyError):
        raise RuntimeError("current_request() is only available inside an MCP tool served by router.mcp()") from None


class _Host:
    """FastMCP's ASGI app, one per event loop, each with its lifespan held open by a task until the loop shuts down.

    Frameworks do not all have startup hooks, so the lifespan starts with the first request.
    """

    def __init__(self, build: Callable[[], Any]):
        self._build = build
        self._apps: dict[asyncio.AbstractEventLoop, tuple[asyncio.Future, asyncio.Task]] = {}

    async def app(self) -> ASGIApp:
        loop = asyncio.get_running_loop()
        if loop not in self._apps:
            ready = loop.create_future()
            # an empty context, so the lifespan does not see the first request's context variables
            self._apps[loop] = ready, loop.create_task(self._hold(loop, ready), context=contextvars.Context())
        return await asyncio.shield(self._apps[loop][0])

    async def _hold(self, loop: asyncio.AbstractEventLoop, ready: asyncio.Future) -> None:
        try:
            app = self._build()
            async with app.lifespan(app):
                ready.set_result(app)
                await loop.create_future()
        except Exception as e:
            if ready.done():
                raise
            ready.set_exception(e)
        finally:
            del self._apps[loop]


class _Background:
    """An event loop in a thread, for WSGI, where a request's own loop does not outlast the request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                started: Future[asyncio.AbstractEventLoop] = Future()
                threading.Thread(target=lambda: asyncio.run(self._main(started)), name="baseroute-mcp", daemon=True).start()
                self._loop = started.result()
            return self._loop

    async def _main(self, started: Future[asyncio.AbstractEventLoop]) -> None:
        loop, stop, thread = asyncio.get_running_loop(), asyncio.Event(), threading.current_thread()

        def close() -> None:
            # returning from here has asyncio.run cancel the tasks that hold lifespans open, which runs their cleanup
            loop.call_soon_threadsafe(stop.set)
            thread.join(5)

        atexit.register(close)
        started.set_result(loop)
        await stop.wait()

    def run(self, coro: Coroutine[Any, Any, T]) -> T:
        """Run `coro` on the loop and block until it is done, which on WSGI only blocks the request's own thread."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop()).result()

    async def iterate(self, chunks: AsyncGenerator[bytes, None]) -> AsyncGenerator[bytes, None]:
        async def step() -> bytes | None:
            return await anext(chunks, None)

        try:
            while (chunk := self.run(step())) is not None:
                yield chunk
        finally:
            self.run(chunks.aclose())


_background = _Background()


def _scope(request: Request, path: str) -> dict[str, Any]:
    url, root_path, client = request.url, request.root_path, request.client
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": request.method,
        "scheme": url.scheme,
        "path": root_path + path,
        "raw_path": (root_path + path).encode(),
        "root_path": root_path,
        "query_string": url.query.encode(),
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in request.headers.multi_items()],
        "client": tuple(client) if client else None,
        "server": None,
        _REQUEST_KEY: request,
    }


async def _exchange(app: ASGIApp, scope: dict[str, Any], body: bytes) -> tuple[int, list[tuple[str, str]], bytes | AsyncGenerator[bytes, None]]:
    """Run `app` until it starts its response, and return the status, headers, and body.

    A body of known length is returned whole. Any other is returned as a generator, and closing it cancels `app`.
    """
    # one message at a time, so a slow client slows the app down
    messages: asyncio.Queue[Any] = asyncio.Queue(1)
    received = False

    async def receive() -> dict[str, Any]:
        nonlocal received
        if received:
            # a client that leaves is reported by cancelling the task
            await asyncio.get_running_loop().create_future()
        received = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def run() -> None:
        try:
            await app(scope, receive, messages.put)
        except Exception as e:  # noqa: BLE001 raised again where the messages are read
            await messages.put(e)
        else:
            await messages.put(None)

    task = asyncio.ensure_future(run())

    async def stop() -> None:
        task.cancel()
        await asyncio.wait((task,))

    async def chunks() -> AsyncGenerator[bytes, None]:
        try:
            while (message := await messages.get()) is not None:
                if isinstance(message, Exception):
                    raise message
                if message.get("body"):
                    yield message["body"]
        finally:
            await stop()

    try:
        start = await messages.get()
    except BaseException:
        await stop()
        raise
    if isinstance(start, Exception):
        raise start
    if start is None:
        raise RuntimeError("the MCP server returned without a response")
    headers = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in start.get("headers", ())]
    sized = start["status"] in (204, 304) or any(k == "content-length" for k, _ in headers)
    content = b"".join([chunk async for chunk in chunks()]) if sized else chunks()
    return start["status"], [(k, v) for k, v in headers if k not in _DROPPED_HEADERS], content


def _forward(host: _Host, path: str) -> Callable[[Request], Awaitable[Response]]:
    async def forward(request: Request) -> Response:
        from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE

        if request.max_body_size is None:
            request.max_body_size = DEFAULT_MAX_REQUEST_BODY_SIZE
        body = await request.body()
        scope = _scope(request, path)

        async def call() -> tuple[int, list[tuple[str, str]], bytes | AsyncGenerator[bytes, None]]:
            return await _exchange(await host.app(), scope, body)

        if sync_inline.get():
            status, headers, content = _background.run(call())
            if not isinstance(content, bytes):
                content = _background.iterate(content)
        else:
            status, headers, content = await call()
        return Response(content, status, headers) if isinstance(content, bytes) else StreamingResponse(content, status, headers)

    return forward


def routes(server: "FastMCP", path: str, allowed_hosts: tuple[str, ...]) -> list[MCPRoute]:
    """The routes that serve `server` at `path`."""
    from fastmcp import settings

    def build() -> Any:
        hosts = [*(settings.http_allowed_hosts or ()), *allowed_hosts]
        return server.http_app(path=path, stateless_http=True, host_origin_protection=True, allowed_hosts=hosts)

    host = _Host(build)
    # FastMCP answers GET with 405 itself, since not every framework does for a method that is not registered
    out: list[MCPRoute] = [(path, ("GET", "POST", "DELETE"), _forward(host, path), False)]
    # clients read the auth provider's routes to find out how to log in, so they cannot be behind the router's own authentication
    for route in server.auth.get_routes(mcp_path=path) if server.auth else ():
        out.append((route.path, tuple(sorted((route.methods or {"GET"}) - {"HEAD"})), _forward(host, route.path), True))
    return out
