import inspect
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, ClassVar

from .requests import Request
from .responses import PlainTextResponse, Response
from .websocket import WebSocket

__all__ = ("CORS", "MaxBodySize", "Middleware")

CallNext = Callable[[Request], Awaitable[Response]]
CallNextWebSocket = Callable[[WebSocket], Awaitable[None]]


class Middleware:
    """Base class for middleware that handles HTTP requests, websockets, or both.

    Override `http` and/or `websocket`; each default passes the connection straight through.
    A websocket middleware runs before the connection is accepted, so raising `WebSocketException`
    or `HTTPException` there rejects the handshake.
    """

    preflight: ClassVar[bool] = False
    """Set to True to have baseroute route OPTIONS requests on every path through this middleware."""

    async def http(self, request: Request, call_next: CallNext) -> Any:
        return await call_next(request)

    async def websocket(self, ws: WebSocket, call_next: CallNextWebSocket) -> None:
        await call_next(ws)

    def openapi_security(self) -> tuple[dict[str, Any], list[dict[str, list[str]]]]:
        """OpenAPI security schemes this middleware enforces, and the alternative requirements that satisfy it.

        Returns `(schemes, alternatives)`: `schemes` maps names to security scheme objects, and each alternative maps
        scheme names to required scopes. The default, `({}, [])`, means the middleware does not authenticate.
        """
        return {}, []


class _HTTPFunction(Middleware):
    def __init__(self, fn: Callable[[Request, CallNext], Awaitable[Any]]):
        self.fn = fn

    async def http(self, request: Request, call_next: CallNext) -> Any:
        return await self.fn(request, call_next)


class _WebSocketFunction(Middleware):
    def __init__(self, fn: Callable[[WebSocket, CallNextWebSocket], Awaitable[None]]):
        self.fn = fn

    async def websocket(self, ws: WebSocket, call_next: CallNextWebSocket) -> None:
        await self.fn(ws, call_next)


def as_middleware(middleware: Any, websocket: bool = False) -> Middleware:
    """Accept a Middleware instance, or an async function taking (request, call_next) / (ws, call_next)."""
    if isinstance(middleware, Middleware):
        return middleware
    if not inspect.iscoroutinefunction(middleware):
        raise TypeError(f"middleware {middleware!r} must be a Middleware instance or an async function")
    return _WebSocketFunction(middleware) if websocket else _HTTPFunction(middleware)


class MaxBodySize(Middleware):
    """Answer 413 when a request's body is larger than `max_size` bytes.

    The limit applies when the body is read: a content-length over it is refused before reading, and a body without one
    is refused as soon as more bytes than that have arrived. On a route under several `MaxBodySize`, the innermost wins,
    so a router can set a small default and one route a larger limit.
    """

    def __init__(self, max_size: int):
        if max_size < 0:
            raise ValueError("max_size must be 0 or more")
        self.max_size = max_size

    async def http(self, request: Request, call_next: CallNext) -> Any:
        request.max_body_size = self.max_size
        return await call_next(request)


class CORS(Middleware):
    """Cross-origin resource sharing. Answers preflight requests and adds CORS headers to responses.

    Use `"*"` in `allow_origins`, `allow_methods`, or `allow_headers` to allow any value.
    """

    preflight = True

    def __init__(
        self,
        allow_origins: Sequence[str] = (),
        *,
        allow_origin_regex: str | None = None,
        allow_methods: Sequence[str] = ("GET",),
        allow_headers: Sequence[str] = (),
        allow_credentials: bool = False,
        expose_headers: Sequence[str] = (),
        max_age: int = 600,
    ):
        self.any_origin = "*" in allow_origins
        self.origins = set(allow_origins)
        self.origin_regex = re.compile(allow_origin_regex) if allow_origin_regex else None
        self.any_method = "*" in allow_methods
        self.methods = {m.upper() for m in allow_methods if m != "*"}
        self.any_header = "*" in allow_headers
        self.headers = {h.lower() for h in allow_headers if h != "*"}
        self.credentials = allow_credentials
        self.expose = ", ".join(expose_headers)
        self.max_age = max_age

    def origin_allowed(self, origin: str) -> bool:
        return self.any_origin or origin in self.origins or bool(self.origin_regex and self.origin_regex.fullmatch(origin))

    def _origin_headers(self, response: Response, origin: str) -> None:
        if self.any_origin and not self.credentials:
            response.headers["access-control-allow-origin"] = "*"
        else:
            response.headers["access-control-allow-origin"] = origin
            response.headers.add("vary", "Origin")
        if self.credentials:
            response.headers["access-control-allow-credentials"] = "true"

    async def http(self, request: Request, call_next: CallNext) -> Any:
        origin = request.headers.get("origin")
        if origin is None:
            return await call_next(request)
        requested_method = request.headers.get("access-control-request-method")
        if request.method == "OPTIONS" and requested_method is not None:
            return self._preflight(request, origin, requested_method)
        response = await call_next(request)
        if self.origin_allowed(origin):
            self._origin_headers(response, origin)
            if self.expose:
                response.headers["access-control-expose-headers"] = self.expose
        return response

    def _preflight(self, request: Request, origin: str, method: str) -> Response:
        requested = [h.strip().lower() for h in request.headers.get("access-control-request-headers", "").split(",") if h.strip()]
        failures = []
        if not self.origin_allowed(origin):
            failures.append("origin")
        if not (self.any_method or method.upper() in self.methods):
            failures.append("method")
        if not self.any_header and any(h not in self.headers for h in requested):
            failures.append("headers")
        if failures:
            return PlainTextResponse(f"Disallowed CORS {', '.join(failures)}", 400)
        response = Response(status=200)
        self._origin_headers(response, origin)
        response.headers["access-control-allow-methods"] = method.upper() if self.any_method else ", ".join(sorted(self.methods))
        if requested:
            response.headers["access-control-allow-headers"] = ", ".join(requested) if self.any_header else ", ".join(sorted(self.headers))
        response.headers["access-control-max-age"] = str(self.max_age)
        return response
