import functools
import inspect
import re
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ._threads import call_sync
from .background import BackgroundTasks
from .baseroute import PathPattern, join
from .connection import Connection
from .datastructures import URL
from .exceptions import HTTPException, MethodNotAllowed, NotFound, RequestValidationError, WebSocketDisconnect, WebSocketException
from .mcp import create_server, routes as mcp_routes
from .middleware import Middleware, as_middleware
from .models import Adapter, adapter_for, is_model
from .requests import Request
from .responses import JSONResponse, Response, to_response
from .signature import Signature
from .status import Method, WebSocketClose
from .websocket import WebSocket

if TYPE_CHECKING:
    from fastmcp import FastMCP

    from .openapi import OpenAPI

__all__ = ("CompiledMount", "CompiledRoute", "CompiledWebSocket", "Operation", "RouteInfo", "Router")

CallNext = Callable[[Request], Awaitable[Response]]
HTTPEndpoint = Callable[[Request], Coroutine[Any, Any, Response]]
WebSocketEndpoint = Callable[[WebSocket], Coroutine[Any, Any, None]]


@dataclass(frozen=True)
class RouteInfo:
    """Route options that describe the route in the OpenAPI schema and set its default status code."""

    summary: str | None = None
    name: str | None = None
    """The route's name, used in place of the handler's name for the default summary and operation ID."""
    description: str | None = None
    tags: tuple[str, ...] = ()
    operation_id: str | None = None
    deprecated: bool = False
    include_in_schema: bool = True
    status: int | None = None
    response_model: Any = None
    responses: Mapping[int | str, Any] = field(default_factory=dict)
    openapi_extra: Mapping[str, Any] | None = None
    """Merged into the generated operation: mappings merge, lists extend, other values replace."""


_PARAM = re.compile(r"\{(\w+)(:path)?\}")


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
    accept: bool = True


@dataclass(frozen=True)
class _Mount:
    path: str
    app: Any
    middleware: tuple[Middleware, ...] = ()


@dataclass(frozen=True)
class _MCP:
    path: str
    server: Any
    allowed_hosts: tuple[str, ...]
    middleware: tuple[Middleware, ...] = ()


@dataclass(frozen=True)
class _Include:
    router: "Router"
    prefix: str
    tags: tuple[str, ...] = ()
    middleware: tuple[Middleware, ...] = ()


@dataclass(frozen=True)
class Operation:
    """One method on one path, as the OpenAPI generator sees it."""

    method: str
    handler: Callable[..., Any]
    info: RouteInfo
    signature: Signature
    response_adapter: Adapter | None
    middleware: tuple[Middleware, ...]
    on_error: "ErrorResponder | None" = None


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

    def direct(
        self,
        wrap: Callable[[Any], Request],
        respond: Callable[[Response, Any], Awaitable[Any]],
        json: Callable[[Any, Any], Any],
    ) -> dict[str, Callable[[Any], Coroutine[Any, Any, Any]]]:
        """Per method, and for HEAD when only GET is registered, a coroutine from the framework's own request to what it sends.

        `wrap(native)` makes the Request, `respond(response, native)` converts a Response, and on a route without
        middleware `json(data, native)` converts a plain dict or list result, which then needs no Response at all.
        """
        out = {}
        for method in self.methods:
            operation = self.operations.get(method)
            if operation is None or operation.middleware:
                out[method] = _respond_to(self.endpoints[method], wrap, respond)
            else:
                out[method] = _call_handler(self.pattern.convert if self.pattern.params else None, operation, wrap, respond, json)
        if Method.GET in out:
            out.setdefault(Method.HEAD, out[Method.GET])
        return out


def _respond_to(endpoint: HTTPEndpoint, wrap: Callable[[Any], Request], respond: Callable[[Response, Any], Awaitable[Any]]) -> Any:
    async def call(request: Any) -> Any:
        return await respond(await endpoint(wrap(request)), request)

    return call


@dataclass(frozen=True)
class CompiledWebSocket:
    pattern: PathPattern
    dispatch: WebSocketEndpoint


@dataclass(frozen=True)
class CompiledMount:
    """An ASGI app serving every path under `path`, with the middleware that runs before it."""

    path: str
    app: Any
    middleware: tuple[Middleware, ...]


