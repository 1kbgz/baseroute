import functools
import inspect
import types
import typing
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any

from .baseroute import PathPattern, join
from .connection import Identity
from .datastructures import FormData, UploadFile
from .exceptions import BadRequest, HTTPException, MethodNotAllowed, NotFound, Unauthorized, WebSocketDisconnect, WebSocketException
from .middleware import Middleware, as_middleware
from .requests import Request
from .responses import Response, to_response
from .status import Method, WebSocketClose
from .websocket import WebSocket

__all__ = ("CompiledRoute", "CompiledWebSocket", "Router")

CallNext = Callable[[Request], Awaitable[Response]]
HTTPEndpoint = Callable[[Request], Coroutine[Any, Any, Response]]
WebSocketEndpoint = Callable[[WebSocket], Coroutine[Any, Any, None]]

_MISSING = inspect.Parameter.empty
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class _Route:
    path: str
    methods: tuple[str, ...]
    handler: Callable[..., Any]
    middleware: tuple[Middleware, ...] = ()


@dataclass(frozen=True)
class _WebSocketRoute:
    path: str
    handler: Callable[..., Awaitable[None]]
    middleware: tuple[Middleware, ...] = ()


@dataclass(frozen=True)
class _Include:
    router: "Router"
    prefix: str


@dataclass(frozen=True)
class CompiledRoute:
    """Every method registered on one path, behind a single dispatcher. Backends register one native route per entry."""

    pattern: PathPattern
    methods: tuple[str, ...]
    dispatch: HTTPEndpoint


@dataclass(frozen=True)
class CompiledWebSocket:
    pattern: PathPattern
    dispatch: WebSocketEndpoint


