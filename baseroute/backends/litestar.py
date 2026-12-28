from contextlib import asynccontextmanager

from litestar import Litestar, Request as NativeRequest, WebSocket as NativeWebSocket
from litestar.enums import HttpMethod
from litestar.handlers import HTTPRouteHandler, WebsocketRouteHandler
from litestar.response.base import ASGIResponse
from litestar.response.streaming import ASGIStreamingResponse
from litestar.types import ASGIApp, Receive, Scope, Send

from ..datastructures import Address, QueryParams
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse, dumps
from ..router import CompiledMount, CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket
from ._asgi import PATHSEND, dispatch_mounts, pathsend, then


class LitestarWebSocket(WebSocket):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        send = self.native.send

        # litestar lets a handler given `native` close it again, which servers refuse, so a close sent there is noted here
        async def noting_close(message) -> None:
            if message["type"] == "websocket.close":
                self.closed = True
            await send(message)

        self.native.send = noting_close

    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        message = await self.native.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000), message.get("reason") or "")
        return message["text"] if message.get("text") is not None else message["bytes"]

    async def _send(self, data: str | bytes) -> None:
        try:
            if isinstance(data, str):
                await self.native.send_text(data)
            else:
                await self.native.send_bytes(data)
        except OSError:
            # the server's error for a client that has gone
            raise WebSocketDisconnect(1006) from None

    async def _close(self, code: int, reason: str) -> None:
        # a handler given `native` may have seen the client leave
        if self.native.connection_state != "disconnect":
            await self.native.close(code, reason or None)


def _path_params(native: NativeRequest | NativeWebSocket) -> dict[str, str]:
    # litestar keeps the leading slash on `path` parameters
    return {k: v.removeprefix("/") for k, v in native.path_params.items()}


class LitestarRequest(Request):
    """Reads the url, headers, query and client from litestar's request when first used."""

    def __init__(self, native: NativeRequest):
        self.native = native
        self.method = native.method
        self.path_params = _path_params(native)
        self.state = {}
        self._stream = native.stream()

    def _read_url(self) -> str:
        return str(self.native.url)

    def _read_headers(self):
        return self.native.headers.multi_items()

    def _read_query(self) -> QueryParams:
        return QueryParams(self.native.scope["query_string"].decode())

    def _read_client(self) -> Address | None:
        client = self.native.client
        return Address(*client) if client else None

    def _read_root_path(self) -> str:
        return self.native.scope.get("root_path", "")


class _Sent:
    """The ASGI app litestar's ASGIResponse amounts to for a complete body that its status allows, without its per-call setup."""

    __slots__ = ("body", "headers", "status")

    def __init__(self, status: int, body: bytes, headers: list[tuple[bytes, bytes]]):
        self.status = status
        self.body = body
        self.headers = headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": self.status, "headers": self.headers})
        await send({"type": "http.response.body", "body": self.body, "more_body": False})


async def _respond(response: Response, native: NativeRequest) -> ASGIApp:
    out = await _native(response, native)
    return out if response.background is None else then(out, response.background)


async def _native(response: Response, native: NativeRequest) -> ASGIApp:
    if isinstance(response, FileResponse):
        if PATHSEND in (native.scope.get("extensions") or {}):
            return pathsend(response)
        response = await response._in_memory()
    if not isinstance(response, StreamingResponse) and response.status >= 200 and response.status not in (204, 304):
        raw = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in response.headers.multi_items()]
        if "content-length" not in response.headers:
            raw.append((b"content-length", str(len(response.body)).encode("latin-1")))
        return _Sent(response.status, response.body, raw)
    headers = response.headers.multi_items()
    if isinstance(response, StreamingResponse):
        # typed as a dict, but takes header pairs like ASGIResponse
        out = ASGIStreamingResponse(iterator=response.body_iterator(), status_code=response.status, headers=headers)  # ty: ignore[invalid-argument-type]
    else:
        out = ASGIResponse(body=response.body, status_code=response.status, headers=headers)
    # litestar defaults the content type to JSON; send only the headers the response set
    if "content-type" not in response.headers:
        del out.headers["content-type"]
    return out


def _json(data: dict | list, native: NativeRequest) -> ASGIApp:
    body = dumps(data)
    return _Sent(200, body, [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("latin-1"))])


def _http(route: CompiledRoute):
    endpoints = route.direct(LitestarRequest, _respond, _json)

    # litestar injects arguments by name: `request` is the raw request
    async def endpoint(request: NativeRequest) -> ASGIApp:
        return await endpoints[request.method](request)

    return endpoint


def _websocket(route: CompiledWebSocket):
    # likewise `socket` is the raw websocket
    async def endpoint(socket: NativeWebSocket) -> None:
        ws = LitestarWebSocket(
            str(socket.url),
            path_params=_path_params(socket),
            headers=socket.headers.multi_items(),
            client=socket.client,
            root_path=socket.scope.get("root_path", ""),
            native=socket,
        )
        await route.dispatch(ws)

    return endpoint


def merge_openapi(app: Litestar, routes: list[CompiledRoute]) -> bool:
    """Add the routes to Litestar's own OpenAPI document, unless the app disabled it."""
    if app.openapi_config is None:
        return False
    from litestar._openapi.plugin import OpenAPIPlugin

    from ..openapi import build_paths, merge_schema

    plugin = app.plugins.get(OpenAPIPlugin)

    # the plugin has __slots__ and the default config is shared by every app, so swap in a subclass of the plugin's
    # current class: this app only, and earlier merges are kept when apply runs again
    class MergedOpenAPIPlugin(type(plugin)):  # ty: ignore[unsupported-base]
        __slots__ = ()

        def provide_openapi_schema(self) -> dict:
            if not self._openapi_schema:
                merge_schema(super().provide_openapi_schema(), build_paths(routes))
            return self._openapi_schema

    plugin.__class__ = MergedOpenAPIPlugin
    return True


def mount(app: Litestar, mounts: list[CompiledMount]) -> None:
    # litestar's own mounts strip the mount path from the scope's path, so the mounts are matched before litestar's routing
    app.asgi_handler = dispatch_mounts(mounts, app.asgi_handler)


def apply(app: Litestar, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        methods = [HttpMethod(m) for m in route.methods]
        if HttpMethod.GET in methods and HttpMethod.HEAD not in methods:
            methods.append(HttpMethod.HEAD)
        # the status is only a default for litestar's own responses; DELETE would otherwise default to 204 and refuse a body
        handler = HTTPRouteHandler(route.pattern.render("litestar"), http_method=methods, status_code=200, include_in_schema=False)
        app.register(handler(_http(route)))
    for socket in sockets:
        app.register(WebsocketRouteHandler(socket.pattern.render("litestar"))(_websocket(socket)))


def on_shutdown(app: Litestar, hook) -> None:
    """Run `hook` before the app's own shutdown functions and the cleanup in its lifespan managers."""

    @asynccontextmanager
    async def lifespan(app: Litestar):
        try:
            yield
        finally:
            await hook()

    # managers exit in reverse order, so the last one added is the first to clean up
    app._lifespan_managers.append(lifespan)
