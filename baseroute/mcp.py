"""Serve a FastMCP server from an ordinary route, by calling its ASGI app in process."""

import asyncio
import atexit
import contextlib
import contextvars
import functools
import inspect
import threading
import typing
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine, Sequence
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any, TypeVar
from weakref import WeakKeyDictionary

from ._threads import sync_inline
from .connection import Identity
from .requests import Request
from .responses import Response, StreamingResponse
from .signature import _optional_base, _unwrap

if TYPE_CHECKING:
    from fastmcp import FastMCP

    from .router import CompiledRoute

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
        from fastmcp.exceptions import ToolError
        from fastmcp.server.middleware import Middleware
    except ImportError:
        raise ImportError("router.mcp() needs FastMCP: pip install baseroute[mcp]") from None

    class NoExit(Middleware):
        """Answers a tool that calls `sys.exit()` with an error. The exception would otherwise stop the event loop."""

        async def on_call_tool(self, context: Any, call_next: Any) -> Any:
            try:
                return await call_next(context)
            except SystemExit as e:
                raise ToolError("The tool exited") from e

    class Server(FastMCP):
        """A FastMCP server that refuses tools and prompts whose `Identity` the client would send."""

        def add_tool(self, tool: Any) -> Any:
            _check_identity(tool)
            return super().add_tool(tool)

        def add_prompt(self, prompt: Any) -> Any:
            _check_identity(prompt)
            return super().add_prompt(prompt)

        def tool(self, name_or_fn: Any = None, **options: Any) -> Any:
            return _checked(super().tool, name_or_fn, options)

        def prompt(self, name_or_fn: Any = None, **options: Any) -> Any:
            return _checked(super().prompt, name_or_fn, options)

    options.setdefault("mask_error_details", True)
    server = Server(**options)
    server.add_middleware(NoExit())
    return server


def _checked(register: Any, name_or_fn: Any, options: dict[str, Any]) -> Any:
    """Call a FastMCP decorator, which takes a function or returns a decorator for one, with the function checked first."""
    if name_or_fn is not None and not isinstance(name_or_fn, str):
        _check_identity(name_or_fn)
        return register(name_or_fn, **options)
    decorate = register(name_or_fn, **options)

    def decorator(fn: Any) -> Any:
        _check_identity(fn)
        return decorate(fn)

    return decorator


def _check_identity(component: Any) -> None:
    """Raise if clients would send the `Identity` parameter of a function, or of a FastMCP tool or prompt made from one."""
    from fastmcp.server.dependencies import without_injected_parameters
    from fastmcp.utilities.components import FastMCPComponent

    fn = getattr(component, "fn", None) if isinstance(component, FastMCPComponent) else component
    if fn is None:
        return
    while isinstance(fn, functools.partial):
        fn = fn.func
    exposed = without_injected_parameters(fn if inspect.isroutine(fn) else fn.__call__)
    hints = typing.get_type_hints(exposed, include_extras=True)
    for name, annotation in hints.items():
        if name != "return" and _optional_base(_unwrap(annotation)[0]) is Identity:
            raise TypeError(f"MCP clients would choose {name!r} of {fn!r} themselves; read current_request().identity in the function instead")


def current_request() -> Request:
    """The request that called the MCP tool now running. Raises `RuntimeError` outside a tool."""
    try:
        from fastmcp.server.dependencies import get_http_request

        return get_http_request().scope[_REQUEST_KEY]
    except (ImportError, RuntimeError, KeyError):
        raise RuntimeError("current_request() is only available inside an MCP tool served by router.mcp()") from None


class _Host:
    """FastMCP's ASGI app, one per event loop, each with its lifespan held open by a task until `close` or the loop's end.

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
            if not ready.done():
                ready.set_exception(RuntimeError("the MCP server's lifespan was cancelled before it started"))

    async def close(self) -> None:
        """Run the cleanup of the lifespan on this event loop, if it has started. Another request would start it again."""
        if (running := self._apps.get(asyncio.get_running_loop())) is None:
            return
        _, task = running
        task.cancel()
        await asyncio.wait((task,))
        if not task.cancelled():
            # raises what the cleanup raised
            task.result()


# the host behind each handler made by `_forward`, so that backends can close it
_hosts: WeakKeyDictionary[Callable[..., Any], _Host] = WeakKeyDictionary()


def shutdown_hook(routes: "Sequence[CompiledRoute]") -> Callable[[], Coroutine[Any, Any, None]] | None:
    """A function that ends the lifespans of the MCP servers in `routes`, or None when there are none."""
    handlers = (operation.handler for route in routes for operation in route.operations.values())
    hosts = list(dict.fromkeys(_hosts[handler] for handler in handlers if handler in _hosts))
    if not hosts:
        return None

    async def close() -> None:
        for host in hosts:
            await host.close()

    return close


class _Background:
    """An event loop in a thread, for WSGI, where a request's own loop does not outlast the request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: tuple[threading.Thread, asyncio.AbstractEventLoop] | None = None

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            # the thread is gone in a process forked after the first MCP request
            if self._running is None or not self._running[0].is_alive():
                started: Future[asyncio.AbstractEventLoop] = Future()
                thread = threading.Thread(target=lambda: asyncio.run(self._main(started)), name="baseroute-mcp", daemon=True)
                thread.start()
                self._running = thread, started.result()
            return self._running[1]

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


def _encode(value: str) -> bytes:
    try:
        return value.encode("latin-1")
    except UnicodeEncodeError:
        # aiohttp decodes headers as UTF-8
        return value.encode("utf-8", "surrogateescape")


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
        "headers": [(k.lower().encode("latin-1"), _encode(v)) for k, v in request.headers.multi_items()],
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
    content = b"".join([chunk async for chunk in chunks()]) if sized else _Stream(chunks(), task)
    return start["status"], [(k, v) for k, v in headers if k not in _DROPPED_HEADERS], content


class _Stream(AsyncGenerator[bytes, None]):
    """The chunks of a streamed answer. Closing or dropping it cancels the task that sends them.

    A plain generator would not do so before its first step, when its `finally` does not run yet.
    """

    def __init__(self, chunks: AsyncGenerator[bytes, None], task: asyncio.Task):
        self._chunks = chunks
        self._task = task
        self._loop = asyncio.get_running_loop()

    async def asend(self, value: None) -> bytes:
        return await self._chunks.asend(value)

    async def athrow(self, *args: Any) -> bytes:
        return await self._chunks.athrow(*args)

    async def aclose(self) -> None:
        self._task.cancel()
        await self._chunks.aclose()

    def __del__(self) -> None:
        # on whichever thread dropped it, possibly after the loop has closed
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._task.cancel)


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

    _hosts[forward] = host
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