def _scalar(annotation: Any) -> Any:
    """Unwrap `X | None` / `Optional[X]` to `X`, and `dict[...]` / `list[...]` to `dict` / `list`."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            annotation = args[0]
    return typing.get_origin(annotation) or annotation


def _coerce_query(name: str, raw: str, kind: Any) -> Any:
    try:
        if kind is bool:
            lowered = raw.lower()
            if lowered in _TRUE or lowered in _FALSE:
                return lowered in _TRUE
            raise ValueError(raw)
        if kind in (int, float):
            return kind(raw)
    except ValueError:
        raise BadRequest(f"invalid value for query parameter '{name}': {raw!r}") from None
    return raw


def _source(name: str, kind: Any, path_names: set[str], connection: type) -> str:
    if (isinstance(kind, type) and issubclass(kind, connection)) or name in (("request",) if connection is Request else ("websocket", "ws")):
        return "connection"
    if name in path_names:
        return "path"
    if kind is Identity:
        return "identity"
    if connection is Request:
        if kind is bytes:
            return "body"
        if kind in (dict, list):
            return "json"
        if kind is FormData:
            return "form"
        if kind is UploadFile:
            return "file"
    return "query"


def _binder(handler: Callable[..., Any], path_names: set[str], connection: type) -> Callable[[Any], Awaitable[dict[str, Any]]]:
    """Plan how to call `handler` once, then bind each request (or websocket) to keyword arguments.

    Parameters are filled by annotation or name: the connection (Request/WebSocket, or named request/websocket/ws),
    a path parameter, the body (`bytes`), the JSON body (`dict`/`list`), the parsed form (`FormData`), an uploaded
    file (`UploadFile`, by field name), and otherwise the query parameter of the same name.
    """
    try:
        hints = typing.get_type_hints(handler)
    except (NameError, TypeError):
        hints = {}
    plan: list[tuple[str, str, Any, Any]] = []
    for name, param in inspect.signature(handler).parameters.items():
        kind = _scalar(hints.get(name, param.annotation))
        plan.append((name, _source(name, kind, path_names, connection), kind, param.default))

    async def bind(conn: Any) -> dict[str, Any]:
        kwargs = {}
        for name, source, kind, default in plan:
            if source == "connection":
                kwargs[name] = conn
            elif source == "path":
                kwargs[name] = conn.path_params[name]
            elif source == "identity":
                if conn.identity is None and default is _MISSING:
                    raise Unauthorized()
                kwargs[name] = conn.identity if conn.identity is not None else default
            elif source == "body":
                kwargs[name] = await conn.body()
            elif source == "form":
                kwargs[name] = await conn.form()
            elif source == "json":
                try:
                    kwargs[name] = await conn.json()
                except ValueError:
                    raise BadRequest("request body is not valid JSON") from None
            elif source == "file" and isinstance((await conn.form()).get(name), UploadFile):
                kwargs[name] = (await conn.form())[name]
            elif source == "query" and name in conn.query:
                kwargs[name] = _coerce_query(name, conn.query[name], kind)
            elif default is not _MISSING:
                kwargs[name] = default
            else:
                raise BadRequest(f"missing {'file' if source == 'file' else 'query parameter'} '{name}'")
        return kwargs

    return bind


def _http_endpoint(pattern: PathPattern, handler: Callable[..., Any], middleware: Sequence[Middleware]) -> HTTPEndpoint:
    bind = _binder(handler, {n for n, _ in pattern.params}, Request)

    async def call_handler(request: Request) -> Response:
        try:
            result = handler(**await bind(request))
            if inspect.isawaitable(result):
                result = await result
            return to_response(result)
        except HTTPException as e:
            return e.to_response()

    chain: CallNext = call_handler
    for mw in reversed(middleware):
        chain = _wrap(mw.http, chain)

    async def endpoint(request: Request) -> Response:
        params = pattern.convert(request.path_params)
        if params is None:
            return NotFound().to_response()
        request.path_params = params
        try:
            return to_response(await chain(request))
        except HTTPException as e:
            return e.to_response()

    return endpoint


def _wrap(mw: Callable[[Request, CallNext], Awaitable[Any]], call_next: CallNext) -> CallNext:
    async def wrapped(request: Request) -> Response:
        try:
            return to_response(await mw(request, call_next))
        except HTTPException as e:
            return e.to_response()

    return wrapped


def _group(pattern: PathPattern, endpoints: dict[str, HTTPEndpoint]) -> CompiledRoute:
    allow = ", ".join(endpoints)

    async def dispatch(request: Request) -> Response:
        endpoint = endpoints.get(request.method)
        if endpoint is None and request.method == Method.HEAD:
            endpoint = endpoints.get(Method.GET)
        if endpoint is None:
            return MethodNotAllowed(headers={"allow": allow}).to_response()
        return await endpoint(request)

    return CompiledRoute(pattern, tuple(endpoints), dispatch)


def _websocket_endpoint(pattern: PathPattern, handler: Callable[..., Awaitable[None]], middleware: Sequence[Middleware]) -> CompiledWebSocket:
    bind = _binder(handler, {n for n, _ in pattern.params}, WebSocket)

    async def call_handler(ws: WebSocket) -> None:
        kwargs = await bind(ws)
        await ws._accept()
        await handler(**kwargs)

    chain: Callable[[WebSocket], Awaitable[None]] = call_handler
    for mw in reversed(middleware):
        chain = functools.partial(mw.websocket, call_next=chain)

    async def dispatch(ws: WebSocket) -> None:
        params = pattern.convert(ws.path_params)
        if params is None:
            await ws.close(WebSocketClose.POLICY_VIOLATION, "Not Found")
            return
        ws.path_params = params
        try:
            await chain(ws)
        except WebSocketDisconnect:
            ws.closed = True
        except WebSocketException as e:
            await ws.close(e.code, e.reason)
        except HTTPException as e:
            await ws.close(WebSocketClose.POLICY_VIOLATION, str(e.detail))
        finally:
            await ws.close()

    return CompiledWebSocket(pattern, dispatch)


def _default_options(allow: str) -> Callable[[], Response]:
    def options() -> Response:
        return Response(status=204, headers={"allow": allow})

    return options


class Router:
    """A lazy collection of routes, websocket routes, middleware and sub-routers.

    Nothing is bound to a framework until `apply(app)`, so a router can be built in any order
    and applied to any number of apps, of any supported framework.
    """

    def __init__(self, prefix: str = "", *, middleware: Sequence[Any] = ()):
        self.prefix = prefix
        self._entries: list[_Route | _WebSocketRoute | _Include] = []
        self._middleware: list[Middleware] = [as_middleware(m) for m in middleware]

    def add_route(self, path: str, handler: Callable[..., Any], methods: Sequence[str] = (Method.GET,), *, middleware: Sequence[Any] = ()) -> None:
        PathPattern(path)
        stack = tuple(as_middleware(m) for m in middleware)
        self._entries.append(_Route(path, tuple(str(m).upper() for m in methods), handler, stack))

    def add_websocket_route(self, path: str, handler: Callable[..., Awaitable[None]], *, middleware: Sequence[Any] = ()) -> None:
        PathPattern(path)
        if not inspect.iscoroutinefunction(handler):
            raise TypeError(f"websocket handler {handler!r} must be an async function")
        stack = tuple(as_middleware(m, websocket=True) for m in middleware)
        self._entries.append(_WebSocketRoute(path, handler, stack))

    def add_middleware(self, middleware: Any, *, websocket: bool = False) -> None:
        """Add a Middleware instance, or an async function: `(request, call_next)`, or `(ws, call_next)` with `websocket=True`."""
        self._middleware.append(as_middleware(middleware, websocket))

    def include(self, router: "Router", prefix: str = "") -> None:
        self._entries.append(_Include(router, prefix))

    def route(
        self, path: str, methods: Sequence[str] = (Method.GET,), *, middleware: Sequence[Any] = ()
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self.add_route(path, handler, methods, middleware=middleware)
            return handler

        return decorator

    def get(self, path: str, **options: Any):
        return self.route(path, (Method.GET,), **options)

    def post(self, path: str, **options: Any):
        return self.route(path, (Method.POST,), **options)

    def put(self, path: str, **options: Any):
        return self.route(path, (Method.PUT,), **options)

    def patch(self, path: str, **options: Any):
        return self.route(path, (Method.PATCH,), **options)

    def delete(self, path: str, **options: Any):
        return self.route(path, (Method.DELETE,), **options)

    def options(self, path: str, **options: Any):
        return self.route(path, (Method.OPTIONS,), **options)

    def websocket(self, path: str, *, middleware: Sequence[Any] = ()) -> Callable[[Callable[..., Awaitable[None]]], Callable[..., Awaitable[None]]]:
        def decorator(handler: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
            self.add_websocket_route(path, handler, middleware=middleware)
            return handler

        return decorator

    def middleware(self, middleware: Any) -> Any:
        """Register a Middleware instance or `async def mw(request, call_next)`. The first registered runs outermost."""
        self.add_middleware(middleware)
        return middleware

    def websocket_middleware(self, middleware: Callable[[WebSocket, Callable[[WebSocket], Awaitable[None]]], Awaitable[None]]) -> Any:
        """Register `async def mw(ws, call_next)`, run before the connection is accepted."""
        self.add_middleware(middleware, websocket=True)
        return middleware

    def _flatten(self, prefix: str, middleware: tuple[Middleware, ...]):
        prefix = join(prefix, self.prefix) if self.prefix else prefix
        middleware = (*middleware, *self._middleware)
        for entry in self._entries:
            if isinstance(entry, _Include):
                yield from entry.router._flatten(join(prefix, entry.prefix) if entry.prefix else prefix, middleware)
            else:
                yield join(prefix, entry.path), entry, (*middleware, *entry.middleware)

    def compile(self) -> tuple[list[CompiledRoute], list[CompiledWebSocket]]:
        """Resolve prefixes, middleware and handler signatures into framework-neutral endpoints."""
        groups: dict[str, tuple[PathPattern, dict[str, HTTPEndpoint]]] = {}
        preflight: dict[str, tuple[Middleware, ...]] = {}
        sockets: dict[str, CompiledWebSocket] = {}
        for path, entry, middleware in self._flatten("", ()):
            pattern = PathPattern(path)
            if isinstance(entry, _WebSocketRoute):
                if path in sockets:
                    raise ValueError(f"duplicate websocket route {path}")
                sockets[path] = _websocket_endpoint(pattern, entry.handler, middleware)
                continue
            _, endpoints = groups.setdefault(path, (pattern, {}))
            for method in entry.methods:
                if method in endpoints:
                    raise ValueError(f"duplicate route {method} {path}")
                endpoints[method] = _http_endpoint(pattern, entry.handler, middleware)
            if any(m.preflight for m in middleware):
                preflight.setdefault(path, middleware)
        # middleware that answers preflight requests needs OPTIONS routed through it on every path
        for path, middleware in preflight.items():
            pattern, endpoints = groups[path]
            if Method.OPTIONS not in endpoints:
                allow = ", ".join([*endpoints, Method.OPTIONS])
                endpoints[Method.OPTIONS] = _http_endpoint(pattern, _default_options(allow), middleware)
        return [_group(p, e) for p, e in groups.values()], list(sockets.values())

    def apply(self, app: Any) -> Any:
        """Register every route on `app` (FastAPI, Starlette, Flask, Tornado, Robyn or Falcon) and return it."""
        from .backends import apply

        return apply(self, app)
