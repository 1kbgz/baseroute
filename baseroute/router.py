import functools
import inspect
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ._threads import call_sync
from .baseroute import PathPattern, join
from .exceptions import HTTPException, MethodNotAllowed, NotFound, RequestValidationError, WebSocketDisconnect, WebSocketException
from .middleware import Middleware, as_middleware
from .models import Adapter, adapter_for, is_model
from .requests import Request
from .responses import JSONResponse, Response, to_response
from .signature import Signature
from .status import Method, WebSocketClose
from .websocket import WebSocket

if TYPE_CHECKING:
    from .openapi import OpenAPI

__all__ = ("CompiledRoute", "CompiledWebSocket", "Operation", "RouteInfo", "Router")

CallNext = Callable[[Request], Awaitable[Response]]
HTTPEndpoint = Callable[[Request], Coroutine[Any, Any, Response]]
WebSocketEndpoint = Callable[[WebSocket], Coroutine[Any, Any, None]]


@dataclass(frozen=True)
class RouteInfo:
    """Route options that describe the route in the OpenAPI schema and set its default status code."""

    summary: str | None = None
    description: str | None = None
    tags: tuple[str, ...] = ()
    operation_id: str | None = None
    deprecated: bool = False
    include_in_schema: bool = True
    status: int | None = None
    response_model: Any = None
    responses: Mapping[int | str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _Route:
    path: str
    methods: tuple[str, ...]
    handler: Callable[..., Any]
    middleware: tuple[Middleware, ...] = ()
    info: RouteInfo = RouteInfo()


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
class Operation:
    """One method on one path, as the OpenAPI generator sees it."""

    method: str
    handler: Callable[..., Any]
    info: RouteInfo
    signature: Signature
    response_adapter: Adapter | None
    middleware: tuple[Middleware, ...]


@dataclass(frozen=True)
class CompiledRoute:
    """Every method registered on one path, behind a single dispatcher. Backends register one native route per entry."""

    pattern: PathPattern
    methods: tuple[str, ...]
    dispatch: HTTPEndpoint
    operations: Mapping[str, Operation] = field(default_factory=dict)
    endpoints: Mapping[str, HTTPEndpoint] = field(default_factory=dict)

    def endpoint(self, method: str) -> HTTPEndpoint:
        """The endpoint for one of `methods`, or GET's for HEAD, for frameworks that route by method themselves."""
        return self.endpoints.get(method) or self.endpoints[Method.GET]


@dataclass(frozen=True)
class CompiledWebSocket:
    pattern: PathPattern
    dispatch: WebSocketEndpoint


def _response_adapter(handler: Callable[..., Any], info: RouteInfo, signature: Signature) -> Adapter | None:
    model = info.response_model if info.response_model is not None else signature.returns
    return adapter_for(model) if model is not inspect.Parameter.empty and is_model(model) else None


def _finish(result: Any, adapter: Adapter | None, info: RouteInfo) -> Response:
    if adapter is None and info.status is None and (type(result) is dict or type(result) is list):
        # the common case, a plain dict or list, without the checks below
        return JSONResponse(result)
    if isinstance(result, Response):
        return result
    status, headers = None, None
    if isinstance(result, tuple) and 2 <= len(result) <= 3:
        result, status, *rest = result
        headers = rest[0] if rest else None
    if adapter is not None:
        response = JSONResponse(adapter.dump(adapter.validate(result)))
    else:
        response = JSONResponse(result) if isinstance(result, (dict, list)) else to_response(result)
    if status is not None:
        response.status = int(status)
    elif info.status is not None and response.status != 204:
        response.status = info.status
    if headers:
        for k, v in headers.items():
            response.headers[k] = v
    return response


def _convert(convert: Callable[[Any], dict[str, Any] | None], request: Request) -> bool:
    params = convert(request.path_params)
    if params is None:
        return False
    request.path_params = params
    return True


def _operation(pattern: PathPattern, method: str, entry: _Route, middleware: tuple[Middleware, ...]) -> tuple[Operation, HTTPEndpoint]:
    signature = Signature(entry.handler, {n for n, _ in pattern.params}, Request)
    adapter = _response_adapter(entry.handler, entry.info, signature)
    handler, info = entry.handler, entry.info
    is_async = inspect.iscoroutinefunction(handler)
    bind = signature.bind if signature.parameters and signature.reads_body else None
    bind_now = signature.bind_now if signature.parameters and not signature.reads_body else None
    convert = pattern.convert if pattern.params else None
    # without middleware the handler is the whole endpoint, so it converts the path itself
    own_convert = None if middleware else convert

    async def call_handler(request: Request) -> Response:
        if own_convert is not None:
            # `_convert`, inlined: this is the whole endpoint on routes without middleware
            params = own_convert(request.path_params)
            if params is None:
                return NotFound().to_response()
            request.path_params = params
        try:
            kwargs = bind_now(request) if bind_now is not None else await bind(request) if bind is not None else {}
            if is_async:
                result = await handler(**kwargs)
            else:
                result = await call_sync(handler, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
            return _finish(result, adapter, info)
        except HTTPException as e:
            return e.to_response()

    chain: CallNext = call_handler
    for mw in reversed(middleware):
        chain = _wrap(mw.http, chain)

    async def endpoint(request: Request) -> Response:
        if convert is not None and not _convert(convert, request):
            return NotFound().to_response()
        try:
            return to_response(await chain(request))
        except HTTPException as e:
            return e.to_response()

    return Operation(method, handler, info, signature, adapter, middleware), endpoint if middleware else call_handler


def _wrap(mw: Callable[[Request, CallNext], Awaitable[Any]], call_next: CallNext) -> CallNext:
    async def wrapped(request: Request) -> Response:
        try:
            return to_response(await mw(request, call_next))
        except HTTPException as e:
            return e.to_response()

    return wrapped


def _group(pattern: PathPattern, endpoints: dict[str, HTTPEndpoint], operations: dict[str, Operation]) -> CompiledRoute:
    allow = ", ".join(endpoints)

    async def dispatch(request: Request) -> Response:
        endpoint = endpoints.get(request.method)
        if endpoint is None and request.method == Method.HEAD:
            endpoint = endpoints.get(Method.GET)
        if endpoint is None:
            return MethodNotAllowed(headers={"allow": allow}).to_response()
        return await endpoint(request)

    return CompiledRoute(pattern, tuple(endpoints), dispatch, operations, endpoints)


def _websocket_endpoint(pattern: PathPattern, handler: Callable[..., Awaitable[None]], middleware: Sequence[Middleware]) -> CompiledWebSocket:
    signature = Signature(handler, {n for n, _ in pattern.params}, WebSocket)

    async def call_handler(ws: WebSocket) -> None:
        kwargs = await signature.bind(ws)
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
            await ws.close(WebSocketClose.POLICY_VIOLATION, _close_reason(e))
        finally:
            await ws.close()

    return CompiledWebSocket(pattern, dispatch)


def _close_reason(e: HTTPException) -> str:
    if isinstance(e, RequestValidationError):
        reason = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors)
    else:
        reason = e.detail if isinstance(e.detail, str) else type(e).__name__
    # close frames allow 123 bytes of reason
    return reason.encode()[:123].decode(errors="ignore")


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

    def add_route(
        self,
        path: str,
        handler: Callable[..., Any],
        methods: Sequence[str] = (Method.GET,),
        *,
        middleware: Sequence[Any] = (),
        tags: Sequence[str] = (),
        **info: Any,
    ) -> None:
        """Register `handler`. Keyword options other than `middleware` are `RouteInfo` fields."""
        PathPattern(path)
        stack = tuple(as_middleware(m) for m in middleware)
        self._entries.append(_Route(path, tuple(str(m).upper() for m in methods), handler, stack, RouteInfo(tags=tuple(tags), **info)))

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

    def route(self, path: str, methods: Sequence[str] = (Method.GET,), **options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator form of `add_route`."""

        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self.add_route(path, handler, methods, **options)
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
        groups: dict[str, tuple[PathPattern, dict[str, HTTPEndpoint], dict[str, Operation]]] = {}
        preflight: dict[str, tuple[Middleware, ...]] = {}
        sockets: dict[str, CompiledWebSocket] = {}
        for path, entry, middleware in self._flatten("", ()):
            pattern = PathPattern(path)
            if isinstance(entry, _WebSocketRoute):
                if path in sockets:
                    raise ValueError(f"duplicate websocket route {path}")
                sockets[path] = _websocket_endpoint(pattern, entry.handler, middleware)
                continue
            _, endpoints, operations = groups.setdefault(path, (pattern, {}, {}))
            for method in entry.methods:
                if method in endpoints:
                    raise ValueError(f"duplicate route {method} {path}")
                operations[method], endpoints[method] = _operation(pattern, method, entry, middleware)
            if any(m.preflight for m in middleware):
                preflight.setdefault(path, middleware)
        # middleware that answers preflight requests needs OPTIONS routed through it on every path
        for path, middleware in preflight.items():
            pattern, endpoints, _ = groups[path]
            if Method.OPTIONS not in endpoints:
                allow = ", ".join([*endpoints, Method.OPTIONS])
                entry = _Route(path, (Method.OPTIONS,), _default_options(allow), info=RouteInfo(include_in_schema=False))
                _, endpoints[Method.OPTIONS] = _operation(pattern, Method.OPTIONS, entry, middleware)
        return [_group(*group) for group in groups.values()], list(sockets.values())

    def apply(self, app: Any, *, openapi: "OpenAPI | None" = None) -> Any:
        """Register every route on `app` (FastAPI, Starlette, Litestar, Flask, Tornado, Robyn, Falcon or aiohttp) and return it.

        FastAPI, Robyn and Litestar always get the routes added to their own OpenAPI document. On other frameworks,
        pass `openapi` to serve a document, Swagger UI, and ReDoc.
        """
        from .backends import apply

        return apply(self, app, openapi)