def _response_adapter(handler: Callable[..., Any], info: RouteInfo, signature: Signature) -> Adapter | None:
    if info.response_model is not None:
        return adapter_for(info.response_model)
    model = signature.returns
    # classes that define their own pydantic schema count as models here
    if is_model(model) or (inspect.isclass(model) and hasattr(model, "__get_pydantic_core_schema__")):
        return adapter_for(model)
    return None


def _finish(result: Any, adapter: Adapter | None, info: RouteInfo) -> Response:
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


def _json_response(data: Any, request: Request) -> Response:
    return JSONResponse(data)


def _call_handler(
    convert: Callable[[Any], dict[str, Any] | None] | None,
    operation: Operation,
    wrap: Callable[[Any], Request] | None,
    respond: Callable[[Response, Any], Awaitable[Any]] | None,
    json: Callable[[Any, Any], Any],
) -> Callable[[Any], Coroutine[Any, Any, Any]]:
    """Convert the path, bind the arguments, call the handler and build the response, in one coroutine.

    Without `wrap` the argument is the Request, and without `respond` the Response is returned as it is.
    """
    handler, info, signature, adapter = operation.handler, operation.info, operation.signature, operation.response_adapter
    on_error = operation.on_error
    is_async = inspect.iscoroutinefunction(handler)
    bind = signature.bind if signature.parameters and signature.reads_body else None
    bind_now = signature.bind_now if signature.parameters and not signature.reads_body else None
    status = info.status
    background = signature.uses_background

    async def call_handler(request: Any) -> Any:
        conn = request if wrap is None else wrap(request)
        if convert is not None:
            params = convert(conn.path_params)
            if params is None:
                response = NotFound().to_response() if on_error is None else await on_error(NotFound(), conn)
                return response if respond is None else await respond(response, request)
            conn.path_params = params
        try:
            kwargs = bind_now(conn) if bind_now is not None else await bind(conn) if bind is not None else {}
            if is_async:
                result = await handler(**kwargs)
            else:
                result = await call_sync(handler, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
            if status is None and not background:
                if adapter is not None and not isinstance(result, (Response, tuple)):
                    result = adapter.dump(adapter.validate(result))
                    if type(result) is not dict and type(result) is not list:
                        result = JSONResponse(result)
                # the common case, a plain dict or list, goes to `json` without a Response
                if type(result) is dict or type(result) is list:
                    return json(result, request)
            response = _finish(result, adapter, info)
            if background:
                _attach(response, conn._background_tasks)
        except HTTPException as e:
            response = e.to_response() if on_error is None else await on_error(e, conn)
        except Exception as e:
            if on_error is None:
                raise
            response = await on_error(e, conn)
        return response if respond is None else await respond(response, request)

    return call_handler


def _attach(response: Response, tasks: BackgroundTasks) -> None:
    if not tasks.tasks or response.background is tasks:
        return
    if response.background is not None:
        tasks.add_task(response.background)
    response.background = tasks


def _operation(
    pattern: PathPattern, method: str, entry: _Route, middleware: tuple[Middleware, ...], handlers: Mapping[Any, Callable[..., Any]] | None = None
) -> tuple[Operation, HTTPEndpoint]:
    signature = Signature(entry.handler, {n for n, _ in pattern.params}, Request)
    on_error = _error_responder(handlers) if handlers else None
    operation = Operation(method, entry.handler, entry.info, signature, _response_adapter(entry.handler, entry.info, signature), middleware, on_error)
    convert = pattern.convert if pattern.params else None
    if not middleware:
        # without middleware the handler is the whole endpoint, so it converts the path itself
        return operation, _call_handler(convert, operation, None, None, _json_response)
    chain: CallNext = _call_handler(None, operation, None, None, _json_response)
    for mw in reversed(middleware):
        chain = _wrap(mw.http, chain, on_error)

    async def endpoint(request: Request) -> Response:
        if convert is not None and not _convert(convert, request):
            return NotFound().to_response() if on_error is None else await on_error(NotFound(), request)
        try:
            return to_response(await chain(request))
        except HTTPException as e:
            return e.to_response()

    return operation, endpoint


def _wrap(mw: Callable[[Request, CallNext], Awaitable[Any]], call_next: CallNext, on_error: "ErrorResponder | None" = None) -> CallNext:
    async def wrapped(request: Request) -> Response:
        try:
            return to_response(await mw(request, call_next))
        except HTTPException as e:
            return e.to_response() if on_error is None else await on_error(e, request)
        except Exception as e:
            if on_error is None:
                raise
            return await on_error(e, request)

    return wrapped


ErrorResponder = Callable[[Exception, Request], Awaitable[Response]]


def _error_responder(handlers: Mapping[Any, Callable[..., Any]]) -> ErrorResponder:
    """Turn an exception into a response with the handler registered for its status (HTTPException only) or its class."""

    async def on_error(exc: Exception, request: Request) -> Response:
        handler = handlers.get(exc.status) if isinstance(exc, HTTPException) else None
        if handler is None:
            handler = next((handlers[cls] for cls in type(exc).__mro__ if cls in handlers), None)
        if handler is None:
            if isinstance(exc, HTTPException):
                return exc.to_response()
            raise exc
        try:
            if inspect.iscoroutinefunction(handler):
                result = await handler(request, exc)
            else:
                result = await call_sync(handler, request, exc)
                if inspect.isawaitable(result):
                    result = await result
            return to_response(result)
        except HTTPException as e:
            return e.to_response()

    return on_error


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


def _websocket_endpoint(
    pattern: PathPattern, handler: Callable[..., Awaitable[None]], middleware: Sequence[Middleware], accept: bool = True
) -> CompiledWebSocket:
    signature = Signature(handler, {n for n, _ in pattern.params}, WebSocket)

    async def call_handler(ws: WebSocket) -> None:
        kwargs = await signature.bind(ws)
        if accept:
            await ws.accept()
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

    A route path of `/` under a prefix is the prefix itself (`/items`), or with `trailing_slash=True` the prefix
    and a slash (`/items/`), as in FastAPI. `trailing_slash` covers this router's own routes, not those of routers included in it.
    """

    def __init__(self, prefix: str = "", *, middleware: Sequence[Any] = (), tags: Sequence[str] = (), trailing_slash: bool = False):
        self.prefix = prefix
        self.tags = tuple(tags)
        self.trailing_slash = trailing_slash
        self._entries: list[_Route | _WebSocketRoute | _Mount | _MCP | _Include] = []
        self._middleware: list[Middleware] = [as_middleware(m) for m in middleware]
        self._exception_handlers: dict[Any, Callable[..., Any]] = {}
        # route names to path patterns, as of the last compile
        self._url_names: dict[str, PathPattern] | None = None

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

    def add_websocket_route(self, path: str, handler: Callable[..., Awaitable[None]], *, middleware: Sequence[Any] = (), accept: bool = True) -> None:
        """Register `handler`. With `accept=False` the handler accepts the connection itself, with `ws.accept()` or on `ws.native`."""
        PathPattern(path)
        if not inspect.iscoroutinefunction(handler):
            raise TypeError(f"websocket handler {handler!r} must be an async function")
        stack = tuple(as_middleware(m, websocket=True) for m in middleware)
        self._entries.append(_WebSocketRoute(path, handler, stack, accept))

    def mount(self, path: str, app: Any, *, middleware: Sequence[Any] = ()) -> None:
        """Serve every path under `path` with the ASGI app `app`, behind the router's middleware.

        Middleware sees each request or websocket first, and the app gets the original scope with `path` added to its
        `root_path`, as Starlette's `Mount` does. Mounts need an ASGI framework: FastAPI, Starlette, Quart, Litestar or Falcon's ASGI app.
        """
        if PathPattern(path).params:
            raise ValueError(f"mount path {path!r} cannot have parameters")
        self._entries.append(_Mount(path.rstrip("/"), app, tuple(as_middleware(m) for m in middleware)))

    def mcp(self, path: str = "/mcp", *, allowed_hosts: Sequence[str] = (), **options: Any) -> "FastMCP":
        """Serve a new FastMCP server at `path`, behind the router's middleware, and return it to register tools on.

        `options` go to `FastMCP()`. Requests must be for localhost or one of `allowed_hosts`. Needs the `mcp` extra.
        """
        if PathPattern(path).params:
            raise ValueError(f"MCP path {path!r} cannot have parameters")
        server = create_server(**options)
        self._entries.append(_MCP(path, server, tuple(allowed_hosts)))
        return server

    def add_middleware(self, middleware: Any, *, websocket: bool = False) -> None:
        """Add a Middleware instance, or an async function: `(request, call_next)`, or `(ws, call_next)` with `websocket=True`."""
        self._middleware.append(as_middleware(middleware, websocket))

    def add_exception_handler(self, key: int | type[Exception], handler: Callable[..., Any]) -> None:
        """Answer an exception from this router's HTTP routes, and those of routers included in it, with `handler(request, exc)`.

        `key` is an exception class, which also matches its subclasses, or a status code, which matches an `HTTPException`
        with that status. `handler` is sync or async and returns what a route handler may return.
        """
        if not (isinstance(key, int) or (inspect.isclass(key) and issubclass(key, Exception))):
            raise TypeError(f"exception handler key must be a status code or an Exception subclass, not {key!r}")
        self._exception_handlers[key] = handler

    def exception_handler(self, key: int | type[Exception]) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator form of `add_exception_handler`."""

        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self.add_exception_handler(key, handler)
            return handler

        return decorator

    def include(self, router: "Router", prefix: str = "", *, tags: Sequence[str] = (), middleware: Sequence[Any] = ()) -> None:
        """Include `router`'s entries under `prefix`, with `tags` added to its routes and `middleware` run around them."""
        self._entries.append(_Include(router, prefix, tuple(tags), tuple(as_middleware(m) for m in middleware)))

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

    def websocket(
        self, path: str, *, middleware: Sequence[Any] = (), accept: bool = True
    ) -> Callable[[Callable[..., Awaitable[None]]], Callable[..., Awaitable[None]]]:
        """Decorator form of `add_websocket_route`."""

        def decorator(handler: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
            self.add_websocket_route(path, handler, middleware=middleware, accept=accept)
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

    def _flatten(self, prefix: str, middleware: tuple[Middleware, ...], tags: tuple[str, ...], handlers: Mapping[Any, Callable[..., Any]]):
        prefix = join(prefix, self.prefix) if self.prefix else prefix
        middleware = (*middleware, *self._middleware)
        tags = (*tags, *self.tags)
        # a router's own handlers take precedence over those of the routers that include it
        handlers = {**handlers, **self._exception_handlers} if self._exception_handlers else handlers
        for entry in self._entries:
            if isinstance(entry, _Include):
                yield from entry.router._flatten(
                    join(prefix, entry.prefix) if entry.prefix else prefix, (*middleware, *entry.middleware), (*tags, *entry.tags), handlers
                )
            else:
                if tags and isinstance(entry, _Route):
                    entry = replace(entry, info=replace(entry.info, tags=tuple(dict.fromkeys((*tags, *entry.info.tags)))))
                path = f"{prefix.rstrip('/')}/" if self.trailing_slash and entry.path == "/" else join(prefix, entry.path)
                yield path, entry, (*middleware, *entry.middleware), handlers

    def _resolved(self):
        """The flattened entries, with each MCP server replaced by the routes that serve it."""
        for path, entry, middleware, handlers in self._flatten("", (), (), {}):
            if not isinstance(entry, _MCP):
                yield path, entry, middleware, handlers
                continue
            if PathPattern(path).params:
                raise ValueError(f"MCP path {path!r} cannot have parameters")
            for route_path, methods, handler, public in mcp_routes(entry.server, path, entry.allowed_hosts):
                route = _Route(route_path, methods, handler, info=RouteInfo(include_in_schema=False))
                yield route_path, route, () if public else middleware, handlers

    def compile(self) -> tuple[list[CompiledRoute], list[CompiledWebSocket]]:
        """Resolve prefixes, middleware and handler signatures into framework-neutral endpoints."""
        groups: dict[str, tuple[PathPattern, dict[str, HTTPEndpoint], dict[str, Operation]]] = {}
        preflight: dict[str, tuple[tuple[Middleware, ...], Mapping[Any, Callable[..., Any]]]] = {}
        sockets: dict[str, CompiledWebSocket] = {}
        for path, entry, middleware, handlers in self._resolved():
            if isinstance(entry, _Mount):
                continue
            pattern = PathPattern(path)
            if isinstance(entry, _WebSocketRoute):
                if path in sockets:
                    raise ValueError(f"duplicate websocket route {path}")
                sockets[path] = _websocket_endpoint(pattern, entry.handler, middleware, entry.accept)
                continue
            _, endpoints, operations = groups.setdefault(path, (pattern, {}, {}))
            for method in entry.methods:
                if method in endpoints:
                    raise ValueError(f"duplicate route {method} {path}")
                operations[method], endpoints[method] = _operation(pattern, method, entry, middleware, handlers)
            if any(m.preflight for m in middleware):
                preflight.setdefault(path, (middleware, handlers))
        # middleware that answers preflight requests needs OPTIONS routed through it on every path
        for path, (middleware, handlers) in preflight.items():
            pattern, endpoints, _ = groups[path]
            if Method.OPTIONS not in endpoints:
                allow = ", ".join([*endpoints, Method.OPTIONS])
                entry = _Route(path, (Method.OPTIONS,), _default_options(allow), info=RouteInfo(include_in_schema=False))
                _, endpoints[Method.OPTIONS] = _operation(pattern, Method.OPTIONS, entry, middleware, handlers)
        self._url_names = self._names()
        return [_group(*group) for group in groups.values()], list(sockets.values())

    def _names(self) -> dict[str, PathPattern]:
        names: dict[str, PathPattern] = {}
        for path, entry, _, _ in self._flatten("", (), (), {}):
            if isinstance(entry, _Route):
                names.setdefault(entry.info.name or getattr(entry.handler, "__name__", ""), PathPattern(path))
        return names

    def url_path_for(self, name: str, /, **path_params: Any) -> str:
        """The path of the route named `name`, with `path_params` filled in and percent-encoded.

        A route's name is its `name` option, or else its handler's `__name__`. Paths include the prefixes of this router
        and the routers included in it, as of the last `compile` or `apply`; before either, they are worked out on each call.
        Raises `KeyError` for an unknown name and `ValueError` for missing, extra, or invalid parameters.
        """
        names = self._url_names if self._url_names is not None else self._names()
        if name not in names:
            raise KeyError(f"no route named {name!r}")
        pattern = names[name]
        expected = {param for param, _ in pattern.params}
        if set(path_params) != expected:
            raise ValueError(f"route {name!r} takes path parameters {sorted(expected)}, not {sorted(path_params)}")
        values = {key: str(value) for key, value in path_params.items()}
        if pattern.convert(values) is None:
            raise ValueError(f"path parameters {values} do not match {pattern.template}")

        def fill(match: re.Match) -> str:
            # a path converter's value may hold slashes; any other value is one segment
            return quote(values[match[1]], safe="/" if match[2] else "")

        return _PARAM.sub(fill, pattern.render("starlette"))

    def url_for(self, conn: Connection, name: str, /, **path_params: Any) -> URL:
        """The absolute URL of the route named `name` for a request or websocket: its scheme, host, `root_path`, and `url_path_for`."""
        return URL(f"{conn.url.scheme}://{conn.url.netloc}{conn.root_path}{self.url_path_for(name, **path_params)}")

    def compile_mounts(self) -> list[CompiledMount]:
        """Resolve prefixes and middleware for the mounted apps."""
        mounts: dict[str, CompiledMount] = {}
        for path, entry, middleware, _ in self._flatten("", (), (), {}):
            if isinstance(entry, _Mount):
                # requests are matched against mounts before routes on some frameworks, so a mount at / would hide every route
                if path == "/":
                    raise ValueError("cannot mount an app at /")
                if path in mounts:
                    raise ValueError(f"duplicate mount {path}")
                mounts[path] = CompiledMount(path, entry.app, middleware)
        return list(mounts.values())

    def apply(self, app: Any, *, openapi: "OpenAPI | None" = None, native_json: bool = False) -> Any:
        """Register every route on `app` (FastAPI, Starlette, Litestar, Flask, Tornado, Robyn, Falcon or aiohttp) and return it.

        FastAPI, Robyn and Litestar always get the routes added to their own OpenAPI document. On other frameworks,
        pass `openapi` to serve a document, Swagger UI, and ReDoc.

        `native_json=True` lets Robyn encode plain dict and list results itself, as it does for its own handlers. That is faster,
        but Robyn's encoder differs from baseroute's on some values; the reference lists them. Other frameworks ignore it.
        """
        from .backends import apply

        return apply(self, app, openapi, native_json=native_json)

    def asgi(self, *, openapi: "OpenAPI | None" = None) -> Any:
        """An ASGI app serving every route, websocket and mount, for any ASGI server, without a framework.

        Pass `openapi` to serve a document, Swagger UI, and ReDoc.
        """
        from .backends import asgi

        return asgi(self, openapi)

    def wsgi(self, *, openapi: "OpenAPI | None" = None) -> Any:
        """A WSGI app serving every route, for any WSGI server, without a framework. WSGI has no websockets or mounts.

        Pass `openapi` to serve a document, Swagger UI, and ReDoc.
        """
        from .backends import wsgi

        return wsgi(self, openapi)
