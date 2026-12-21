import inspect
import types
import typing
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any

from .baseroute import PathPattern, join
from .messages import HTTPException, Request, Response, to_response
from .websocket import WebSocket, WebSocketDisconnect

__all__ = ("CompiledRoute", "CompiledWebSocket", "Router")

CallNext = Callable[[Request], Awaitable[Response]]
Middleware = Callable[[Request, CallNext], Awaitable[Any]]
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


@dataclass(frozen=True)
class _WebSocketRoute:
    path: str
    handler: Callable[..., Awaitable[None]]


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
    """Unwrap `X | None` / `Optional[X]` to `X`."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _coerce_query(name: str, raw: str, annotation: Any) -> Any:
    kind = _scalar(annotation)
    try:
        if kind is bool:
            lowered = raw.lower()
            if lowered in _TRUE or lowered in _FALSE:
                return lowered in _TRUE
            raise ValueError(raw)
        if kind in (int, float):
            return kind(raw)
    except ValueError:
        raise HTTPException(400, f"invalid value for query parameter '{name}': {raw!r}") from None
    return raw


def _binder(handler: Callable[..., Any], path_names: set[str], connection: type) -> Callable[[Any], dict[str, Any]]:
    """Plan how to call `handler` once, then bind each request (or websocket) to keyword arguments.

    A parameter receives the connection if annotated with Request/WebSocket or named request/websocket/ws,
    a path parameter if its name is in the path, and otherwise the query parameter of the same name.
    """
    try:
        hints = typing.get_type_hints(handler)
    except (NameError, TypeError):
        hints = {}
    names = ("request",) if connection is Request else ("websocket", "ws")
    plan: list[tuple[str, str, Any, Any]] = []
    for name, param in inspect.signature(handler).parameters.items():
        annotation = hints.get(name, param.annotation)
        if (isinstance(annotation, type) and issubclass(annotation, connection)) or name in names:
            plan.append((name, "connection", None, None))
        elif name in path_names:
            plan.append((name, "path", None, None))
        else:
            plan.append((name, "query", annotation, param.default))

    def bind(conn: Any) -> dict[str, Any]:
        kwargs = {}
        for name, source, annotation, default in plan:
            if source == "connection":
                kwargs[name] = conn
            elif source == "path":
                kwargs[name] = conn.path_params[name]
            elif name in conn.query:
                kwargs[name] = _coerce_query(name, conn.query[name], annotation)
            elif default is not _MISSING:
                kwargs[name] = default
            else:
                raise HTTPException(400, f"missing query parameter '{name}'")
        return kwargs

    return bind


def _http_endpoint(pattern: PathPattern, handler: Callable[..., Any], middleware: Sequence[Middleware]) -> HTTPEndpoint:
    bind = _binder(handler, {n for n, _ in pattern.params}, Request)

    async def call_handler(request: Request) -> Response:
        try:
            result = handler(**bind(request))
            if inspect.isawaitable(result):
                result = await result
            return to_response(result)
        except HTTPException as e:
            return e.to_response()

    chain: CallNext = call_handler
    for mw in reversed(middleware):
        chain = _wrap(mw, chain)

    async def endpoint(request: Request) -> Response:
        params = pattern.convert(request.path_params)
        if params is None:
            return Response("Not Found", 404)
        request.path_params = params
        try:
            return to_response(await chain(request))
        except HTTPException as e:
            return e.to_response()

    return endpoint


def _wrap(mw: Middleware, call_next: CallNext) -> CallNext:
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
        if endpoint is None and request.method == "HEAD":
            endpoint = endpoints.get("GET")
        if endpoint is None:
            return Response("Method Not Allowed", 405, {"allow": allow})
        return await endpoint(request)

    return CompiledRoute(pattern, tuple(endpoints), dispatch)


def _websocket_endpoint(pattern: PathPattern, handler: Callable[..., Awaitable[None]]) -> CompiledWebSocket:
    bind = _binder(handler, {n for n, _ in pattern.params}, WebSocket)

    async def dispatch(ws: WebSocket) -> None:
        params = pattern.convert(ws.path_params)
        if params is None:
            await ws.close(1008)
            return
        ws.path_params = params
        try:
            kwargs = bind(ws)
        except HTTPException:
            await ws.close(1008)
            return
        await ws._accept()
        try:
            await handler(**kwargs)
        except WebSocketDisconnect:
            ws.closed = True
        finally:
            await ws.close()

    return CompiledWebSocket(pattern, dispatch)


class Router:
    """A lazy collection of routes, websocket routes, middleware and sub-routers.

    Nothing is bound to a framework until `apply(app)`, so a router can be built in any order
    and applied to any number of apps, of any supported framework.
    """

    def __init__(self, prefix: str = ""):
        self.prefix = prefix
        self._entries: list[_Route | _WebSocketRoute | _Include] = []
        self._middleware: list[Middleware] = []

    def add_route(self, path: str, handler: Callable[..., Any], methods: Sequence[str] = ("GET",)) -> None:
        PathPattern(path)
        self._entries.append(_Route(path, tuple(m.upper() for m in methods), handler))

    def add_websocket_route(self, path: str, handler: Callable[..., Awaitable[None]]) -> None:
        PathPattern(path)
        if not inspect.iscoroutinefunction(handler):
            raise TypeError(f"websocket handler {handler!r} must be an async function")
        self._entries.append(_WebSocketRoute(path, handler))

    def add_middleware(self, middleware: Middleware) -> None:
        if not inspect.iscoroutinefunction(middleware):
            raise TypeError(f"middleware {middleware!r} must be an async function")
        self._middleware.append(middleware)

    def include(self, router: "Router", prefix: str = "") -> None:
        self._entries.append(_Include(router, prefix))

    def route(self, path: str, methods: Sequence[str] = ("GET",)) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self.add_route(path, handler, methods)
            return handler

        return decorator

    def get(self, path: str):
        return self.route(path, ("GET",))

    def post(self, path: str):
        return self.route(path, ("POST",))

    def put(self, path: str):
        return self.route(path, ("PUT",))

    def patch(self, path: str):
        return self.route(path, ("PATCH",))

    def delete(self, path: str):
        return self.route(path, ("DELETE",))

    def options(self, path: str):
        return self.route(path, ("OPTIONS",))

    def websocket(self, path: str) -> Callable[[Callable[..., Awaitable[None]]], Callable[..., Awaitable[None]]]:
        def decorator(handler: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
            self.add_websocket_route(path, handler)
            return handler

        return decorator

    def middleware(self, middleware: Middleware) -> Middleware:
        """Register `async def mw(request, call_next)`. The first registered runs outermost."""
        self.add_middleware(middleware)
        return middleware

    def _flatten(self, prefix: str, middleware: tuple[Middleware, ...]):
        prefix = join(prefix, self.prefix) if self.prefix else prefix
        middleware = (*middleware, *self._middleware)
        for entry in self._entries:
            if isinstance(entry, _Include):
                yield from entry.router._flatten(join(prefix, entry.prefix) if entry.prefix else prefix, middleware)
            else:
                yield join(prefix, entry.path), entry, middleware

    def compile(self) -> tuple[list[CompiledRoute], list[CompiledWebSocket]]:
        """Resolve prefixes, middleware and handler signatures into framework-neutral endpoints."""
        groups: dict[str, tuple[PathPattern, dict[str, HTTPEndpoint]]] = {}
        sockets: dict[str, CompiledWebSocket] = {}
        for path, entry, middleware in self._flatten("", ()):
            pattern = PathPattern(path)
            if isinstance(entry, _WebSocketRoute):
                if path in sockets:
                    raise ValueError(f"duplicate websocket route {path}")
                sockets[path] = _websocket_endpoint(pattern, entry.handler)
                continue
            _, endpoints = groups.setdefault(path, (pattern, {}))
            for method in entry.methods:
                if method in endpoints:
                    raise ValueError(f"duplicate route {method} {path}")
                endpoints[method] = _http_endpoint(pattern, entry.handler, middleware)
        return [_group(p, e) for p, e in groups.values()], list(sockets.values())

    def apply(self, app: Any) -> Any:
        """Register every route on `app` (FastAPI, Starlette, Flask, Tornado, Robyn or Falcon) and return it."""
        from .backends import apply

        return apply(self, app)
